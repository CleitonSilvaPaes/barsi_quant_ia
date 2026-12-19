"""Metricas quantitativas de risco/retorno (funcoes puras).

Retornos simples diarios/mensais -> volatilidade anualizada, Sharpe
(excesso sobre a taxa livre de risco), drawdown maximo, VaR historico
e beta contra um benchmark. Sem dependencias: roda na TV Box.
"""
import math
from itertools import combinations
from typing import Dict, List, Mapping, Sequence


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


def correlacao(precos_a: Sequence[float], precos_b: Sequence[float]) -> float:
    ra, rb = retornos(precos_a), retornos(precos_b)
    n = min(len(ra), len(rb))
    if n < 2:
        return 0.0
    ra, rb = ra[-n:], rb[-n:]
    ma, mb = _media(ra), _media(rb)
    num = sum((a - ma) * (b - mb) for a, b in zip(ra, rb))
    den = math.sqrt(sum((a - ma) ** 2 for a in ra) * sum((b - mb) ** 2 for b in rb))
    return round(num / den, 3) if den else 0.0


def monte_carlo(patrimonio: float, aporte_mensal: float, meses: int,
                retorno_ano: float, vol_ano: float,
                simulacoes: int = 2000, seed: int = 42) -> Dict[str, float]:
    """Projecao de patrimonio com aportes: percentis 10/50/90.

    Retornos mensais lognormais calibrados em retorno/vol anuais
    (cap. 15 do roadmap quant). Deterministico com seed fixa.
    """
    import random
    rng = random.Random(seed)
    mu_m = math.log1p(retorno_ano) / 12.0
    sigma_m = vol_ano / math.sqrt(12.0)
    finais = []
    for _ in range(simulacoes):
        valor = patrimonio
        for _ in range(meses):
            valor = (valor + aporte_mensal) * math.exp(
                rng.gauss(mu_m - sigma_m ** 2 / 2.0, sigma_m))
        finais.append(valor)
    finais.sort()
    def pct(p: float) -> float:
        return round(finais[min(simulacoes - 1, int(p * simulacoes))], 2)
    return {"p10": pct(0.10), "p50": pct(0.50), "p90": pct(0.90),
            "meses": meses, "aporte_mensal": aporte_mensal}


def pares_correlacao(series: Mapping[str, Mapping[str, float]],
                     minimo: int = 10, top: int = 5) -> List[Dict[str, object]]:
    """Pares mais correlacionados, alinhando as series pela data do pregao.

    Alinhar por data (e nao pela posicao na lista) evita comparar pregoes
    diferentes quando um ativo tem buracos no historico.
    """
    pares = []
    for a, b in combinations(sorted(series), 2):
        datas = sorted(set(series[a]) & set(series[b]))
        if len(datas) < minimo:
            continue
        pares.append({
            "a": a, "b": b,
            "correlacao": correlacao([series[a][d] for d in datas],
                                      [series[b][d] for d in datas]),
            "amostras": len(datas) - 1,
        })
    pares.sort(key=lambda par: abs(par["correlacao"]), reverse=True)
    return pares[:top]
