"""Medicao dos nucleos quant no uso real da tela /quant (item 6.3).

Carga representativa: carteira de 10 ativos com 498 pregoes (2 anos de
price_history), Monte Carlo padrao da tela (2.000 simulacoes, 10 anos)
e fronteira padrao (3.000 carteiras). O cenario de 60 ativos e estresse
declarado, nao o uso atual. Roda fora da caixa: numero de caixa so a
caixa prova.

Uso: python tools/bench_quant.py [--nativo]
Sem --nativo forca BARSI_NATIVE=0 (Python puro); com --nativo usa a lib
compilada que o loader encontrar (BARSI_NATIVE_LIB para apontar uma).
"""
import os
import random
import statistics
import sys
import time

if "--nativo" not in sys.argv:
    os.environ["BARSI_NATIVE"] = "0"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                "barsi_quant_ia", "src"))

from barsi.domain import market_maker, native_core, quant_risco as q  # noqa: E402
from barsi.domain import trade_score as ts  # noqa: E402


def serie(seed, n=498, p0=30.0):
    rng = random.Random(seed)
    preco, saida = p0, []
    for _ in range(n):
        preco *= 1 + rng.gauss(0.0004, 0.015)
        saida.append(round(preco, 2))
    return saida


def medir(nome, fn, reps=5):
    tempos = []
    for _ in range(reps):
        inicio = time.perf_counter()
        fn()
        tempos.append((time.perf_counter() - inicio) * 1000)
    print(f"{nome}: mediana {statistics.median(tempos):.2f} ms "
          f"(min {min(tempos):.2f}, {reps} reps)")


def main():
    print("motor:", native_core.motor_ativo())
    for n_ativos in (10, 60):
        series = {f"AT{i:02d}": serie(100 + i) for i in range(n_ativos)}
        datas = [f"d{i}" for i in range(498)]
        series_d = {t: dict(zip(datas, p)) for t, p in series.items()}
        rotulo = f"{n_ativos} ativos"
        medir(f"{rotulo} | metricas (todos)",
              lambda: [q.metricas(p) for p in series.values()])
        medir(f"{rotulo} | pares_correlacao",
              lambda: q.pares_correlacao(series_d))
        medir(f"{rotulo} | clusterizar k=3",
              lambda: q.clusterizar_ativos(series, k=3))
        medir(f"{rotulo} | fronteira 3000",
              lambda: q.fronteira_eficiente(series), reps=3)
        medir(f"{rotulo} | kelly+capm+arrasto",
              lambda: [(q.kelly(0.15, 0.2), q.capm(1.1),
                        q.arrasto_volatilidade(0.2)) for _ in series],
              reps=20)
    for meses in (120, 600):
        medir(f"monte_carlo 2000 x {meses} meses",
              lambda: q.monte_carlo(18000.0, 800.0, meses, 0.12, 0.18))
    precos_um = serie(1)
    medir("trade_score 1 ativo",
          lambda: ts.trade_score(precos_um, dy=0.09), reps=7)
    medir("market_maker padrao",
          lambda: market_maker.simular(vol_implicita=0.20,
                                       vol_realizada=0.16), reps=3)


if __name__ == "__main__":
    main()
