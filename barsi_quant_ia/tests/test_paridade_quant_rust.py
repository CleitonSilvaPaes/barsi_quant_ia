"""Paridade exata dos nucleos quant Rust contra o Python (item 6.3).

Medido na TV Box em 2027-01-01: pares_correlacao 239 ms, clusterizar
85 ms e metricas 20 ms (10 ativos) em Python puro, o maior resto em
Python da tela /quant. Os tres nucleos foram para o Rust com a mesma
ordem de soma e o mesmo arredondamento; este teste compara os dois
caminhos caso a caso. Sem a lib compilada (CI Python), pula: a prova
da crate roda no cargo test e no workflow android-rust.
"""
import random

import pytest

from barsi.domain import native_core, quant_risco as q

pytestmark = pytest.mark.skipif(
    not hasattr(native_core._load() or object(), "barsi_pares_correlacao"),
    reason="lib nativa nova nao compilada neste ambiente",
)


def _serie(rng, n, p0=30.0):
    preco, saida = p0, []
    for _ in range(n):
        preco *= 1 + rng.gauss(0.0004, 0.015)
        saida.append(round(preco, 2))
    return saida


def _sem_nativo(fn):
    lib = native_core._lib
    native_core._lib = None
    try:
        return fn()
    finally:
        native_core._lib = lib


@pytest.mark.parametrize("seed", range(20))
def test_paridade_quant(seed):
    rng = random.Random(seed)
    n_ativos = rng.choice([2, 3, 5, 10])
    n = rng.choice([30, 100, 508])
    series = {f"AT{i:02d}": _serie(rng, n, 10 + 10 * i)
              for i in range(n_ativos)}
    for precos in series.values():
        assert q.metricas(precos) == q._metricas_python(precos)
    datas = [f"d{i:04d}" for i in range(n)]
    com_buracos = {
        t: {d: v for d, v in zip(datas, p) if rng.random() > 0.1}
        for t, p in series.items()
    }
    esperado = _sem_nativo(lambda: q.pares_correlacao(com_buracos, top=100))
    assert q.pares_correlacao(com_buracos, top=100) == esperado
    esperado = _sem_nativo(lambda: q.clusterizar_ativos(series, k=3))
    assert q.clusterizar_ativos(series, k=3) == esperado


def test_paridade_metricas_bordas():
    for precos in ([], [100.0], [100.0, 101.0], [100.0] * 50):
        assert q.metricas(precos) == q._metricas_python(precos)
