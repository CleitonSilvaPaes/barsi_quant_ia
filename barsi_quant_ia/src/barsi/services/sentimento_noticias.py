"""Sentimento de noticias para o Trade Score (roadmap 3.4).

Fonte: Google News RSS publico, sem chave e sem conta, consultado so
pelo ticker. A consulta antiga ("ticker dividendos proventos B3")
enviesava o lexico, porque toda manchete trazia "dividendo/provento";
a consulta por ticker traz noticia geral do ativo.

Regras honestas:
- So manchete com o ticker no titulo e publicada nos ultimos 14 dias.
- Minimo de 3 manchetes relevantes e 3 pontuadas pelo lexico,
  com encolhimento por evidencia (n/(n+2));
  abaixo disso o componente sai da conta, declarado, nunca vira
  neutro disfarcado de medido.
- Cache de 24h no SQLite (historico completo em sentimento_trade,
  para avaliacao fora da amostra depois). Cache velho com coleta
  falhando tambem sai da conta: dado velho nao pontua.
- Peso pequeno (5%) ate provar valor. Criterio para aumentar:
  pelo menos 6 meses e 100 ticker-dias registrados, e estudo
  walk-forward mostrando que o componente melhora a ordenacao do
  Trade Score contra o mesmo score sem sentimento, com criterio
  declarado antes de ver o numero. Sem isso, o peso nao sobe.
- Falha de rede/parse e isolada: retorna exclusao declarada e nunca
  derruba tela nem varredura.
"""
import json
import time
import sqlite3
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional

import httpx

from barsi.domain.quant_ai import SentimentNLPNeuralNet
from barsi.infra.logging import logger

FONTE = "Google News RSS (publico, sem chave)"
PESO_PCT = 5.0
JANELA_DIAS = 14
CACHE_HORAS = 24.0
MIN_MANCHETES = 3
MIN_PONTUADAS = 3
CRITERIO_PESO = (
    "Peso de 5% ate provar valor: aumentar so com 6+ meses e 100+ "
    "ticker-dias registrados e estudo walk-forward, com criterio "
    "declarado antes, mostrando melhora contra o score sem sentimento."
)
_MAX_BYTES = 512 * 1024

_DDL = """
CREATE TABLE IF NOT EXISTS sentimento_trade (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    score REAL NOT NULL,              -- -1..1 (lexico financeiro)
    componente REAL NOT NULL,         -- 0..100
    rotulo TEXT NOT NULL,             -- POSITIVO|NEUTRO|CAUTELA
    fonte TEXT NOT NULL,
    coletado_em TEXT NOT NULL,        -- ISO UTC
    noticia_mais_recente_em TEXT,     -- ISO UTC
    manchetes INTEGER NOT NULL,
    termos INTEGER NOT NULL,
    titulos_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_sentimento_trade_lookup
    ON sentimento_trade(ticker, coletado_em DESC, id DESC);
"""


def _agora(agora: Optional[datetime]) -> datetime:
    agora = agora or datetime.now(timezone.utc)
    if agora.tzinfo is None:
        agora = agora.replace(tzinfo=timezone.utc)
    return agora.astimezone(timezone.utc)


def _excluido(motivo: str, **extra: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "incluido": False,
        "componente": None,
        "score": None,
        "rotulo": None,
        "fonte": FONTE,
        "peso_pct": 0.0,
        "motivo_exclusao": motivo,
        "criterio_peso": CRITERIO_PESO,
    }
    base.update(extra)
    return base


def avaliar_manchetes(ticker: str, itens: List[Dict[str, Any]],
                      agora: Optional[datetime] = None) -> Dict[str, Any]:
    """Pontua manchetes ja coletadas; pura e testavel sem rede.

    itens: [{"titulo": str, "publicado_em": datetime}, ...]
    """
    agora = _agora(agora)
    ticker = ticker.strip().upper()
    limite = agora - timedelta(days=JANELA_DIAS)
    vistos = set()
    relevantes = []
    for item in itens:
        titulo = " ".join(str(item.get("titulo") or "").split())
        publicado = item.get("publicado_em")
        if not titulo or not isinstance(publicado, datetime):
            continue
        publicado = _agora(publicado)
        if publicado < limite or publicado > agora + timedelta(days=1):
            continue
        if ticker not in titulo.upper():
            continue
        chave = titulo.lower()
        if chave in vistos:
            continue
        vistos.add(chave)
        relevantes.append((titulo, publicado))
    if len(relevantes) < MIN_MANCHETES:
        return _excluido(
            f"so {len(relevantes)} manchete(s) com {ticker} nos ultimos "
            f"{JANELA_DIAS} dias (minimo {MIN_MANCHETES})",
            manchetes=len(relevantes))
    modelo = SentimentNLPNeuralNet()
    scores: List[float] = []
    termos = 0
    for titulo, _ in relevantes:
        tokens = modelo._tokenize(titulo)
        hits = [t for t in tokens if t in modelo.lexicon_weights]
        if not hits:
            continue
        termos += len(hits)
        score, _rotulo = modelo.predict_sentiment(titulo)
        scores.append(score)
    if len(scores) < MIN_PONTUADAS or termos == 0:
        return _excluido(
            f"so {len(scores)} manchete(s) com termo do lexico financeiro "
            f"(minimo {MIN_PONTUADAS}); sem sinal medido suficiente, "
            "componente fora da conta",
            manchetes=len(relevantes), manchetes_pontuadas=len(scores),
            termos=termos)
    # Encolhimento por evidencia: poucas manchetes pontuadas puxam
    # o score para o centro em vez de fingir conviccao.
    fator = len(scores) / (len(scores) + 2.0)
    score = round(sum(scores) / len(scores) * fator, 3)
    rotulo = "POSITIVO" if score >= 0.25 else (
        "CAUTELA" if score <= -0.25 else "NEUTRO")
    mais_recente = max(p for _, p in relevantes)
    return {
        "incluido": True,
        "componente": round(50.0 + 50.0 * score, 1),
        "score": score,
        "rotulo": rotulo,
        "fonte": FONTE,
        "peso_pct": PESO_PCT,
        "motivo_exclusao": None,
        "criterio_peso": CRITERIO_PESO,
        "manchetes": len(relevantes),
        "manchetes_pontuadas": len(scores),
        "termos": termos,
        "noticia_mais_recente_em": mais_recente.isoformat(),
        "idade_noticia_dias": round(
            max(0.0, (agora - mais_recente).total_seconds()) / 86400.0, 1),
        "titulos": [t for t, _ in relevantes[:5]],
    }


def _buscar_rss(ticker: str) -> List[Dict[str, Any]]:
    url = ("https://news.google.com/rss/search?q="
           + urllib.parse.quote(ticker)
           + "&hl=pt-BR&gl=BR&ceid=BR:pt-419")
    resp = httpx.get(
        url, timeout=5.0, trust_env=False,
        headers={"User-Agent": "Mozilla/5.0 (compatible; BarsiQuantIA)"})
    resp.raise_for_status()
    conteudo = resp.content[:_MAX_BYTES]
    raiz = ET.fromstring(conteudo)
    itens = []
    for item in raiz.findall("./channel/item"):
        titulo = item.findtext("title") or ""
        bruto = item.findtext("pubDate") or ""
        try:
            publicado = parsedate_to_datetime(bruto)
        except (TypeError, ValueError):
            continue
        if publicado is None:
            continue
        itens.append({"titulo": titulo, "publicado_em": publicado})
    return itens


def _garantir_tabela(conn: sqlite3.Connection) -> None:
    conn.executescript(_DDL)


def _ultimo_registro(db_path: str, ticker: str) -> Optional[Dict[str, Any]]:
    try:
        with sqlite3.connect(db_path) as conn:
            _garantir_tabela(conn)
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM sentimento_trade WHERE ticker=?"
                " ORDER BY coletado_em DESC, id DESC LIMIT 1",
                (ticker,)).fetchone()
            return dict(row) if row else None
    except sqlite3.Error:
        return None


def _do_registro(row: Dict[str, Any], agora: datetime) -> Dict[str, Any]:
    coletado = datetime.fromisoformat(row["coletado_em"])
    recente = row.get("noticia_mais_recente_em")
    idade_noticia = None
    if recente:
        idade_noticia = round(max(
            0.0, (agora - datetime.fromisoformat(recente)).total_seconds()
        ) / 86400.0, 1)
    return {
        "incluido": True,
        "componente": row["componente"],
        "score": row["score"],
        "rotulo": row["rotulo"],
        "fonte": row["fonte"],
        "peso_pct": PESO_PCT,
        "motivo_exclusao": None,
        "criterio_peso": CRITERIO_PESO,
        "coletado_em": row["coletado_em"],
        "idade_coleta_horas": round(
            max(0.0, (agora - coletado).total_seconds()) / 3600.0, 1),
        "noticia_mais_recente_em": recente,
        "idade_noticia_dias": idade_noticia,
        "manchetes": row["manchetes"],
        "termos": row["termos"],
        "titulos": json.loads(row.get("titulos_json") or "[]"),
    }


def coletar_e_registrar(
        db_path: str, ticker: str,
        agora: Optional[datetime] = None,
        buscar: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Coleta, pontua e grava historico; falha vira exclusao declarada."""
    agora = _agora(agora)
    ticker = ticker.strip().upper()
    try:
        itens = (buscar or _buscar_rss)(ticker)
    except Exception as exc:  # rede/parse nunca derruba tela nem scan
        logger.warning("sentimento_coleta_falhou", ticker=ticker,
                       error=str(exc))
        limitada = isinstance(exc, httpx.HTTPStatusError) and \
            exc.response is not None and exc.response.status_code == 429
        return _excluido(
            "fonte limitou as consultas (HTTP 429); componente fora "
            "da conta ate a proxima coleta" if limitada else
            f"fonte indisponivel na coleta ({type(exc).__name__})",
            fonte_limitada=limitada)
    resultado = avaliar_manchetes(ticker, itens, agora=agora)
    if not resultado["incluido"]:
        return resultado
    resultado["coletado_em"] = agora.isoformat()
    resultado["idade_coleta_horas"] = 0.0
    try:
        with sqlite3.connect(db_path) as conn:
            _garantir_tabela(conn)
            conn.execute(
                "INSERT INTO sentimento_trade (ticker, score, componente,"
                " rotulo, fonte, coletado_em, noticia_mais_recente_em,"
                " manchetes, termos, titulos_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ticker, resultado["score"], resultado["componente"],
                 resultado["rotulo"], FONTE, resultado["coletado_em"],
                 resultado["noticia_mais_recente_em"],
                 resultado["manchetes"], resultado["termos"],
                 json.dumps(resultado["titulos"], ensure_ascii=False)))
            conn.commit()
    except sqlite3.Error as exc:
        logger.warning("sentimento_registro_falhou", ticker=ticker,
                       error=str(exc))
        return _excluido("coleta ok, mas registro local falhou")
    return resultado


def obter_sentimento(
        db_path: str, ticker: str,
        agora: Optional[datetime] = None,
        buscar: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Cache fresco (<=24h) vale; senao coleta. Velho nao pontua."""
    agora = _agora(agora)
    ticker = ticker.strip().upper()
    row = _ultimo_registro(db_path, ticker)
    if row:
        coletado = datetime.fromisoformat(row["coletado_em"])
        idade_h = (agora - coletado).total_seconds() / 3600.0
        recente = row.get("noticia_mais_recente_em")
        idade_noticia_d = None
        if recente:
            idade_noticia_d = (
                agora - datetime.fromisoformat(recente)).total_seconds() / 86400.0
        if idade_h <= CACHE_HORAS and (
                idade_noticia_d is None or idade_noticia_d <= JANELA_DIAS):
            return _do_registro(row, agora)
    return coletar_e_registrar(db_path, ticker, agora=agora, buscar=buscar)


def coletar_carteira(db_path: str, tickers: List[str],
                     agora: Optional[datetime] = None,
                     pausa_seg: float = 1.0) -> Dict[str, Any]:
    """Coleta da varredura das 9h; falha isolada por ticker.

    Pausa entre tickers para respeitar a fonte publica; HTTP 429
    interrompe a coleta do dia em vez de insistir.
    """
    coletados = excluidos = 0
    for i, ticker in enumerate(tickers):
        if i and pausa_seg:
            time.sleep(pausa_seg)
        try:
            r = obter_sentimento(db_path, ticker, agora=agora)
        except Exception as exc:  # nunca derruba a varredura
            logger.warning("sentimento_carteira_falhou", ticker=ticker,
                           error=str(exc))
            excluidos += 1
            continue
        if r.get("incluido"):
            coletados += 1
        else:
            excluidos += 1
        if r.get("fonte_limitada"):
            excluidos += len(tickers) - i - 1
            break
    return {"coletados": coletados, "excluidos": excluidos}
