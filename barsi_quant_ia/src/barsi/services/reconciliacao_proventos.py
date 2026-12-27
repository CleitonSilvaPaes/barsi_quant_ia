"""Reconciliação automática entre proventos anunciados (CVM/B3) e créditos OFX.

Fecha o ciclo entre `proventos_anunciados`, `transacoes` (OFX) e
`dividends_received` sem duplicidade e respeitando retenção de 15% de IR em JCP.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.domain.calendario_b3 import eh_dia_pregao
from barsi.infra.logging import logger

IR_JCP_LIQUIDO = 0.85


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
        }

    positions = {p.ticker.upper(): int(p.qtd_antes or 0) for p in repo.load_positions()}
    # proventos_anunciados e dado de mercado compartilhado (sem user_id):
    # o isolamento vem de so reconciliar tickers que o usuario detem e de
    # filtrar transacoes pelo tenant, como o restante do repositorio.
    anunciados = [a for a in anunciados if (a.get("ticker") or "").strip().upper() in positions]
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

    for an in anunciados:
        ticker = (an.get("ticker") or "").strip().upper()
        dt_pag = _parse_date(an.get("data_pagamento"))
        if not ticker or dt_pag is None or dt_pag > hoje:
            continue

        tipo_norm = _normalizar_tipo(an.get("tipo", ""))
        vpa = float(an.get("valor_por_acao") or 0.0)
        qtd = positions.get(ticker, 0)
        janela_ini = _deslocar_pregoes(dt_pag, -3)
        janela_fim = _deslocar_pregoes(dt_pag, 3)

        # Esperado pela quantidade ATUAL: nao ha historico de posicao na
        # data-com, entao compra/venda entre data-com e pagamento desloca
        # o esperado. Limitacao declarada no resultado e tolerancia
        # apertada (10%) para nao conciliar credito errado em silencio.
        esperado_bruto = vpa * qtd if qtd > 0 else None
        esperado_liquido = (
            esperado_bruto * IR_JCP_LIQUIDO
            if (esperado_bruto is not None and tipo_norm == "JCP")
            else esperado_bruto
        )

        def _valor_compativel(valor: float) -> bool:
            if esperado_liquido is None or esperado_liquido <= 0:
                return True
            diff_liq = abs(valor - esperado_liquido) / esperado_liquido
            diff_bru = abs(valor - esperado_bruto) / esperado_bruto if esperado_bruto else 1.0
            return min(diff_liq, diff_bru) <= 0.10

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
                "data_pagamento": data_efetiva,
                "valor_total": val_tx,
                "fitid": melhor_tx.get("fitid"),
                "quantidade_fonte": "atual_sem_historico_data_com",
            })
        elif hoje > janela_fim:
            pendentes_sem_credito.append({
                "ticker": ticker,
                "tipo": tipo_norm,
                "data_pagamento": dt_pag.isoformat(),
                "valor_por_acao": vpa,
                "esperado_liquido": round(esperado_liquido, 2) if esperado_liquido else None,
                "quantidade_fonte": "atual_sem_historico_data_com",
            })

    if conciliados > 0:
        logger.info("proventos_reconciliados_ofx", conciliados=conciliados)

    return {
        "conciliados": conciliados,
        "ja_existentes": ja_existentes,
        "pendentes_sem_credito": pendentes_sem_credito,
        "detalhes": detalhes,
    }
