from barsi.domain.quant_risco import beta, metricas, pares_correlacao


def test_metricas_serie_crescente():
    precos = [100.0 * (1.01 ** i) for i in range(253)]
    m = metricas(precos)
    assert m["volatilidade_anualizada"] < 0.01
    assert m["drawdown_maximo"] == 0.0
    assert m["retorno_anualizado"] > 0.10


def test_beta_identico_e_um():
    precos = [100, 102, 101, 105, 103, 108]
    assert beta(precos, precos) == 1.0


def test_pares_correlacao_alinha_por_data():
    datas = [f"2026-01-{d:02d}" for d in range(1, 16)]
    sobe = {d: 100.0 + i for i, d in enumerate(datas)}
    # Mesmo movimento, mas com buracos: alinhar por posicao enganaria.
    sobe_com_buraco = {d: v for i, (d, v) in enumerate(sobe.items()) if i % 3}
    desce = {d: 200.0 - i for i, d in enumerate(datas)}
    pares = pares_correlacao({"AAA3": sobe, "BBB3": sobe_com_buraco,
                              "CCC3": desce})
    assert pares[0]["correlacao"] == 1.0
    assert {pares[0]["a"], pares[0]["b"]} == {"AAA3", "BBB3"}
    # Retornos de precos lineares opostos: correlacao perto de -1.
    assert pares[-1]["correlacao"] < -0.98


def test_pares_correlacao_exige_amostra_minima():
    curta = {f"2026-01-{d:02d}": 10.0 + d for d in range(1, 6)}
    assert pares_correlacao({"AAA3": curta, "BBB3": curta}) == []
