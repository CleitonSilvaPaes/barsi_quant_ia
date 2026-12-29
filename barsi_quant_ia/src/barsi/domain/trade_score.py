"""Trade Score 0-100 adaptado das skills ai-trading-claude.

Versao deterministica e leve para a TV Box (sem LLM): tecnica
(tendencia/momentum), fundamental (DY/perenidade), risco
(volatilidade/drawdown), tese (margem Barsi) e sentimento de
noticias (roadmap 3.4, Google News RSS publico via
services/sentimento_noticias).

Pesos: tecnica 25, fundamental 25, risco 15, tese 15 somam 80.
Sentimento entra com peso pequeno de 5 (os demais sao reescalados
para 95) ate provar valor fora da amostra; criterio para aumentar
declarado no servico de sentimento. Sem dado fresco de sentimento,
o componente sai da conta e os demais sao reescalados para 100:
nunca neutro disfarcado de medido.
"""
from typing import Any, Dict, Optional, Sequence

from barsi.domain.quant_risco import metricas, retornos

PESO_SENTIMENTO = 0.05


def _media(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def trade_score(precos: Sequence[float], dy: float = 0.0,
                perenidade: float = 0.85,
                margem: Optional[float] = None,
                sentimento: Optional[float] = None,
                sentimento_info: Optional[Dict[str, Any]] = None,
                ) -> Dict[str, Any]:
    if len(precos) < 30:
        return {"erro": "historico insuficiente (min. 30 pregoes)"}
    preco = precos[-1]
    ma_curta = _media(precos[-10:])
    ma_longa = _media(precos[-30:])
    tendencia = 50.0 + (25.0 if preco > ma_curta else -25.0) \
        + (25.0 if ma_curta > ma_longa else -25.0)
    r = retornos(precos[-15:])
    ganhos = sum(x for x in r if x > 0)
    perdas = -sum(x for x in r if x < 0)
    rsi = 100.0 if perdas == 0 else 100.0 - 100.0 / (1.0 + ganhos / perdas)
    momentum = 100.0 - abs(rsi - 55.0) * 1.5  # otimo perto de 55
    tecnica = max(0.0, min(100.0, 0.6 * tendencia + 0.4 * momentum))

    fundamental = max(0.0, min(100.0,
                               min(dy / 0.12, 1.0) * 60.0 + perenidade * 40.0))
    m = metricas(precos)
    vol = m.get("volatilidade_anualizada", 0.3)
    dd = abs(m.get("drawdown_maximo", 0.0))
    risco = max(0.0, min(100.0, 100.0 - vol * 150.0 - dd * 100.0))
    tese = 50.0 if margem is None else max(0.0, min(100.0, 50.0 + margem * 2.0))

    base = 0.25 * tecnica + 0.25 * fundamental + 0.15 * risco + 0.15 * tese
    if sentimento is None:
        score = round(base / 0.80, 1)
        pesos = {"tecnica": 31.25, "fundamental": 31.25, "sentimento": 0.0,
                 "risco": 18.75, "tese": 18.75}
        sentimento_comp = None
    else:
        sentimento_comp = round(max(0.0, min(100.0, sentimento)), 1)
        score = round(base / 0.80 * (1.0 - PESO_SENTIMENTO)
                      + PESO_SENTIMENTO * sentimento_comp, 1)
        pesos = {"tecnica": 29.69, "fundamental": 29.69,
                 "sentimento": PESO_SENTIMENTO * 100.0,
                 "risco": 17.81, "tese": 17.81}
    if score >= 85:
        grau, sinal = "A+", "Compra forte (conviccao alta)"
    elif score >= 70:
        grau, sinal = "A", "Favoravel, riscos administraveis"
    elif score >= 55:
        grau, sinal = "B", "Manter/acumular com confirmacao"
    elif score >= 40:
        grau, sinal = "C", "Neutro, sem vantagem clara"
    elif score >= 25:
        grau, sinal = "D", "Cautela"
    else:
        grau, sinal = "F", "Evitar"
    return {
        "score": score, "grau": grau, "sinal": sinal,
        "componentes": {
            "tecnica": round(tecnica, 1), "fundamental": round(fundamental, 1),
            "sentimento": sentimento_comp, "risco": round(risco, 1),
            "tese": round(tese, 1)},
        "pesos_pct": pesos,
        "sentimento_info": sentimento_info or {
            "incluido": sentimento is not None,
            "motivo_exclusao": None if sentimento is not None else
            "sem dado de sentimento nesta chamada; componente fora da conta",
        },
        "rsi14": round(rsi, 1), "preco": preco,
        "metricas": m,
        "aviso": "Pesquisa educacional, nao e recomendacao de investimento.",
    }
