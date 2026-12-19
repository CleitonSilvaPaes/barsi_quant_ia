"""Metricas quantitativas de risco/retorno (funcoes puras).

Retornos simples diarios/mensais -> volatilidade anualizada, Sharpe
(excesso sobre a taxa livre de risco), drawdown maximo, VaR historico
e beta contra um benchmark. Sem dependencias: roda na TV Box.
"""
import math
from typing import Dict, List, Sequence


def retornos(precos: Sequence[float]) -> List[float]:
    return [precos[i] / precos[i - 1] - 1.0
            for i in range(1, len(precos)) if precos[i - 1] > 0]


def _media(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _desvio(xs: Sequence[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = _media(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def metricas(precos: Sequence[float], periodos_ano: int = 252,
             taxa_livre_ano: float = 0.1075) -> Dict[str, float]:
    """CDI ~10,75% a.a. como taxa livre de risco padrao (ajustavel)."""
    r = retornos(precos)
    if len(r) < 2:
        return {"amostras": len(r)}
    vol = _desvio(r) * math.sqrt(periodos_ano)
    retorno_ano = (1.0 + _media(r)) ** periodos_ano - 1.0
    sharpe = (retorno_ano - taxa_livre_ano) / vol if vol > 0 else 0.0
    pico, dd_max = precos[0], 0.0
    for p in precos:
        pico = max(pico, p)
        dd_max = min(dd_max, p / pico - 1.0)
    ordenados = sorted(r)
    var95 = ordenados[max(0, int(0.05 * len(ordenados)) - 1)]
    return {
        "amostras": len(r),
        "retorno_anualizado": round(retorno_ano, 4),
        "volatilidade_anualizada": round(vol, 4),
        "sharpe": round(sharpe, 3),
        "drawdown_maximo": round(dd_max, 4),
        "var95_periodo": round(var95, 4),
    }


def beta(precos_ativo: Sequence[float], precos_benchmark: Sequence[float]) -> float:
    ra, rb = retornos(precos_ativo), retornos(precos_benchmark)
    n = min(len(ra), len(rb))
    if n < 2:
        return 0.0
    ra, rb = ra[-n:], rb[-n:]
    ma, mb = _media(ra), _media(rb)
    var_b = sum((x - mb) ** 2 for x in rb)
    if var_b == 0:
        return 0.0
    cov = sum((a - ma) * (b - mb) for a, b in zip(ra, rb))
    return round(cov / var_b, 3)
