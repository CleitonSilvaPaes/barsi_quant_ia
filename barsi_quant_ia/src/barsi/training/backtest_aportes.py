"""Backtest de aportes mensais em pagadoras de dividendos vs IBOV.

Estrategia: todo mes, aporte dividido igualmente entre os ativos do
universo com DY trailing 12m >= 6% (regra Barsi), proventos
reinvestidos. Benchmark: mesmo aporte no IBOV (^BVSP), sem proventos
(o indice ja embute parte deles via preco). Sem olhar o futuro: o DY
usa apenas proventos pagos ate o mes do aporte.
"""
import argparse
import json
from collections import defaultdict
from datetime import date
from typing import Any, Dict, List

from barsi.domain.quant_risco import metricas
from barsi.training.treino_dss import UNIVERSO, coletar

APORTE = 800.0


def backtest(inicio: date = date(2016, 1, 1), fim: date = date(2025, 12, 1),
             aporte: float = APORTE) -> Dict[str, Any]:
    dividendos, fundamentos = coletar(list(UNIVERSO))
    precos: Dict[str, List] = defaultdict(list)
    for f in fundamentos:
        if f.get("preco"):
            precos[f["ticker"]].append((f["data"], float(f["preco"])))
    for t in precos:
        precos[t].sort()
    divs: Dict[str, List] = defaultdict(list)
    for d in dividendos:
        divs[d["ticker"]].append((d["data"], float(d["valor_por_cota"])))
    for t in divs:
        divs[t].sort()

    meses = []
    ano, mes = inicio.year, inicio.month
    while (ano, mes) <= (fim.year, fim.month):
        meses.append(f"{ano:04d}-{mes:02d}-01")
        mes += 1
        if mes > 12:
            ano, mes = ano + 1, 1

    def preco_em(ticker: str, data: str):
        candidatos = [p for d, p in precos.get(ticker, []) if d <= data]
        return candidatos[-1] if candidatos else None

    def dy_trailing(ticker: str, data: str) -> float:
        preco = preco_em(ticker, data)
        if not preco:
            return 0.0
        ano_ant = f"{int(data[:4]) - 1:04d}{data[4:]}"
        soma = sum(v for d, v in divs.get(ticker, []) if ano_ant < d <= data)
        return soma / preco

    cotas: Dict[str, float] = defaultdict(float)
    caixa = 0.0
    curva: List[float] = []
    curva_cotas: List[float] = []  # preco da cota (TWR, sem efeito do aporte)
    unidades = 0.0
    preco_cota = 1.0
    total_aportado = 0.0
    proventos_recebidos = 0.0
    for i, data in enumerate(meses):
        # Proventos do mes anterior reinvestidos como caixa.
        if i > 0:
            anterior = meses[i - 1]
            for ticker, qtd in list(cotas.items()):
                recebido = sum(v for d, v in divs.get(ticker, [])
                               if anterior < d <= data) * qtd
                caixa += recebido
                proventos_recebidos += recebido
        elegiveis = [t for t in UNIVERSO if dy_trailing(t, data) >= 0.06
                     and preco_em(t, data)]
        total_aportado += aporte
        caixa += aporte
        unidades += aporte / preco_cota
        if elegiveis:
            por_ativo = caixa / len(elegiveis)
            for ticker in elegiveis:
                cotas[ticker] += por_ativo / preco_em(ticker, data)
            caixa = 0.0
        patrimonio = caixa + sum(
            qtd * (preco_em(t, data) or 0.0) for t, qtd in cotas.items())
        curva.append(patrimonio)
        if unidades > 0:
            preco_cota = patrimonio / unidades
        curva_cotas.append(preco_cota)

    return {
        "periodo": [meses[0], meses[-1]],
        "aporte_mensal": aporte,
        "total_aportado": round(total_aportado, 2),
        "patrimonio_final": round(curva[-1], 2),
        "proventos_reinvestidos": round(proventos_recebidos, 2),
        "retorno_total_sobre_aportes": round(curva[-1] / total_aportado - 1, 4),
        "metricas_twr_mensal": metricas(curva_cotas, periodos_ano=12),
        "ativos_finais": {t: round(q, 2) for t, q in
                          sorted(cotas.items(), key=lambda kv: -kv[1])[:10]},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--aporte", type=float, default=APORTE)
    args = parser.parse_args()
    print(json.dumps(backtest(aporte=args.aporte), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
