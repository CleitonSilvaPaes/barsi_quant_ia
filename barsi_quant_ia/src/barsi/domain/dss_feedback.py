"""Feedback do DSS: previsao registrada x desfecho real dos proventos.

Mesmo rotulo do treino walk-forward: o dividendo se sustentou se a soma
dos proventos por cota nos 12 meses seguintes for >= 80% da soma dos
12 meses anteriores a previsao. Antes do fim da janela, so "sustentou"
pode ser marcado (quando o acumulado ja alcancou 80% da base, o
desfecho esta matematicamente decidido); "cortou" so no fim da janela.
Sem desfecho decidivel, a previsao fica "aguardando janela" -- nenhum
resultado e inventado.

Acerto fora da amostra e sempre mostrado ao lado do baseline trivial
(prever sempre "sustentou") sobre as MESMAS previsoes conferidas.
"""
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from barsi.domain.dss_veto import ALERT_THRESHOLD, VETO_THRESHOLD

JANELA_DIAS = 365
LIMIAR_SUSTENTACAO = 0.80


def decisao_do_score(score: float) -> str:
    """veto abaixo do limiar do veto, alerta na faixa intermediaria."""
    if score < VETO_THRESHOLD:
        return "veto"
    if score < ALERT_THRESHOLD:
        return "alerta"
    return "livre"


def conferir_desfecho(data_previsao: date, base_12m_por_cota: float,
                      proventos: List[Tuple[date, float]],
                      hoje: date) -> Optional[str]:
    """Desfecho decidivel hoje, ou None (aguardando janela).

    proventos: (data_pagamento, valor_por_cota) do ticker, qualquer ordem.
    Sem base positiva nao ha rotulo comparavel: fica aguardando.
    """
    if base_12m_por_cota <= 0:
        return None
    fim = data_previsao + timedelta(days=JANELA_DIAS)
    acumulado = sum(v for d, v in proventos
                    if data_previsao < d <= min(hoje, fim))
    if acumulado >= LIMIAR_SUSTENTACAO * base_12m_por_cota:
        return "sustentou"
    if hoje >= fim:
        return "cortou"
    return None


def metricas_feedback(previsoes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Acerto do DSS vs baseline trivial nas previsoes ja conferidas.

    Previsao binaria do modelo: score >= limiar de veto preve
    "sustentou"; abaixo, preve "cortou" (e a decisao de veto).
    Baseline trivial: prever sempre "sustentou".
    """
    conferidas = [p for p in previsoes if p.get("desfecho")]
    aguardando = len(previsoes) - len(conferidas)
    resultado: Dict[str, Any] = {
        "total": len(previsoes),
        "conferidas": len(conferidas),
        "aguardando": aguardando,
        "acerto_dss": None,
        "acerto_baseline": None,
        "sustentou": sum(1 for p in conferidas
                         if p["desfecho"] == "sustentou"),
        "cortou": sum(1 for p in conferidas if p["desfecho"] == "cortou"),
        "janela_dias": JANELA_DIAS,
        "limiar_sustentacao": LIMIAR_SUSTENTACAO,
    }
    if conferidas:
        acertos = sum(
            1 for p in conferidas
            if (float(p["score"]) >= VETO_THRESHOLD)
            == (p["desfecho"] == "sustentou"))
        resultado["acerto_dss"] = round(acertos / len(conferidas), 4)
        resultado["acerto_baseline"] = round(
            resultado["sustentou"] / len(conferidas), 4)
    return resultado
