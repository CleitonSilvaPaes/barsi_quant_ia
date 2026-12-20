"""Simulacao theta x gamma do formador de mercado (market maker).

Replica o experimento classico: o MM vende uma call pelo preco de
Black-Scholes (vol implicita) + meio spread, faz delta-hedge diario
comprando/vendendo a acao, e o resultado depende da volatilidade
realizada vs implicita. Theta e a receita; gamma, o custo do hedge.
"""
import math
import random
from typing import Dict, List


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_call(spot: float, strike: float, tempo: float, vol: float,
            taxa: float = 0.0) -> float:
    if tempo <= 0:
        return max(spot - strike, 0.0)
    d1 = (math.log(spot / strike) + (taxa + vol ** 2 / 2) * tempo) / (vol * math.sqrt(tempo))
    d2 = d1 - vol * math.sqrt(tempo)
    return spot * _norm_cdf(d1) - strike * math.exp(-taxa * tempo) * _norm_cdf(d2)


def bs_delta(spot: float, strike: float, tempo: float, vol: float,
             taxa: float = 0.0) -> float:
    if tempo <= 0:
        return 1.0 if spot > strike else 0.0
    d1 = (math.log(spot / strike) + (taxa + vol ** 2 / 2) * tempo) / (vol * math.sqrt(tempo))
    return _norm_cdf(d1)


def simular(vol_implicita: float = 0.20, vol_realizada: float = 0.16,
            spot: float = 100.0, strike: float = 100.0, dias: int = 30,
            spread: float = 0.20, simulacoes: int = 2000,
            seed: int = 42) -> Dict[str, float]:
    """Lucro medio por call vendida com delta-hedge diario."""
    rng = random.Random(seed)
    tempo_total = dias / 252.0
    dt = tempo_total / dias
    preco_justo = bs_call(spot, strike, tempo_total, vol_implicita)
    premio = preco_justo + spread / 2.0  # vende no ask
    lucros: List[float] = []
    for _ in range(simulacoes):
        s = spot
        caixa = premio
        acoes = bs_delta(s, strike, tempo_total, vol_implicita)
        caixa -= acoes * s
        for dia in range(1, dias + 1):
            s *= math.exp(rng.gauss(-vol_realizada ** 2 / 2 * dt,
                                    vol_realizada * math.sqrt(dt)))
            tempo_restante = tempo_total - dia * dt
            novo_delta = bs_delta(s, strike, max(tempo_restante, 0.0),
                                  vol_implicita)
            caixa -= (novo_delta - acoes) * s
            acoes = novo_delta
        caixa += acoes * s - max(s - strike, 0.0)
        lucros.append(caixa)
    media = sum(lucros) / len(lucros)
    desvio = math.sqrt(sum((x - media) ** 2 for x in lucros) / len(lucros))
    return {
        "vol_implicita": vol_implicita, "vol_realizada": vol_realizada,
        "preco_justo": round(preco_justo, 2), "premio_vendido": round(premio, 2),
        "lucro_medio": round(media, 2), "desvio": round(desvio, 2),
        "pct_lucrativas": round(sum(1 for x in lucros if x > 0) / len(lucros), 3),
    }
