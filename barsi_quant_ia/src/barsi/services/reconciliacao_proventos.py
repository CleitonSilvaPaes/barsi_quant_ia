"""Reconciliação automática entre proventos anunciados (CVM/B3) e créditos OFX.

Fecha o ciclo entre `proventos_anunciados`, `transacoes` (OFX) e
`dividends_received` sem duplicidade e respeitando retenção de 15% de IR em JCP.

Quantidade esperada (roadmap 2.5): onde houver evento de posição
registrado até a data-com (`posicao_eventos`), o esperado é exato
(quantidade da data-com x valor por ação, IR de JCP à parte) e a
tolerância aperta para o maior entre R$ 0,02 e 0,5% — margem para o
arredondamento do valor por ação na fonte e do crédito em centavos,
não para quantidade errada. Sem evento até a data-com (ou sem
data-com no anúncio), mantém a limitação declarada de sempre:
quantidade atual, tolerância de 10%, fonte declarada no resultado.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.domain.calendario_b3 import eh_dia_pregao
from barsi.infra.logging import logger

IR_JCP_LIQUIDO = 0.85
# Sem historico na data-com: quantidade atual pode ter mudado entre
# data-com e pagamento, tolerancia larga declarada.
TOLERANCIA_SEM_HISTORICO = 0.10
# Com quantidade exata da data-com: so arredondamento de fonte/centavo.
TOLERANCIA_EXATA_PCT = 0.005
TOLERANCIA_EXATA_MIN = 0.02


def _parse_date(val: Optional[str]) -> Optional[date]:
    if not val:
        return None
    try:
        return date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


def _deslocar_pregoes(ref: date, pregoes: int) -> date:
    """Avança/recua `pregoes` dias de pregão a partir de `ref`."""
    passo = 1 if pregoes >= 0 else -1
    restantes = abs(pregoes)
    atual = ref
    while restantes > 0:
        atual += timedelta(days=passo)
        if eh_dia_pregao(atual):
            restantes -= 1
    return atual


def _normalizar_tipo(tipo_raw: str) -> str:
    up = (tipo_raw or "").strip().upper()
    if "JCP" in up or "JUROS" in up:
        return "JCP"
    if "REND" in up:
        return "RENDIMENTO"
    return "DIVIDENDO"


def _eh_credito_provento(tx: Dict[str, Any]) -> bool:
    if (tx.get("tipo") or "").upper() != "CREDIT":
        return False
    texto = f"{tx.get('categoria', '')} {tx.get('descricao', '')}".upper()
    return any(k in texto for k in ("PROVENT", "DIVIDEND", "JCP", "RENDIMENT", "JUROS"))


def reconciliar_anunciados_com_ofx(
    repo: BudgetRepository,
    hoje: Optional[date] = None,
) -> Dict[str, Any]:
    """Cruza `proventos_anunciados` vencidos com créditos OFX e grava em `dividends_received`.

    Idempotente: execuções repetidas não duplicam registros já presentes em
    `dividends_received` nem reprocessam transações já conciliadas.
    """
    hoje = hoje or date.today()
    hoje_iso = hoje.isoformat()
    with repo._conn() as c:
        anunciados = [
            dict(r)
            for r in c.execute(
                """
                SELECT * FROM proventos_anunciados
                WHERE data_pagamento IS NOT NULL
                  AND data_pagamento <= ?
                ORDER BY data_pagamento ASC
                """,
                (hoje_iso,),
            ).fetchall()
        ]
    if not anunciados:
        return {
            "conciliados": 0,
            "ja_existentes": 0,
            "pendentes_sem_credito": [],
            "detalhes": [],
            "sem_direito_data_com": [],
            "cobertura_quantidade": {
                "com_historico_data_com": 0, "sem_historico_data_com": 0},
        }

    positions = {p.ticker.upper(): int(p.qtd_antes or 0) for p in repo.load_positions()}
    # proventos_anunciados e dado de mercado compartilhado (sem user_id):
    # o isolamento vem de so reconciliar tickers que o usuario detem
    # (ou deteve, com evento registrado: venda depois da data-com nao
    # apaga o direito) e de filtrar transacoes/recebidos pelo tenant.
    elegiveis = set(positions) | set(repo.tickers_com_historico_posicao())
    anunciados = [a for a in anunciados
                  if (a.get("ticker") or "").strip().upper() in elegiveis]
    existentes = repo.list_dividends_received(limit=5000)

    with repo._conn() as c:
        tx_rows = [
            dict(r)
            for r in c.execute(
                """
                SELECT id, fitid, data, mes_ano, tipo, valor, descricao, categoria, ticker, conciliado
                  FROM transacoes
                 WHERE tipo = 'CREDIT'
                   AND (user_id = ? OR (user_id IS NULL AND ? = 1))
                 ORDER BY data ASC
                """,
                (repo.user_id, repo.user_id),
            ).fetchall()
        ]

    conciliados = 0
    ja_existentes = 0
    pendentes_sem_credito: List[Dict[str, Any]] = []
    detalhes: List[Dict[str, Any]] = []
    sem_direito_data_com: List[Dict[str, Any]] = []
    cobertura = {"com_historico_data_com": 0, "sem_historico_data_com": 0}

    for an in anunciados:
        ticker = (an.get("ticker") or "").strip().upper()
        dt_pag = _parse_date(an.get("data_pagamento"))
        if not ticker or dt_pag is None or dt_pag > hoje:
            continue

        tipo_norm = _normalizar_tipo(an.get("tipo", ""))
        vpa = float(an.get("valor_por_acao") or 0.0)
        dt_com = _parse_date(an.get("data_com"))
        historico = (repo.quantidade_na_data(ticker, dt_com.isoformat())
                     if dt_com is not None else None)
        if historico is not None:
            # Quantidade exata da data-com, com a fonte do evento.
            qtd = int(historico["quantidade"])
            quantidade_fonte = f"historico_data_com:{historico['fonte']}"
            tolerancia = "exata_max_0.5pct_ou_2_centavos"
            cobertura["com_historico_data_com"] += 1
        elif ticker in positions:
            # Sem registro ate a data-com: quantidade ATUAL, limitacao
            # declarada (compra/venda entre data-com e pagamento
            # desloca o esperado) e tolerancia de 10%.
            qtd = positions.get(ticker, 0)
            quantidade_fonte = (
                "atual_sem_historico_data_com" if dt_com is not None
                else "atual_sem_data_com_no_anuncio")
            tolerancia = "10pct_sem_historico_data_com"
            cobertura["sem_historico_data_com"] += 1
        else:
            # Nem posicao atual nem evento ate a data-com: sem base
            # para afirmar direito, nao reconcilia nem cobra credito.
            continue
        janela_ini = _deslocar_pregoes(dt_pag, -3)
        janela_fim = _deslocar_pregoes(dt_pag, 3)

        esperado_bruto = vpa * qtd if qtd > 0 else None
        esperado_liquido = (
            esperado_bruto * IR_JCP_LIQUIDO
            if (esperado_bruto is not None and tipo_norm == "JCP")
            else esperado_bruto
        )
        exato = historico is not None

        def _valor_compativel(valor: float) -> bool:
            if exato and qtd == 0:
                # Sem posicao na data-com nao ha credito compativel:
                # qualquer valor positivo e de outra parcela/direito.
                return valor <= TOLERANCIA_EXATA_MIN
            if esperado_liquido is None or esperado_liquido <= 0:
                return True
            candidatos = [esperado_liquido]
            if esperado_bruto and esperado_bruto != esperado_liquido:
                candidatos.append(esperado_bruto)
            if exato:
                return any(
                    abs(valor - esp) <= max(
                        TOLERANCIA_EXATA_MIN, TOLERANCIA_EXATA_PCT * esp)
                    for esp in candidatos)
            return any(
                abs(valor - esp) / esp <= TOLERANCIA_SEM_HISTORICO
                for esp in candidatos)

        # Ja existe exige valor compativel: duas parcelas proximas do
        # mesmo ticker/tipo com valores distintos nao se engolem.
        ja_existe = any(
            (e.get("ticker") or "").upper() == ticker
            and _normalizar_tipo(e.get("tipo", "")) == tipo_norm
            and (_parse_date(e.get("data_pagamento")) is not None)
            and janela_ini <= _parse_date(e.get("data_pagamento")) <= janela_fim  # type: ignore[operator]
            and _valor_compativel(abs(float(e.get("valor_total") or 0.0)))
            for e in existentes
        )
        if ja_existe:
            ja_existentes += 1
            continue

        melhor_tx: Optional[Dict[str, Any]] = None
        for tx in tx_rows:
            if tx.get("conciliado"):
                continue
            if not _eh_credito_provento(tx):
                continue
            dt_tx = _parse_date(tx.get("data"))
            if dt_tx is None or not (janela_ini <= dt_tx <= janela_fim):
                continue
            tx_ticker = (tx.get("ticker") or "").strip().upper()
            tx_desc = (tx.get("descricao") or "").upper()
            if tx_ticker != ticker and ticker not in tx_desc:
                continue

            val_tx = abs(float(tx.get("valor") or 0.0))
            if val_tx <= 0:
                continue
            if not _valor_compativel(val_tx):
                continue
            melhor_tx = tx
            break

        if melhor_tx is not None:
            val_tx = round(abs(float(melhor_tx["valor"])), 2)
            data_efetiva = str(melhor_tx["data"])[:10]
            repo.record_dividend_received(
                ticker=ticker,
                data_pagamento=data_efetiva,
                valor_total=val_tx,
                valor_por_cota=vpa,
                quantidade=qtd,
                tipo=tipo_norm,
                fonte="ofx_reconciliado",
            )
            with repo._conn() as c:
                c.execute(
                    "UPDATE transacoes SET conciliado = 1 WHERE id = ?"
                    " AND (user_id = ? OR (user_id IS NULL AND ? = 1))",
                    (melhor_tx["id"], repo.user_id, repo.user_id),
                )
            melhor_tx["conciliado"] = 1
            existentes.append({
                "ticker": ticker,
                "data_pagamento": data_efetiva,
                "tipo": tipo_norm,
                "valor_total": val_tx,
            })
            conciliados += 1
            detalhes.append({
                "ticker": ticker,
                "tipo": tipo_norm,
                "data_com": dt_com.isoformat() if dt_com else None,
                "data_pagamento": data_efetiva,
                "valor_total": val_tx,
                "esperado_liquido": (
                    round(esperado_liquido, 2) if esperado_liquido else None),
                "quantidade": qtd,
                "quantidade_fonte": quantidade_fonte,
                "tolerancia": tolerancia,
                "fitid": melhor_tx.get("fitid"),
            })
        elif exato and qtd == 0:
            # Posicao zero na data-com: sem direito, nao e pendencia.
            sem_direito_data_com.append({
                "ticker": ticker,
                "tipo": tipo_norm,
                "data_com": dt_com.isoformat() if dt_com else None,
                "data_pagamento": dt_pag.isoformat(),
                "quantidade": 0,
                "quantidade_fonte": quantidade_fonte,
            })
        elif hoje > janela_fim:
            pendentes_sem_credito.append({
                "ticker": ticker,
                "tipo": tipo_norm,
                "data_com": dt_com.isoformat() if dt_com else None,
                "data_pagamento": dt_pag.isoformat(),
                "valor_por_acao": vpa,
                "esperado_liquido": round(esperado_liquido, 2) if esperado_liquido else None,
                "quantidade": qtd,
                "quantidade_fonte": quantidade_fonte,
                "tolerancia": tolerancia,
            })

    if conciliados > 0:
        logger.info("proventos_reconciliados_ofx", conciliados=conciliados)

    return {
        "conciliados": conciliados,
        "ja_existentes": ja_existentes,
        "pendentes_sem_credito": pendentes_sem_credito,
        "detalhes": detalhes,
        "sem_direito_data_com": sem_direito_data_com,
        "cobertura_quantidade": cobertura,
    }
