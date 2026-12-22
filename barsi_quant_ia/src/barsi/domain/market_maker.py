"""Simulacao theta x gamma do formador de mercado (market maker).

Replica o experimento classico: o MM vende uma call pelo preco de
Black-Scholes (vol implicita) + meio spread, faz delta-hedge diario
comprando/vendendo a acao, e o resultado depende da volatilidade
realizada vs implicita. Theta e a receita; gamma, o custo do hedge.

A versao realista adiciona dois atritos que o modelo idealizado ignora:
custo proporcional em cada ajuste do hedge (spread/taxas da acao) e
gaps de abertura (saltos que o hedge diario nao acompanha). Os gaps
substituem parte da variancia da difusao, de modo que a volatilidade
realizada total continua a mesma: o que muda e a forma da distribuicao
(cauda mais pesada), nao o nivel de volatilidade.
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
            seed: int = 42, custo_hedge_bps: float = 0.0,
            prob_gap_diaria: float = 0.0,
            gap_vol: float = 0.0) -> Dict[str, float]:
    """Lucro medio por call vendida com delta-hedge diario.

    custo_hedge_bps: custo proporcional (em pontos-base do valor
    negociado) cobrado em cada compra/venda do hedge, incluindo o
    hedge inicial e a liquidacao final.
    prob_gap_diaria/gap_vol: a cada dia, com essa probabilidade, o
    preco salta um log-retorno ~ N(0, gap_vol) antes do reajuste do
    hedge. A variancia dos saltos e descontada da difusao para manter
    a volatilidade realizada total em vol_realizada.
    """
    from barsi.domain.native_core import market_maker_sim_native
    nativo = market_maker_sim_native(
        vol_implicita, vol_realizada, spot, strike, dias, spread,
        simulacoes, seed, custo_hedge_bps, prob_gap_diaria, gap_vol,
    )
    if nativo is not None:
        return nativo
    rng = random.Random(seed)
    rng_gap = random.Random(seed + 1)  # fluxo separado: mesma difusao
    tempo_total = dias / 252.0
    dt = tempo_total / dias
    preco_justo = bs_call(spot, strike, tempo_total, vol_implicita)
    premio = preco_justo + spread / 2.0  # vende no ask
    taxa_custo = custo_hedge_bps / 10000.0
    # Variancia diaria total repartida entre difusao e saltos.
    var_diaria = vol_realizada ** 2 * dt
    var_gap_diaria = prob_gap_diaria * gap_vol ** 2
    var_difusao = max(var_diaria - var_gap_diaria, var_diaria * 0.05)
    desvio_difusao = math.sqrt(var_difusao)
    lucros: List[float] = []
    custos: List[float] = []
    for _ in range(simulacoes):
        s = spot
        caixa = premio
        acoes = bs_delta(s, strike, tempo_total, vol_implicita)
        custo = taxa_custo * acoes * s
        caixa -= acoes * s + custo
        for dia in range(1, dias + 1):
            salto = 0.0
            if prob_gap_diaria > 0.0 and rng_gap.random() < prob_gap_diaria:
                # Media compensada para o salto nao criar drift.
                salto = rng_gap.gauss(-gap_vol ** 2 / 2.0, gap_vol)
            s *= math.exp(rng.gauss(-var_difusao / 2.0, desvio_difusao)
                          + salto)
            tempo_restante = tempo_total - dia * dt
            novo_delta = bs_delta(s, strike, max(tempo_restante, 0.0),
                                  vol_implicita)
            negociado = abs(novo_delta - acoes) * s
            custo += taxa_custo * negociado
            caixa -= (novo_delta - acoes) * s + taxa_custo * negociado
            acoes = novo_delta
        custo += taxa_custo * acoes * s  # liquidacao do hedge
        caixa += acoes * s - max(s - strike, 0.0) - taxa_custo * acoes * s
        lucros.append(caixa)
        custos.append(custo)
    media = sum(lucros) / len(lucros)
    desvio = math.sqrt(sum((x - media) ** 2 for x in lucros) / len(lucros))
    ordenados = sorted(lucros)
    p10 = ordenados[int(0.10 * (len(ordenados) - 1))]
    return {
        "vol_implicita": vol_implicita, "vol_realizada": vol_realizada,
        "preco_justo": round(preco_justo, 2), "premio_vendido": round(premio, 2),
        "lucro_medio": round(media, 2), "desvio": round(desvio, 2),
        "pct_lucrativas": round(sum(1 for x in lucros if x > 0) / len(lucros), 3),
        "custo_hedge_medio": round(sum(custos) / len(custos), 2),
        "lucro_p10": round(p10, 2),
        "custo_hedge_bps": custo_hedge_bps,
        "prob_gap_diaria": prob_gap_diaria, "gap_vol": gap_vol,
    }
