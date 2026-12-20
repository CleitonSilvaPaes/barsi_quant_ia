"""Trade Score 0-100 adaptado das skills ai-trading-claude.

Versao deterministica e leve para a TV Box (sem LLM): tecnica
(tendencia/momentum), fundamental (DY/perenidade), risco
(volatilidade/drawdown) e tese (margem Barsi). Pesos do original:
tecnica 25, fundamental 25, sentimento 20 (sem fonte -> neutro
declarado), risco 15, tese 15.
"""
from typing import Any, Dict, List, Optional, Sequence

from barsi.domain.quant_risco import metricas, retornos


def _media(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def trade_score(precos: Sequence[float], dy: float = 0.0,
                perenidade: float = 0.85,
                margem: Optional[float] = None) -> Dict[str, Any]:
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
    sentimento = 50.0  # sem fonte de noticias aqui: neutro declarado
    tese = 50.0 if margem is None else max(0.0, min(100.0, 50.0 + margem * 2.0))

    score = round(0.25 * tecnica + 0.25 * fundamental + 0.20 * sentimento
                  + 0.15 * risco + 0.15 * tese, 1)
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
            "sentimento": sentimento, "risco": round(risco, 1),
            "tese": round(tese, 1)},
        "rsi14": round(rsi, 1), "preco": preco,
        "metricas": m,
        "aviso": "Pesquisa educacional, nao e recomendacao de investimento.",
    }
