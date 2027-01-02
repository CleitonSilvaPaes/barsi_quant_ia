"""Metricas quantitativas de risco/retorno (funcoes puras).

Retornos simples diarios/mensais -> volatilidade anualizada, Sharpe
(excesso sobre a taxa livre de risco), drawdown maximo, VaR historico
e beta contra um benchmark. Sem dependencias: roda na TV Box.
"""
import math
from itertools import combinations
from typing import Any, Dict, List, Mapping, Sequence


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
    """CDI ~10,75% a.a. como taxa livre de risco padrao (ajustavel).

    Nucleo Rust quando a lib nova esta presente (medido na caixa em
    2027-01-01: 20 ms para os 10 ativos em Python); paridade exata nos
    valores arredondados, fallback Python sem a lib.
    """
    from barsi.domain.native_core import metricas_native
    nativo = metricas_native(list(precos), periodos_ano, taxa_livre_ano)
    if nativo is not None:
        return nativo
    return _metricas_python(precos, periodos_ano, taxa_livre_ano)


def _metricas_python(precos: Sequence[float], periodos_ano: int = 252,
                     taxa_livre_ano: float = 0.1075) -> Dict[str, float]:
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
    from barsi.domain.native_core import monte_carlo_native
    nativo = monte_carlo_native(patrimonio, aporte_mensal, meses,
                                retorno_ano, vol_ano, simulacoes, seed)
    if nativo is not None:
        return nativo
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

    Nucleo Rust quando a lib nova esta presente (medido na caixa em
    2027-01-01: 239 ms em Python para 10 ativos x 508 pregoes, o maior
    resto em Python da tela /quant); paridade exata, fallback Python.
    """
    from barsi.domain.native_core import pares_correlacao_native
    nativo = pares_correlacao_native(sorted(series), series, minimo)
    if nativo is not None:
        nativo.sort(key=lambda par: abs(par["correlacao"]), reverse=True)
        return nativo[:top]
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


def kelly(retorno_esperado: float, volatilidade: float,
          taxa_livre: float = 0.1075) -> float:
    """Fracao de Kelly (cap. 14): quanto do capital arriscar.

    f* = (mu - rf) / sigma^2. Usamos meio-Kelly na pratica por
    prudencia; aqui retornamos o Kelly cheio, limitado a [0, 1].
    """
    if volatilidade <= 0:
        return 0.0
    return round(min(max((retorno_esperado - taxa_livre) / volatilidade ** 2, 0.0), 1.0), 3)


def capm(beta_ativo: float, retorno_mercado: float = 0.14,
         taxa_livre: float = 0.1075) -> float:
    """Retorno esperado pelo CAPM (cap. 13): rf + beta*(rm - rf)."""
    return round(taxa_livre + beta_ativo * (retorno_mercado - taxa_livre), 4)


def arrasto_volatilidade(vol_ano: float) -> float:
    """Volatility drag (cap. 9): crescimento geometrico perde sigma^2/2."""
    return round(vol_ano ** 2 / 2.0, 4)


def fronteira_eficiente(series: Dict[str, List[float]],
                        periodos_ano: int = 252,
                        simulacoes: int = 3000, seed: int = 42) -> Dict[str, Any]:
    """Fronteira eficiente (cap. 12) por carteiras aleatorias long-only.

    series: ticker -> precos alinhados. Retorna a carteira de maior
    Sharpe e a de menor volatilidade entre as simuladas.
    """
    tickers = [t for t, p in series.items() if len(p) > 30]
    if len(tickers) < 2:
        return {"erro": "historico insuficiente"}
    rets = {t: retornos(series[t]) for t in tickers}
    n = min(len(r) for r in rets.values())
    rets = {t: r[-n:] for t, r in rets.items()}
    from barsi.domain.native_core import fronteira_eficiente_native
    nativo = fronteira_eficiente_native(tickers, rets, periodos_ano, simulacoes, seed)
    if nativo is not None:
        return nativo
    import random
    rng = random.Random(seed)
    melhor_sharpe = None
    menor_vol = None
    for _ in range(simulacoes):
        pesos_brutos = [rng.random() for _ in tickers]
        soma = sum(pesos_brutos)
        pesos = [p / soma for p in pesos_brutos]
        serie_carteira = [
            sum(pesos[i] * rets[t][j] for i, t in enumerate(tickers))
            for j in range(n)]
        vol = _desvio(serie_carteira) * math.sqrt(periodos_ano)
        retorno = (1.0 + _media(serie_carteira)) ** periodos_ano - 1.0
        sharpe = (retorno - 0.1075) / vol if vol > 0 else 0.0
        registro = {"pesos": {t: round(p, 3) for t, p in zip(tickers, pesos) if p >= 0.01},
                    "retorno_anualizado": round(retorno, 4),
                    "volatilidade_anualizada": round(vol, 4),
                    "sharpe": round(sharpe, 3)}
        if melhor_sharpe is None or sharpe > melhor_sharpe["sharpe"]:
            melhor_sharpe = registro
        if menor_vol is None or vol < menor_vol["volatilidade_anualizada"]:
            menor_vol = registro
    return {"maior_sharpe": melhor_sharpe, "menor_volatilidade": menor_vol,
            "ativos": tickers, "amostras": n}


def clusterizar_ativos(series: Dict[str, List[float]], k: int = 3,
                       max_iter: int = 25, seed: int = 42) -> Dict[str, Any]:
    """Clusterizacao K-Means por correlacao de retornos (zero sklearn na TV Box).

    Agrupa ativos que se movem juntos (ex: bancos entre si) para sugerir
    diversificacao entre clusters distintos.
    """
    import random
    tickers = sorted(t for t, p in series.items() if len(p) > 20)
    if len(tickers) < 2:
        return {"clusters": [], "sugestao": "Ativos insuficientes para clusterizar."}

    k = max(1, min(k, len(tickers)))
    rets = {t: retornos(series[t]) for t in tickers}
    n = min(len(r) for r in rets.values())
    if n < 5:
        return {"clusters": [], "sugestao": "Historico curto para clusterizacao."}

    # Nucleo Rust quando a lib nova esta presente (medido na caixa em
    # 2027-01-01: 85 ms em Python para 10 ativos); os centroides
    # iniciais saem do mesmo random.sample, paridade exata.
    rng = random.Random(seed)
    iniciais = rng.sample(tickers, k)
    from barsi.domain.native_core import clusterizar_native
    nativo = clusterizar_native(
        tickers, series, k, max_iter, [tickers.index(t) for t in iniciais])
    if nativo is not None:
        atrib = {t: nativo[i] for i, t in enumerate(tickers)}
        return _clusters_resultado(tickers, atrib, k, n)

    # Normaliza cada serie de retornos em z-score (distancia euclidiana ~ 1 - correlacao)
    vetores: Dict[str, List[float]] = {}
    for t in tickers:
        r = rets[t][-n:]
        m = _media(r)
        sd = _desvio(r) or 1.0
        vetores[t] = [(x - m) / sd for x in r]

    def _dist2(a: Sequence[float], b: Sequence[float]) -> float:
        return sum((x - y) ** 2 for x, y in zip(a, b))

    centroides = [list(vetores[t]) for t in iniciais]
    atrib: Dict[str, int] = {t: 0 for t in tickers}

    for _ in range(max_iter):
        mudou = False
        for t in tickers:
            melhor_c = min(range(k), key=lambda c: _dist2(vetores[t], centroides[c]))
            if atrib[t] != melhor_c:
                atrib[t] = melhor_c
                mudou = True
        if not mudou:
            break
        for c in range(k):
            membros = [vetores[t] for t in tickers if atrib[t] == c]
            if membros:
                centroides[c] = [
                    sum(m[idx] for m in membros) / len(membros)
                    for idx in range(n)
                ]

    return _clusters_resultado(tickers, atrib, k, n)


def _clusters_resultado(tickers, atrib, k, n) -> Dict[str, Any]:
    clusters = []
    for c in range(k):
        ativos_c = [t for t in tickers if atrib[t] == c]
        if ativos_c:
            clusters.append({"cluster_id": c + 1, "ativos": ativos_c, "tamanho": len(ativos_c)})

    sugestao = (
        f"Identificados {len(clusters)} grupos de comportamento. "
        "Para diluir risco, priorize combinar ativos de clusters diferentes."
        if len(clusters) > 1
        else "Ativos fortemente agrupados; avalie incluir setores descorrelacionados."
    )
    return {"clusters": clusters, "total_ativos": len(tickers), "amostras": n, "sugestao": sugestao}
