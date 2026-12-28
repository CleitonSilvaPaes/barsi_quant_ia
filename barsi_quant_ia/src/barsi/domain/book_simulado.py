"""Book de ofertas SIMULADO e estudo de ML sobre ele (treino, sem dado real).

O gerador calibra volatilidade e volume a partir de candles diarios
oficiais ja guardados no banco do investidor e sintetiza, passo a passo,
um book com ordens entrando, executando e cancelando, spread e
profundidade variando com a volatilidade. Noticia impactante entra como
choque DECLARADO no modelo: desloca o preco, alarga o spread e dispara
cancelamentos. Nada aqui e dado real de mercado, nem sinal de operacao:
o objetivo do estudo e mostrar onde a estrategia quebra com custo.
"""

from __future__ import annotations

import math
import random
from typing import Any, Dict, List, Sequence

ROTULO_SIMULACAO = "SIMULACAO: book sintetico calibrado por candles diarios, nao e mercado real"


def calibrar(candles: Sequence[Dict[str, Any]]) -> Dict[str, float]:
    """Volatilidade diaria e volume mediano a partir dos candles dados."""
    retornos = []
    volumes = []
    anterior = None
    for c in candles:
        fech = float(c.get("close") or 0.0)
        if fech > 0 and anterior:
            retornos.append(math.log(fech / anterior))
        if fech > 0:
            anterior = fech
        vol = float(c.get("volume") or 0.0)
        if vol > 0:
            volumes.append(vol)
    if len(retornos) >= 2:
        media = sum(retornos) / len(retornos)
        var = sum((r - media) ** 2 for r in retornos) / (len(retornos) - 1)
        vol_diaria = math.sqrt(max(var, 1e-8))
    else:
        vol_diaria = 0.015
    volumes.sort()
    volume_mediano = volumes[len(volumes) // 2] if volumes else 100_000.0
    return {"vol_diaria": round(min(max(vol_diaria, 0.002), 0.08), 6),
            "volume_mediano": float(volume_mediano)}


def gerar_passos_book(
    candles: Sequence[Dict[str, Any]],
    seed: int = 42,
    passos_por_candle: int = 10,
    prob_noticia: float = 0.01,
) -> List[Dict[str, Any]]:
    """Serie de snapshots do book simulado, um por passo dentro do candle.

    Cada passo: preco medio andando da abertura ao fechamento do candle
    diario com ruido proporcional a volatilidade calibrada, imbalance com
    persistencia, spread em ticks crescendo com a volatilidade, ordens
    entrando/executando/cancelando e, raramente, choque de noticia
    declarado (salto de preco + spread largo + cancelamento em massa).
    """
    if not candles:
        return []
    cal = calibrar(candles)
    vol_passo = cal["vol_diaria"] / math.sqrt(max(passos_por_candle, 1))
    rng = random.Random(int(seed))
    passos: List[Dict[str, Any]] = []
    imbalance = 0.0
    preco = float(candles[0].get("open") or candles[0]["close"])
    for candle in candles:
        abertura = float(candle.get("open") or candle["close"])
        fechamento = float(candle["close"])
        if abertura <= 0 or fechamento <= 0:
            continue
        preco = abertura
        for k in range(passos_por_candle):
            fracao = (k + 1) / passos_por_candle
            alvo = abertura + (fechamento - abertura) * fracao
            noticia = rng.random() < prob_noticia
            choque = rng.choice([-1.0, 1.0]) * rng.uniform(2.0, 4.0) * vol_passo if noticia else 0.0
            preco = max(0.01, preco + (alvo - preco) * 0.35
                        + preco * rng.gauss(0.0, vol_passo) + preco * choque)
            # Imbalance persistente: pressao de hoje vaza um pouco para o passo seguinte.
            imbalance = max(-0.95, min(0.95, 0.72 * imbalance + rng.gauss(0.0, 0.34)
                                       + (0.45 if choque > 0 else -0.45 if choque < 0 else 0.0)))
            vol_local = vol_passo * (3.0 if noticia else 1.0)
            spread_ticks = max(1, int(round(1 + vol_local * 900 + (4 if noticia else 0)
                                            + rng.random() * 1.5)))
            profundidade = max(200.0, cal["volume_mediano"] / 400.0
                               * (0.35 if noticia else 1.0) * rng.uniform(0.6, 1.5))
            qtd_bid = profundidade * (1.0 + imbalance) / 2.0
            qtd_ask = profundidade * (1.0 - imbalance) / 2.0
            base_eventos = 60.0 * (2.5 if noticia else 1.0)
            entradas = int(base_eventos * rng.uniform(0.6, 1.4))
            cancelamentos = int(entradas * (rng.uniform(0.75, 0.95) if noticia
                                            else rng.uniform(0.35, 0.7)))
            execucoes = max(1, int(entradas * rng.uniform(0.08, 0.25)))
            passos.append({
                "preco": round(preco, 4),
                "imbalance": round(imbalance, 4),
                "spread_ticks": spread_ticks,
                "qtd_bid": round(qtd_bid, 1),
                "qtd_ask": round(qtd_ask, 1),
                "entradas": entradas,
                "cancelamentos": cancelamentos,
                "execucoes": execucoes,
                "taxa_cancelamento": round(cancelamentos / max(entradas, 1), 4),
                "noticia": noticia,
                "rotulo": ROTULO_SIMULACAO,
            })
    return passos


def _features(passos: List[Dict[str, Any]], i: int) -> List[float]:
    p = passos[i]
    anterior = passos[i - 1]["preco"] if i > 0 else p["preco"]
    momentum = (p["preco"] / anterior - 1.0) * 100.0 if anterior else 0.0
    return [1.0, p["imbalance"], min(p["spread_ticks"], 12) / 6.0,
            p["taxa_cancelamento"], momentum, 1.0 if p["noticia"] else 0.0]


def _sigmoide(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def estudar_ml_book(
    candles: Sequence[Dict[str, Any]],
    seed: int = 42,
    custo_pct: float = 0.0006,
) -> Dict[str, Any]:
    """Regressao logistica pura sobre features do book simulado.

    Criterio declarado ANTES: a estrategia so seria promissora se, fora da
    amostra, o retorno medio liquido por operacao (descontados spread e
    custo) fosse positivo E maior que o baseline trivial de nunca operar
    (zero). Treino nos primeiros 60% dos passos, teste nos 40% finais,
    sem embaralhar o tempo. Comprar na baixa/vender na alta vira: operar
    na direcao prevista quando a probabilidade passa de 0,55, segurando
    um passo.
    """
    passos = gerar_passos_book(candles, seed=seed)
    if len(passos) < 200:
        return {"rotulo": ROTULO_SIMULACAO, "amostras": len(passos),
                "conclusao": "amostra insuficiente para o estudo"}
    dados = []
    for i in range(len(passos) - 1):
        retorno = passos[i + 1]["preco"] / passos[i]["preco"] - 1.0
        dados.append((_features(passos, i), 1 if retorno > 0 else 0, retorno,
                      passos[i]["spread_ticks"]))
    corte = int(len(dados) * 0.6)
    treino, teste = dados[:corte], dados[corte:]
    pesos = [0.0] * 6
    for _ in range(300):
        grad = [0.0] * 6
        for x, y, _r, _s in treino:
            erro = _sigmoide(sum(w * v for w, v in zip(pesos, x))) - y
            for j in range(6):
                grad[j] += erro * x[j]
        for j in range(6):
            pesos[j] -= 0.08 * grad[j] / len(treino)
    acertos = sum(1 for x, y, _r, _s in teste
                  if (_sigmoide(sum(w * v for w, v in zip(pesos, x))) >= 0.5) == (y == 1))
    base_alta = sum(y for _x, y, _r, _s in teste) / len(teste)
    tick_pct = 0.01 / max(passos[0]["preco"], 0.01)
    retornos_liq: List[float] = []
    for x, _y, retorno, spread_ticks in teste:
        prob = _sigmoide(sum(w * v for w, v in zip(pesos, x)))
        if prob >= 0.55:
            direcao = 1.0
        elif prob <= 0.45:
            direcao = -1.0
        else:
            continue
        custo = spread_ticks * tick_pct + custo_pct  # cruzar o spread + taxas
        retornos_liq.append(direcao * retorno - custo)
    media_liq = sum(retornos_liq) / len(retornos_liq) if retornos_liq else 0.0
    promissora = bool(retornos_liq) and media_liq > 0
    return {
        "rotulo": ROTULO_SIMULACAO,
        "criterio_declarado": "promissora so se retorno medio liquido fora da amostra > 0 "
                              "(baseline trivial: nunca operar = 0), ja descontados spread e custo",
        "amostras": len(dados), "treino": len(treino), "teste": len(teste),
        "acuracia_teste_pct": round(acertos / len(teste) * 100.0, 2),
        "baseline_sempre_alta_pct": round(max(base_alta, 1 - base_alta) * 100.0, 2),
        "operacoes_teste": len(retornos_liq),
        "retorno_medio_liquido_pct": round(media_liq * 100.0, 4),
        "retorno_total_liquido_pct": round(sum(retornos_liq) * 100.0, 2),
        "promissora": promissora,
        "conclusao": ("passou no criterio neste book simulado; nao prova nada no mercado real"
                      if promissora else
                      "nao passou no criterio: com spread e custo, a estrategia perde "
                      "para nao operar, mesmo no book simulado"),
    }
