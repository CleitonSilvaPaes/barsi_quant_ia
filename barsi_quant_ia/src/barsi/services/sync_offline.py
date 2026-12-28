"""Sincronizacao offline-first (etapa 1 do desenho app/servidor embutido).

Topologia: a TV Box e o primario (fonte da verdade, unico que escreve);
o celular e replica de leitura com fila de escrita. Este modulo monta o
snapshot que desce para a replica e aplica, de forma idempotente, os
eventos que a replica enfileirou enquanto o primario estava fora.

Idempotencia em duas camadas:
1. UUID do evento: reenviar o mesmo evento nao aplica duas vezes
   (tabela sync_eventos, chave primaria = UUID).
2. Chave natural: um provento/aporte igual ao ja registrado por outra
   rota (B3, OFX, manual) nao entra de novo.

Lancamento e fato, nao edicao: eventos nao conflitam e nao ha
multi-master. Edicao de posicao continua so no primario.
"""
import json
import os
import re
import sqlite3
import uuid as uuid_lib
from datetime import date, datetime, timezone
from typing import Any, Dict, List

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.domain.allocation import sugerir_alocacao

SNAPSHOT_VERSAO = 1
ORCAMENTO_PADRAO = 750.0  # aporte mensal medio do investidor (plano 2026)
DY_MINIMO_PADRAO = 9.0
MAX_EVENTOS_LOTE = 100
VALOR_MAXIMO = 1_000_000.0
_TICKER_RE = re.compile(r"^[A-Z0-9]{4,12}$")
TIPOS_EVENTO = ("provento_recebido", "aporte_registrado")
TIPOS_PROVENTO = ("DIVIDENDO", "JCP", "RENDIMENTO")


def _dy(preco: float, div_proj: float) -> float:
    return round(div_proj / preco * 100, 2) if preco else 0.0


def _plano_meta(repo: BudgetRepository) -> Dict[str, Any]:
    from barsi.services.plano_meta import montar_plano
    return montar_plano(repo)


def montar_snapshot(repo: BudgetRepository, orcamento: float = None,
                    dy_minimo: float = DY_MINIMO_PADRAO) -> Dict[str, Any]:
    """Snapshot completo para a replica: um JSON so, sem credencial nem
    extrato bruto. Caixa/RDB vem da fonte canonica do repositorio
    (registro manual auditavel + movimentos OFX posteriores); sem
    registro, vai null declarado em vez de estimado."""
    aporte = repo.aporte_mensal()
    if orcamento is None:
        orcamento = aporte["valor"]
    posicoes = repo.load_positions()
    patrimonio_bolsa = sum((p.qtd_antes or 0) * (p.preco_atual or 0.0)
                           for p in posicoes)
    renda_ano = sum((p.qtd_antes or 0) * (p.div_proj or 0.0) for p in posicoes)
    qtd_por_ticker = {p.ticker: (p.qtd_antes or 0) for p in posicoes}

    anunciados = []
    for a in repo.list_proventos_anunciados():
        item = {k: a.get(k) for k in (
            "ticker", "tipo", "valor_por_acao", "data_com",
            "data_pagamento", "fonte")}
        qtd = qtd_por_ticker.get(item["ticker"], 0)
        item["qtd_posicao"] = qtd
        item["valor_estimado_posicao"] = (
            round(float(item["valor_por_acao"] or 0.0) * qtd, 2) if qtd else None)
        anunciados.append(item)

    recebidos = [{
        "ticker": r.get("ticker"),
        "data_pagamento": r.get("data_pagamento"),
        "valor_total": r.get("valor_total"),
        "valor_por_cota": r.get("valor_por_cota"),
        "quantidade": r.get("quantidade"),
        "tipo": r.get("tipo"),
        "fonte": r.get("fonte"),
    } for r in repo.list_dividends_received(limit=50)]

    alertas = [{
        "ticker": a.get("ticker"),
        "tipo": a.get("risk_type"),
        "severidade": a.get("severity"),
        "titulo": a.get("headline"),
        "detalhe": a.get("snippet"),
        "criado_em": a.get("created_at"),
    } for a in repo.list_thesis_alerts(active_only=True)[:50]]

    candidatos = [{
        "ticker": p.ticker, "setor": p.setor, "preco": p.preco_atual,
        "dy": _dy(p.preco_atual or 0.0, p.div_proj or 0.0),
        "margem_seguranca": p.margem_seguranca,
        "valor_atual": (p.qtd_antes or 0) * (p.preco_atual or 0.0),
    } for p in posicoes]
    alocacao = sugerir_alocacao(float(orcamento), candidatos,
                                 patrimonio_bolsa, dy_minimo=float(dy_minimo))
    alocacao["orcamento"] = float(orcamento)
    alocacao["dy_minimo"] = float(dy_minimo)

    overview = repo.get_budget_overview()
    caixa = repo.saldo_caixa()
    # Origem honesta: no celular (perfil lite) o snapshot e a copia
    # materializada do primario, nao dado fresco. gerado_em passa a
    # ser o do snapshot original guardado, nunca "agora" sobre banco
    # local vazio (o selo dizia ONLINE com cockpit zerado).
    origem = ("servidor_local" if os.environ.get("BARSI_ENV") == "mobile-lite"
              else "primario")
    gerado_em = datetime.now(timezone.utc).isoformat()
    if origem == "servidor_local":
        # Replica SQLite guardada: gerado_em e o da copia baixada do
        # primario, nunca "agora" sobre banco local vazio.
        gerado_em = None
        for tabela in ("replica_meta", "mobile_snapshot_meta"):
            try:
                with sqlite3.connect(repo.db_path) as conn:
                    row = conn.execute(
                        f"SELECT gerado_em FROM {tabela} WHERE id=1"
                    ).fetchone()
                if row and row[0]:
                    gerado_em = row[0]
                    break
            except sqlite3.Error:
                continue
    patrimonio_total = (round(patrimonio_bolsa + caixa["caixa"], 2)
                        if caixa["caixa"] is not None else None)
    return {
        "versao": SNAPSHOT_VERSAO,
        "origem": origem,
        "gerado_em": gerado_em,
        "resumo": {
            "patrimonio_bolsa": round(patrimonio_bolsa, 2),
            # Caixa canonica (ancora manual + OFX posterior) ou null
            # declarado sem registro. saldo_livre_mes e fluxo do mes.
            "caixa": caixa["caixa"],
            "caixa_origem": caixa["origem"],
            "caixa_data_base": caixa["data_base"],
            "caixa_nota": caixa["nota"],
            "caixa_liquido_ofx_rdb": caixa["liquido_ofx_rdb"],
            "patrimonio_total": patrimonio_total,
            "saldo_livre_mes": overview.get("saldo_livre"),
            "mes_ano": overview.get("mes_ano"),
            "dy_medio_pct": (round(renda_ano / patrimonio_bolsa * 100, 2)
                             if patrimonio_bolsa else 0.0),
            "renda_estimada_ano": round(renda_ano, 2),
            "renda_estimada_mes": round(renda_ano / 12, 2),
            "aporte_mensal": aporte["valor"],
            "aporte_vigencia_inicio": aporte["vigencia_inicio"],
            "aporte_origem": aporte["origem"],
            "aporte_programado": aporte["programado"],
            "total_ativos": len(posicoes),
            "cotas_totais": sum(p.qtd_antes or 0 for p in posicoes),
        },
        "posicoes": [{
            "ticker": p.ticker,
            "empresa": p.empresa,
            "setor": p.setor,
            "qtd": p.qtd_antes or 0,
            "preco": round(p.preco_atual or 0.0, 2),
            "div_proj": round(p.div_proj or 0.0, 4),
            "dy_pct": _dy(p.preco_atual or 0.0, p.div_proj or 0.0),
            "preco_teto": round(p.preco_teto or 0.0, 2),
            "margem_seguranca": round(p.margem_seguranca or 0.0, 1),
            "valor": round((p.qtd_antes or 0) * (p.preco_atual or 0.0), 2),
            "custo_medio": round(float(getattr(p, "custo_medio", 0.0) or 0.0), 2),
            "yield_on_cost_pct": p.yield_on_cost,
        } for p in posicoes],
        "proventos_recebidos": recebidos,
        "proventos_anunciados": anunciados,
        "alertas_ativos": alertas,
        "alocacao_sugerida": alocacao,
        # Plano ligado ao caixa e a meta (roadmap 3.3) com as
        # premissas padrao declaradas; a tela recalcula com premissas
        # editadas pelo endpoint quando o primario responde.
        "plano_meta": _plano_meta(repo),
    }


def _garantir_tabela(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS sync_eventos ("
        "uuid TEXT NOT NULL, user_id INTEGER NOT NULL, tipo TEXT NOT NULL,"
        " payload_json TEXT NOT NULL, criado_em_cliente TEXT,"
        " resultado TEXT NOT NULL,"
        " aplicado_em TEXT DEFAULT (datetime('now')),"
        " PRIMARY KEY (uuid, user_id))")
    # Legado: PK era so uuid, entao o mesmo UUID de outro usuario
    # colidia e suprimia o evento dele. Rebuild p/ (uuid, dono).
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table'"
        " AND name='sync_eventos'").fetchone()
    if sql and "uuid TEXT PRIMARY KEY" in (sql[0] or ""):
        conn.execute(
            "CREATE TABLE sync_eventos_nova ("
            "uuid TEXT NOT NULL, user_id INTEGER NOT NULL,"
            " tipo TEXT NOT NULL, payload_json TEXT NOT NULL,"
            " criado_em_cliente TEXT, resultado TEXT NOT NULL,"
            " aplicado_em TEXT DEFAULT (datetime('now')),"
            " PRIMARY KEY (uuid, user_id))")
        conn.execute(
            "INSERT OR IGNORE INTO sync_eventos_nova"
            " SELECT uuid, user_id, tipo, payload_json,"
            " criado_em_cliente, resultado, aplicado_em"
            " FROM sync_eventos")
        conn.execute("DROP TABLE sync_eventos")
        conn.execute(
            "ALTER TABLE sync_eventos_nova RENAME TO sync_eventos")


def _validar_evento(evento: Any) -> Dict[str, Any]:
    """Normaliza ou levanta ValueError com motivo curto."""
    if not isinstance(evento, dict):
        raise ValueError("evento nao e objeto")
    bruto_uuid = str(evento.get("uuid") or "")
    try:
        evento_uuid = str(uuid_lib.UUID(bruto_uuid))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("uuid invalido")
    tipo = str(evento.get("tipo") or "")
    if tipo not in TIPOS_EVENTO:
        raise ValueError("tipo nao suportado")
    payload = evento.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("payload ausente")
    ticker = str(payload.get("ticker") or "").strip().upper()
    if tipo == "provento_recebido" and not _TICKER_RE.match(ticker):
        raise ValueError("ticker invalido")
    if ticker and not _TICKER_RE.match(ticker):
        raise ValueError("ticker invalido")
    try:
        valor = float(payload.get("valor_total", payload.get("valor")))
    except (TypeError, ValueError):
        raise ValueError("valor invalido")
    if not (0 < valor <= VALOR_MAXIMO):
        raise ValueError("valor fora dos limites")
    data_str = str(payload.get("data_pagamento") or payload.get("data") or "")
    try:
        data_val = date.fromisoformat(data_str)
    except ValueError:
        raise ValueError("data invalida (esperado YYYY-MM-DD)")
    normalizado = {
        "uuid": evento_uuid,
        "tipo": tipo,
        "criado_em_cliente": str(evento.get("criado_em") or "")[:64] or None,
        "ticker": ticker or None,
        "valor": round(valor, 2),
        "data": data_val.isoformat(),
    }
    if tipo == "provento_recebido":
        tipo_prov = str(payload.get("tipo_provento") or "DIVIDENDO").upper()
        normalizado["tipo_provento"] = (
            tipo_prov if tipo_prov in TIPOS_PROVENTO else "DIVIDENDO")
        try:
            normalizado["valor_por_cota"] = max(
                0.0, float(payload.get("valor_por_cota") or 0.0))
            normalizado["quantidade"] = max(
                0, int(payload.get("quantidade") or 0))
        except (TypeError, ValueError):
            raise ValueError("valor_por_cota/quantidade invalidos")
    return normalizado


def _aplicar_um(conn: sqlite3.Connection, user_id: int,
                ev: Dict[str, Any]) -> str:
    """Aplica no primario; retorna aplicado|duplicado_natural."""
    if ev["tipo"] == "provento_recebido":
        ja = conn.execute(
            "SELECT 1 FROM dividends_received WHERE ticker=? AND"
            " data_pagamento=? AND valor_total=?"
            " AND (user_id=? OR (user_id IS NULL AND ?=1)) LIMIT 1",
            (ev["ticker"], ev["data"], ev["valor"],
             user_id, user_id)).fetchone()
        if ja:
            return "duplicado_natural"
        conn.execute(
            "INSERT INTO dividends_received (ticker,data_pagamento,mes_ano,"
            "valor_total,valor_por_cota,quantidade,tipo,fonte,user_id)"
            " VALUES (?,?,?,?,?,?,?,'sync_offline',?)",
            (ev["ticker"], ev["data"], ev["data"][:7], ev["valor"],
             ev["valor_por_cota"], ev["quantidade"], ev["tipo_provento"],
             user_id))
        return "aplicado"
    # aporte_registrado -> transacoes (categoria de aporte), fitid = uuid
    ja = conn.execute(
        "SELECT 1 FROM transacoes WHERE data=? AND valor=? AND"
        " categoria='Aporte Ações/FIIs' AND COALESCE(ticker,'')=COALESCE(?,'')"
        " AND (user_id=? OR (user_id IS NULL AND ?=1)) LIMIT 1",
        (ev["data"], ev["valor"], ev["ticker"],
         user_id, user_id)).fetchone()
    if ja:
        return "duplicado_natural"
    conn.execute(
        "INSERT INTO transacoes (fitid,data,mes_ano,tipo,valor,descricao,"
        "categoria,ticker,origem,user_id) VALUES (?,?,?,'DEBIT',?,"
        "'Aporte registrado offline (sync)','Aporte Ações/FIIs',?,'MANUAL',?)",
        (f"sync:{ev['uuid']}", ev["data"], ev["data"][:7], ev["valor"],
         ev["ticker"], user_id))
    return "aplicado"


def aplicar_eventos(repo: BudgetRepository,
                    eventos: List[Any]) -> List[Dict[str, Any]]:
    """Aplica a fila da replica em ordem, um resultado por evento.

    Evento invalido nao e gravado (o mesmo UUID corrigido pode voltar);
    evento valido e gravado em sync_eventos mesmo quando duplicado pela
    chave natural, para o reenvio responder duplicado sem reprocessar.
    """
    if len(eventos) > MAX_EVENTOS_LOTE:
        raise ValueError(f"lote acima de {MAX_EVENTOS_LOTE} eventos")
    resultados: List[Dict[str, Any]] = []
    conn = sqlite3.connect(repo.db_path)
    try:
        _garantir_tabela(conn)
        for bruto in eventos:
            uuid_bruto = str(bruto.get("uuid") or "") if isinstance(bruto, dict) else ""
            try:
                ev = _validar_evento(bruto)
            except ValueError as exc:
                resultados.append({"uuid": uuid_bruto or None,
                                   "status": "erro", "motivo": str(exc)})
                continue
            # UUID e do usuario: reuso por outro nao suprime o evento
            # dele nem revela o resultado do primeiro.
            ja = conn.execute(
                "SELECT resultado FROM sync_eventos "
                "WHERE uuid=? AND user_id=?",
                (ev["uuid"], repo.user_id)).fetchone()
            if ja:
                resultados.append({"uuid": ev["uuid"], "status": "duplicado",
                                   "resultado_original": ja[0]})
                continue
            resultado = _aplicar_um(conn, repo.user_id, ev)
            conn.execute(
                "INSERT INTO sync_eventos (uuid,user_id,tipo,payload_json,"
                "criado_em_cliente,resultado) VALUES (?,?,?,?,?,?)",
                (ev["uuid"], repo.user_id, ev["tipo"],
                 json.dumps(bruto.get("payload") or {}, ensure_ascii=False),
                 ev["criado_em_cliente"], resultado))
            resultados.append({"uuid": ev["uuid"], "status": resultado})
        conn.commit()
    finally:
        conn.close()
    return resultados
