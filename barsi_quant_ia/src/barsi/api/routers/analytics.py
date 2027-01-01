"""Rotas de análise patrimonial, quant IA, benchmarks, snowball, dividendos e execução de pipeline."""
import time
import json
import asyncio
import urllib.request
from datetime import datetime
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import JSONResponse

from barsi.config import settings
from barsi.infra.logging import logger
from barsi.adapters.factory import AdapterFactory
from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.domain.models import Position
from barsi.domain.rules import atualizar_posicao_quant
from barsi.services.snowball_backtest_service import SnowballBacktestService
from barsi.api.common import (
    get_current_user,
    get_user_budget_repo,
    require_role_action,
    get_canonical_positions,
    invalidate_canonical_positions_cache,
    get_sync_service,
    SnowballSimulateRequest,
    DividendItem,
)

router = APIRouter(tags=["analytics"])

_benchmarks_cache: Optional[Dict[str, Any]] = None
_benchmarks_cache_time: float = 0.0

# ----------------- HOME SUMMARY & RADAR -----------------

@router.get("/api/home/summary")
async def get_home_summary(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")

    positions = await get_canonical_positions(
        user_id=int(user.get("uid", user.get("id", 1))))

    soma_patrimonio = 0.0
    soma_cotas = 0
    soma_aporte = 0.0
    soma_novas_cotas = 0
    abaixo_teto = 0
    proventos_ano = 0.0
    validados = 0
    concordos = 0

    top_insights = []
    for p in positions:
        atualizar_posicao_quant(p, p.preco_atual, p.div_proj)
        qtd_antes = p.qtd_antes or 0
        qtd_aporte = p.qtd_aporte or 0
        cotacao = p.preco_atual or 0.0

        soma_patrimonio += qtd_antes * cotacao
        soma_cotas += qtd_antes
        soma_aporte += qtd_aporte * cotacao
        soma_novas_cotas += qtd_aporte
        proventos_ano += (qtd_antes + qtd_aporte) * (p.div_proj or 0.0)

        if p.status_barsi.value == "ACUMULAR":
            abaixo_teto += 1

        if p.feedback_usuario:
            validados += 1
            if "CONCORDO" in p.feedback_usuario.upper():
                concordos += 1

        top_insights.append({
            "ticker": p.ticker,
            "setor": p.setor,
            "empresa": p.empresa,
            "preco": round(cotacao, 2),
            "teto": round(p.preco_teto, 2),
            "margem": round(p.margem_seguranca, 1),
            "status": p.status_barsi.value,
            "insight": p.insight_atual or f"DY Projetado de {p.dy:.1f}%. Margem {p.margem_seguranca:.1f}%.",
            "insight_resumo": p.insight_atual or f"DY Projetado de {p.dy:.1f}%. Margem {p.margem_seguranca:.1f}%.",
            "feedback": p.feedback_usuario
        })

    # Aporte programado: sem ordem planejada (qtd_aporte), o card
    # mostra a sugestao de alocacao do aporte mensal configurado
    # vigente, nao R$ 0,00. Sugestao explicavel, nao ordem.
    aporte_mensal = None
    if soma_aporte <= 0 and positions:
        from barsi.domain.allocation import sugerir_alocacao
        repo_aporte = BudgetRepository(
            settings.sqlite_db_path,
            user_id=int(user.get("uid", user.get("id", 1))))
        aporte_mensal = repo_aporte.aporte_mensal()["valor"]
        candidatos = [{
            "ticker": p.ticker, "setor": p.setor, "preco": p.preco_atual,
            "dy": round((p.div_proj or 0.0) / p.preco_atual * 100, 2)
                  if p.preco_atual else 0.0,
            "margem_seguranca": p.margem_seguranca,
            "valor_atual": (p.qtd_antes or 0) * (p.preco_atual or 0.0),
        } for p in positions]
        sugestao = sugerir_alocacao(
            float(aporte_mensal), candidatos, soma_patrimonio,
            dy_minimo=9.0)
        soma_aporte = float(sugestao.get("total_alocado") or 0.0)
        soma_novas_cotas = sum(
            int(s.get("cotas") or 0)
            for s in sugestao.get("sugestoes") or [])

    taxa = round((concordos / validados * 100), 1) if validados > 0 else 100.0
    top_insights.sort(key=lambda x: x["margem"], reverse=True)

    return {
        "patrimonio_total": round(soma_patrimonio, 2),
        "cotas_totais": soma_cotas,
        "total_cotas": soma_cotas,
        "aporte_programado": round(soma_aporte, 2),
        "aporte_sugerido": round(soma_aporte, 2),
        "aporte_mensal_configurado": aporte_mensal,
        "novas_cotas": soma_novas_cotas,
        "ativos_abaixo_teto": abaixo_teto,
        "total_ativos": len(positions),
        "proventos_proj_ano": round(proventos_ano, 2),
        "proventos_estimados_ano": round(proventos_ano, 2),
        "proventos_estimados_mes": round(proventos_ano / 12, 2) if proventos_ano > 0 else 0.0,
        "taxa_concordancia": taxa,
        "top_oportunidades": top_insights[:5],
        "top_insights": top_insights[:5],
        "radar_oportunidades": top_insights[:5]
    }

# ----------------- SIMULADOR & INSIGHTS -----------------

@router.get("/api/simulador")
async def get_simulador(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    
    try:
        sheets = AdapterFactory.create_sheets_adapter(settings)
        if hasattr(sheets, "load_simulador_orders"):
            orders = await sheets.load_simulador_orders()
            return JSONResponse(content=[o.model_dump() for o in orders])
        return JSONResponse(content=[])
    except Exception as e:
        logger.warning("api_simulador_fallback", error=str(e))
        return JSONResponse(content=[])

@router.get("/api/alocacao")
async def get_alocacao(request: Request, orcamento: float = None, dy_minimo: float = 9.0, max_ativos: int = 4):
    """Sugestao de alocacao do aporte (regras Barsi + restricoes explicaveis)."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    from barsi.domain.allocation import sugerir_alocacao
    repo = BudgetRepository(settings.sqlite_db_path, user_id=user.get("uid", user.get("id", 1)))
    if orcamento is None:
        orcamento = repo.aporte_mensal()["valor"]
    posicoes = repo.load_positions()
    patrimonio = sum((p.qtd_antes or 0) * (p.preco_atual or 0.0) for p in posicoes)
    candidatos = [{
        "ticker": p.ticker, "setor": p.setor, "preco": p.preco_atual,
        "dy": round((p.div_proj or 0.0) / p.preco_atual * 100, 2) if p.preco_atual else 0.0,
        "margem_seguranca": p.margem_seguranca,
        "valor_atual": (p.qtd_antes or 0) * (p.preco_atual or 0.0),
    } for p in posicoes]
    resultado = sugerir_alocacao(float(orcamento), candidatos, patrimonio, dy_minimo=float(dy_minimo), max_ativos=max_ativos if max_ativos > 0 else None)
    resultado["patrimonio"] = round(patrimonio, 2)
    resultado["orcamento"] = float(orcamento)
    return JSONResponse(content=resultado)

@router.get("/api/plano-meta")
async def get_plano_meta(request: Request, meta: float = None,
                         rentabilidade_anual_pct: float = None,
                         crescimento_aporte_pct: float = None,
                         reforco_dezembro: float = None,
                         prazo_meses: int = None):
    """Aporte do mes ligado ao caixa canonico e a meta (roadmap 3.3).

    Trajetoria com e sem o aporte sugerido, premissas editaveis
    declaradas, simulacao sem ordem e sem promessa. Sem caixa
    confirmado, declara a ausencia em vez de estimar patrimonio.
    """
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    from barsi.services import plano_meta as pm
    valores = {
        "meta": pm.META_PADRAO if meta is None else meta,
        "rentabilidade_anual_pct": (
            pm.RENTABILIDADE_PADRAO_PCT if rentabilidade_anual_pct is None
            else rentabilidade_anual_pct),
        "crescimento_aporte_pct": (
            pm.CRESCIMENTO_APORTE_PADRAO_PCT
            if crescimento_aporte_pct is None else crescimento_aporte_pct),
        "reforco_dezembro": (
            pm.REFORCO_DEZEMBRO_PADRAO if reforco_dezembro is None
            else reforco_dezembro),
        "prazo_meses": (
            pm.PRAZO_PADRAO_MESES if prazo_meses is None else prazo_meses),
    }
    limites = (
        (0 < valores["meta"] <= 100_000_000)
        and (-50 <= valores["rentabilidade_anual_pct"] <= 100)
        and (0 <= valores["crescimento_aporte_pct"] <= 50)
        and (0 <= valores["reforco_dezembro"] <= 1_000_000)
        and (1 <= valores["prazo_meses"] <= pm.HORIZONTE_MESES))
    if not limites:
        raise HTTPException(status_code=422,
                            detail="Premissas fora dos limites declarados.")
    repo = BudgetRepository(settings.sqlite_db_path,
                            user_id=user.get("uid", user.get("id", 1)))
    return JSONResponse(content=pm.montar_plano(repo, **valores))


@router.post("/api/alertas/scan")
async def scan_alertas(request: Request):
    """Varredura de alertas de tese/preco-teto da carteira."""
    user = require_role_action(request, action_type="edit")
    from barsi.services.monitoramento_service import MonitoramentoService
    repo = BudgetRepository(settings.sqlite_db_path, user_id=user.get("uid", user.get("id", 1)))
    return JSONResponse(content=MonitoramentoService(repo).varrer())

@router.get("/api/alertas")
async def listar_alertas(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    repo = BudgetRepository(settings.sqlite_db_path, user_id=user.get("uid", user.get("id", 1)))
    return JSONResponse(content=repo.list_thesis_alerts(active_only=True))

@router.get("/api/dss/feedback")
async def dss_feedback(request: Request):
    """Feedback do DSS: previsoes registradas x desfecho real."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    repo = BudgetRepository(settings.sqlite_db_path, user_id=user.get("uid", user.get("id", 1)))
    return JSONResponse(content=repo.feedback_dss())

@router.get("/api/coletores/cobertura")
async def coletores_cobertura(request: Request):
    """Cobertura dos coletores: visto/extraido/ignorado com motivo.

    Autenticado; a resposta nao traz URL, host nem segredo, so
    emissor, assunto/tipo resumido e contagens por coletor.
    """
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    from barsi.services.cobertura_coletores import relatorio
    repo = BudgetRepository(settings.sqlite_db_path, user_id=user.get("uid", user.get("id", 1)))
    return JSONResponse(content=relatorio(repo))


@router.get("/api/cotahist/resumo")
async def cotahist_resumo(request: Request):
    """COTAHIST importado: anos, tickers, linhas e periodo (preco bruto)."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    from barsi.services.cotahist import resumo
    return JSONResponse(content=resumo(settings.sqlite_db_path))


@router.get("/api/cotahist/{ticker}")
async def cotahist_historico(ticker: str, request: Request,
                             inicio: str = "2011-01-01",
                             fim: str = "2100-01-01",
                             garantir: bool = False):
    """Serie bruta oficial do ticker, cache-first.

    Por padrao so le o banco (anos_sem_dado declara o que falta);
    garantir=1 importa o ano faltante uma vez, filtrado, e apaga o ZIP.
    """
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    if garantir:
        # GET que baixa e grava nao e leitura: leitor nao dispara.
        require_role_action(request, action_type="edit")
    from barsi.services.cotahist import historico_bruto
    dados = await asyncio.to_thread(
        historico_bruto, settings.sqlite_db_path, ticker, inicio, fim,
        garantir)
    return JSONResponse(content=dados)


@router.get("/api/quant/risco")
async def quant_risco(request: Request):
    """Volatilidade, Sharpe, drawdown e VaR por ativo (price_history)."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    import sqlite3
    from barsi.domain.quant_risco import metricas
    conn = sqlite3.connect(settings.sqlite_db_path)
    resultado = {}
    for (ticker,) in conn.execute("SELECT DISTINCT ticker FROM price_history"):
        precos = [r[0] for r in conn.execute(
            "SELECT preco_fechamento FROM price_history WHERE ticker=?"
            " ORDER BY data_pregao", (ticker,))]
        resultado[ticker] = metricas(precos)
    conn.close()
    return JSONResponse(content=resultado)

@router.get("/api/quant/correlacao")
async def quant_correlacao(request: Request):
    """Pares mais correlacionados da carteira (series alinhadas por data)."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    import sqlite3
    from barsi.domain.quant_risco import pares_correlacao
    conn = sqlite3.connect(settings.sqlite_db_path)
    series = {}
    for ticker, data, preco in conn.execute(
            "SELECT ticker, data_pregao, preco_fechamento FROM price_history"
            " ORDER BY ticker, data_pregao"):
        series.setdefault(ticker, {})[data] = preco
    conn.close()
    return JSONResponse(content={"pares": pares_correlacao(series)})

@router.get("/api/quant/clusters")
async def quant_clusters(request: Request, k: int = 3):
    """Clusters de comportamento dos ativos (K-Means sobre retornos)."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    if not (2 <= k <= 10):
        raise HTTPException(status_code=422, detail="k deve estar entre 2 e 10.")
    import sqlite3
    from barsi.domain.quant_risco import clusterizar_ativos
    conn = sqlite3.connect(settings.sqlite_db_path)
    series = {}
    for ticker, preco in conn.execute(
            "SELECT ticker, preco_fechamento FROM price_history"
            " ORDER BY ticker, data_pregao"):
        series.setdefault(ticker, []).append(preco)
    conn.close()
    return JSONResponse(content=clusterizar_ativos(series, k=k))

@router.get("/api/quant/projecao")
async def quant_projecao(request: Request, aporte: float = 800.0, anos: int = 10):
    if not (1 <= anos <= 50) or not (0 <= aporte <= 1_000_000):
        raise HTTPException(status_code=422, detail="Parametros fora dos limites (anos 1-50, aporte 0-1e6).")
    """Monte Carlo do patrimonio com aportes mensais (percentis)."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    from barsi.domain.quant_risco import monte_carlo
    repo = BudgetRepository(settings.sqlite_db_path, user_id=user.get("uid", user.get("id", 1)))
    patrimonio = sum(p.qtd_antes * p.preco_atual for p in repo.load_positions())
    # Calibrado no backtest 2016-2025; conservador: retorno 12%, vol 18%.
    return JSONResponse(content={
        "patrimonio_atual": round(patrimonio, 2),
        **monte_carlo(patrimonio, aporte, anos * 12, 0.12, 0.18)})

@router.post("/api/notificacoes")
async def receber_notificacao(request: Request):
    """Recebe notificacao do celular (MacroDroid/Tasker) e classifica.

    Autenticacao por token compartilhado no header X-Notif-Token
    (env/.env BARSI_NOTIF_TOKEN). Proventos com ticker+valor entram
    em dividends_received; tudo fica registrado em notificacoes_celular.
    """
    import os
    import sqlite3
    from datetime import date as _date
    token_esperado = os.environ.get("BARSI_NOTIF_TOKEN", "")
    if not token_esperado:
        try:
            with open(".env", encoding="utf-8") as f:
                for linha in f:
                    if linha.startswith("BARSI_NOTIF_TOKEN="):
                        token_esperado = linha.split("=", 1)[1].strip().strip('"')
        except OSError:
            pass
    import hmac as _hmac
    if not token_esperado or not _hmac.compare_digest(
            request.headers.get("x-notif-token") or "", token_esperado):
        raise HTTPException(status_code=401, detail="Token invalido")
    from barsi.domain.notificacoes import extrair_payload, parse_notificacao
    corpo = await request.body()
    if len(corpo) > 16 * 1024:
        raise HTTPException(status_code=413, detail="Payload acima de 16 KB.")
    dados = extrair_payload(corpo)
    evento = parse_notificacao(str(dados.get("app", "")),
                               str(dados.get("titulo", "")),
                               str(dados.get("texto", "")))
    conn = sqlite3.connect(settings.sqlite_db_path)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS notificacoes_celular ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, app TEXT, tipo TEXT,"
        " valor REAL, ticker TEXT, titulo TEXT, texto TEXT,"
        " created_at TEXT DEFAULT (datetime('now')))")
    conn.execute(
        "INSERT INTO notificacoes_celular (app,tipo,valor,ticker,titulo,texto)"
        " VALUES (?,?,?,?,?,?)",
        (evento["app"], evento["tipo"], evento["valor"], evento["ticker"],
         evento["titulo"], evento["texto"]))
    if evento["tipo"] == "provento" and evento["ticker"] and evento["valor"]:
        hoje = _date.today().isoformat()
        ja_existe = conn.execute(
            "SELECT 1 FROM dividends_received WHERE ticker=? AND "
            "data_pagamento=? AND valor_total=? AND fonte='notificacao_celular'",
            (evento["ticker"], hoje, evento["valor"])).fetchone()
        if not ja_existe:
            conn.execute(
                "INSERT INTO dividends_received (ticker,data_pagamento,mes_ano,"
                "valor_total,valor_por_cota,quantidade,tipo,fonte,user_id)"
                " VALUES (?,?,?,?,0,0,'RENDIMENTO','notificacao_celular',1)",
                (evento["ticker"], hoje, hoje[:7], evento["valor"]))
    conn.commit()
    conn.close()
    return JSONResponse(content=evento)

@router.get("/api/notificacoes")
async def listar_notificacoes(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    import sqlite3
    conn = sqlite3.connect(settings.sqlite_db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM notificacoes_celular ORDER BY id DESC LIMIT 100")]
    except sqlite3.OperationalError:
        rows = []
    conn.close()
    return JSONResponse(content=rows)

@router.get("/api/quant/fronteira")
async def quant_fronteira(request: Request):
    """Fronteira eficiente + Kelly/CAPM por ativo (price_history)."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    import sqlite3
    from barsi.domain.quant_risco import (arrasto_volatilidade, capm,
                                          fronteira_eficiente, kelly, metricas)
    conn = sqlite3.connect(settings.sqlite_db_path)
    series = {}
    for (ticker,) in conn.execute("SELECT DISTINCT ticker FROM price_history"):
        series[ticker] = [r[0] for r in conn.execute(
            "SELECT preco_fechamento FROM price_history WHERE ticker=?"
            " ORDER BY data_pregao", (ticker,))]
    conn.close()
    por_ativo = {}
    for ticker, precos in series.items():
        m = metricas(precos)
        if "volatilidade_anualizada" in m:
            por_ativo[ticker] = {
                **m,
                "kelly": kelly(m["retorno_anualizado"], m["volatilidade_anualizada"]),
                "arrasto_volatilidade": arrasto_volatilidade(m["volatilidade_anualizada"]),
                "capm_beta_1": capm(1.0),
            }
    return JSONResponse(content={
        "fronteira": fronteira_eficiente(series), "por_ativo": por_ativo})

@router.get("/api/trade/{ticker}")
async def trade_analyze(ticker: str, request: Request):
    """Trade Score 0-100 (adaptado das skills ai-trading-claude)."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    import sqlite3
    from barsi.domain.trade_score import trade_score
    ticker = ticker.strip().upper()
    conn = sqlite3.connect(settings.sqlite_db_path)
    precos = [r[0] for r in conn.execute(
        "SELECT preco_fechamento FROM price_history WHERE ticker=?"
        " ORDER BY data_pregao", (ticker,))]
    conn.close()
    repo = BudgetRepository(settings.sqlite_db_path, user_id=user.get("uid", user.get("id", 1)))
    pos = next((p for p in repo.load_positions() if p.ticker == ticker), None)
    dy = (pos.div_proj / pos.preco_atual) if pos and pos.preco_atual else 0.0
    margem = pos.margem_seguranca if pos else None
    # Sentimento (roadmap 3.4): cache fresco ou coleta leve isolada;
    # falha/velho exclui o componente, nunca derruba a tela.
    sentimento_info = None
    sentimento = None
    try:
        from barsi.services.sentimento_noticias import obter_sentimento
        sentimento_info = await asyncio.to_thread(
            obter_sentimento, settings.sqlite_db_path, ticker)
        if sentimento_info.get("incluido"):
            sentimento = sentimento_info.get("componente")
    except Exception as exc:
        logger.warning("trade_sentimento_falhou", ticker=ticker,
                       error=str(exc))
        sentimento_info = {
            "incluido": False, "componente": None,
            "motivo_exclusao": "coleta de sentimento indisponivel; "
                               "componente fora da conta"}
    return JSONResponse(content={"ticker": ticker,
                                 **trade_score(
                                     precos, dy=dy, margem=margem,
                                     sentimento=sentimento,
                                     sentimento_info=sentimento_info)})

@router.get("/api/quant/market-maker")
async def quant_market_maker(request: Request, vol_implicita: float = 0.20):
    if not (0.01 <= vol_implicita <= 2.0):
        raise HTTPException(status_code=422, detail="vol_implicita fora dos limites (0.01-2.0).")
    """Simulacao theta x gamma: lucro do MM por vol realizada."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    from barsi.domain.market_maker import simular
    vols = (0.12, 0.16, 0.20, 0.24, 0.28)
    cenarios = [simular(vol_implicita=vol_implicita, vol_realizada=vr)
                for vr in vols]
    # Versao realista: custo de hedge de 5 bps por ajuste e gaps de
    # abertura (1% ao dia, salto de 5%), com a volatilidade total igual.
    realistas = [simular(vol_implicita=vol_implicita, vol_realizada=vr,
                         custo_hedge_bps=5.0, prob_gap_diaria=0.01,
                         gap_vol=0.05)
                 for vr in vols]
    return JSONResponse(content={"cenarios": cenarios,
                                 "cenarios_realistas": realistas})

# ----------------- SNAPSHOTS & BENCHMARKS -----------------

def _record_snapshot_logic(positions: List[Position], repo: BudgetRepository) -> Dict[str, Any]:
    soma_patrimonio = sum((p.qtd_antes or 0) * (p.preco_atual or 0.0) for p in positions)
    soma_cotas = sum(p.qtd_antes or 0 for p in positions)
    if soma_patrimonio <= 0:
        logger.warning("snapshot_skipped_empty_portfolio", cotas=soma_cotas)
        return {"status": "skipped", "reason": "empty_portfolio"}

    soma_aporte = sum((p.qtd_aporte or 0) * (p.preco_atual or 0.0) for p in positions)
    proventos_ano = sum(((p.qtd_antes or 0) + (p.qtd_aporte or 0)) * (p.div_proj or 0.0) for p in positions)
    setores = {}
    for p in positions:
        sec = p.setor or "B.E.S.T."
        val = (p.qtd_antes or 0) * (p.preco_atual or 0.0)
        setores[sec] = round(setores.get(sec, 0.0) + val, 2)

    today_str = datetime.now().strftime("%Y-%m-%d")
    repo.save_portfolio_snapshot(
        today_str,
        round(soma_patrimonio, 2),
        soma_cotas,
        dividendos_mes=round(proventos_ano / 12, 2),
        aporte_planejado=round(soma_aporte, 2),
        setores_json=json.dumps(setores, ensure_ascii=False)
    )
    return {"status": "ok", "snapshot_date": today_str, "patrimonio": round(soma_patrimonio, 2)}

@router.post("/api/snapshot/today")
async def record_today_snapshot(request: Request):
    require_role_action(request, action_type="edit")
    repo = get_user_budget_repo(request)
    positions = await get_canonical_positions(user_id=repo.user_id)
    return _record_snapshot_logic(positions, repo)

def get_real_benchmarks(snapshots: List[Dict[str, Any]]) -> Dict[str, Any]:
    import barsi.api.common as common
    try:
        import barsi.api.http as http_mod
        if getattr(http_mod, "_benchmarks_cache", None) is None:
            common._benchmarks_cache = None
            common._benchmarks_cache_time = 0.0
    except Exception:
        pass

    now = time.time()
    if common._benchmarks_cache and (now - common._benchmarks_cache_time) < 3600.0:
        return common._benchmarks_cache

    # 1. Retorno Carteira Real a partir dos snapshots do período
    carteira_ret = None
    if snapshots and len(snapshots) >= 2:
        val_inicial = float(snapshots[0].get("patrimonio_total") or 0.0)
        val_final = float(snapshots[-1].get("patrimonio_total") or 0.0)
        if val_inicial > 0:
            carteira_ret = round(((val_final / val_inicial) - 1.0) * 100.0, 2)

    # 2. IBOVESPA 12M (^BVSP) real via Yahoo Finance
    ibov_ret = None
    try:
        import yfinance as yf
        hist = yf.Ticker("^BVSP").history(period="1y", timeout=8)
        if hist is not None and not hist.empty and len(hist) > 10:
            c0 = float(hist["Close"].iloc[0])
            c1 = float(hist["Close"].iloc[-1])
            if c0 > 0:
                ibov_ret = round(((c1 / c0) - 1.0) * 100.0, 2)
    except Exception as e:
        logger.warn("ibov_benchmark_fetch_failed", error=str(e))

    # 3. IFIX 12M (IFIX.SA) real via Yahoo Finance
    ifix_ret = None
    try:
        import yfinance as yf
        hist_ifix = yf.Ticker("IFIX.SA").history(period="1y", timeout=8)
        if hist_ifix is not None and not hist_ifix.empty and len(hist_ifix) > 10:
            c0 = float(hist_ifix["Close"].iloc[0])
            c1 = float(hist_ifix["Close"].iloc[-1])
            if c0 > 0:
                ifix_ret = round(((c1 / c0) - 1.0) * 100.0, 2)
    except Exception as e:
        logger.warn("ifix_benchmark_fetch_failed", error=str(e))

    # 4. CDI 12M Real acumulado via Banco Central do Brasil (SGS Série 4390)
    cdi_ret = None
    try:
        bcb_url = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.4390/dados/ultimos/12?formato=json"
        req = urllib.request.Request(bcb_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            bcb_data = json.loads(resp.read().decode("utf-8"))
            if bcb_data and len(bcb_data) >= 11:
                acum = 1.0
                for m in bcb_data[-12:]:
                    acum *= (1.0 + float(m["valor"]) / 100.0)
                cdi_ret = round((acum - 1.0) * 100.0, 2)
            else:
                logger.warn("cdi_bcb_insufficient_data", count=len(bcb_data) if bcb_data else 0)
    except Exception as e:
        logger.warn("cdi_bcb_fetch_failed", error=str(e))
        cdi_ret = None

    spread_cdi = round(carteira_ret - cdi_ret, 2) if (carteira_ret is not None and cdi_ret is not None) else None
    spread_ibov = round(carteira_ret - ibov_ret, 2) if (carteira_ret is not None and ibov_ret is not None) else None

    result = {
        "carteira_12m": carteira_ret,
        "cdi_12m": cdi_ret,
        "ibov_12m": ibov_ret,
        "ifix_12m": ifix_ret,
        "spread_cdi": spread_cdi,
        "spread_ibov": spread_ibov,
        "fonte": "Yahoo Finance (^BVSP, IFIX.SA) & Banco Central do Brasil (SGS 4390)"
    }
    common._benchmarks_cache = result
    common._benchmarks_cache_time = now
    try:
        import barsi.api.http as http_mod
        http_mod._benchmarks_cache = result
        http_mod._benchmarks_cache_time = now
    except Exception:
        pass
    return result

@router.get("/api/analytics/benchmarks")
async def get_benchmarks(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    budget_repo = get_user_budget_repo(request)
    snapshots = budget_repo.get_portfolio_snapshots(12)
    return await asyncio.to_thread(get_real_benchmarks, snapshots)

@router.get("/api/analytics/data")
async def get_analytics_data(request: Request, months: int = 12):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")

    positions = await get_canonical_positions(
        user_id=get_user_budget_repo(request).user_id)

    soma_patrimonio = 0.0
    soma_cotas = 0
    proventos_ano = 0.0
    setores = {}

    for p in positions:
        atualizar_posicao_quant(p, p.preco_atual, p.div_proj)
        val = (p.qtd_antes or 0) * (p.preco_atual or 0.0)
        soma_patrimonio += val
        soma_cotas += (p.qtd_antes or 0)
        proventos_ano += ((p.qtd_antes or 0) + (p.qtd_aporte or 0)) * (p.div_proj or 0.0)

        setor = p.setor or "B.E.S.T."
        setores[setor] = round(setores.get(setor, 0.0) + val, 2)

    budget_repo = get_user_budget_repo(request)
    if not positions or soma_patrimonio <= 0:
        snapshots = []
    else:
        snapshots = budget_repo.build_real_portfolio_snapshots(limit_months=months)
        if not snapshots or len(snapshots) < 3:
            budget_repo.seed_initial_snapshots_if_empty(round(soma_patrimonio, 2), soma_cotas, setores)
            snapshots = budget_repo.get_portfolio_snapshots(months)

    dividendos = []
    for s in (snapshots[-6:] if len(snapshots) >= 6 else snapshots):
        ym_parts = s["data_snapshot"].split("-")
        mes_str = f"{ym_parts[1]}/{ym_parts[0][2:]}" if len(ym_parts) >= 2 else s["data_snapshot"]
        div_real = s.get("dividendos_mes", 0.0)
        growth_multiplier = 1.0 + settings.div_growth_projection_rate
        dividendos.append({
            "mes": mes_str,
            "realizado": round(div_real, 2),
            "projetado": round(div_real * growth_multiplier, 2)
        })

    return {
        "patrimonio_atual": round(soma_patrimonio, 2),
        "proventos_proj_ano": round(proventos_ano, 2),
        "snapshots": snapshots,
        "setores": setores,
        "dividendos": dividendos
    }

# ----------------- SNOWBALL & DIVIDENDOS -----------------

@router.post("/api/snowball/simulate")
async def simulate_snowball_api(req: SnowballSimulateRequest, request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    repo = get_user_budget_repo(request)
    service = SnowballBacktestService(repo)
    try:
        res = service.simulate_snowball(
            aporte_mensal=req.aporte_mensal,
            taxa_reinvestimento=req.taxa_reinvestimento,
            anos=req.anos,
            dy_base=req.dy_base,
            crescimento_anual_proventos=req.crescimento_anual_proventos,
            valor_inicial=req.valor_inicial
        )
        return JSONResponse(content=res)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

# ----------------- PROVENTOS REAIS (DIVIDENDOS) -----------------

@router.get("/api/dividends")
async def get_dividends_endpoint(
    request: Request,
    ticker: Optional[str] = None,
    mes_ano: Optional[str] = None,
    year: Optional[int] = None
):
    """Retorna o histórico de proventos reais recebidos, agrupamentos mensais e total geral."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    repo = get_user_budget_repo(request)
    records = repo.list_dividends_received(ticker=ticker, mes_ano=mes_ano, year=year)
    monthly_summary = repo.get_dividends_summary_by_month(months=12)
    total = repo.get_total_dividends_received(year=year)
    return {
        "total": total,
        "monthly_summary": monthly_summary,
        "records": records
    }

@router.post("/api/dividends")
async def record_dividend_endpoint(req: DividendItem, request: Request):
    """Registra manualmente ou importa um dividendo real recebido no SQLite."""
    require_role_action(request, action_type="edit")
    repo = get_user_budget_repo(request)
    new_id = repo.record_dividend_received(
        ticker=req.ticker,
        data_pagamento=req.data_pagamento,
        valor_total=req.valor_total,
        valor_por_cota=req.valor_por_cota or 0.0,
        quantidade=req.quantidade or 0,
        tipo=req.tipo or "DIVIDENDO",
        fonte=req.fonte or "manual"
    )
    return {"ok": True, "id": new_id, "ticker": req.ticker, "valor_total": req.valor_total}

# ----------------- RECARGA DE MODELOS & PIPELINE DE ANÁLISE -----------------

@router.post("/api/dss/reload")
async def reload_dss(request: Request):
    """Recarrega os pesos do modelo DividendSustainabilityScorer em tempo de execução."""
    require_role_action(request, action_type="admin")
    from barsi.domain.quant_ai import DividendSustainabilityScorer
    DividendSustainabilityScorer.reload()
    return {"ok": True, "message": "Pesos DSS recarregados com sucesso"}

@router.post("/api/run")
async def trigger_run_web(request: Request):
    require_role_action(request, action_type="run")
    import barsi.api.common as common_mod
    service = get_sync_service()
    summary = await service.execute_run()
    common_mod.LAST_RUN_SUMMARY = summary
    try:
        import barsi.api.http as http_mod
        http_mod.LAST_RUN_SUMMARY = summary
    except Exception:
        pass
    invalidate_canonical_positions_cache()

    try:
        repo = get_user_budget_repo(request)
        positions = await get_canonical_positions(user_id=repo.user_id)
        _record_snapshot_logic(positions, repo)
    except Exception as exc:
        logger.warning("run_snapshot_save_failed", error=str(exc))

    return summary.model_dump()
