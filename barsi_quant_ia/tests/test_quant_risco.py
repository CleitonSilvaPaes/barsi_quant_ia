from barsi.domain.quant_risco import beta, metricas


def test_metricas_serie_crescente():
    precos = [100.0 * (1.01 ** i) for i in range(253)]
    m = metricas(precos)
    assert m["volatilidade_anualizada"] < 0.01
    assert m["drawdown_maximo"] == 0.0
    assert m["retorno_anualizado"] > 0.10


def test_beta_identico_e_um():
    precos = [100, 102, 101, 105, 103, 108]
    assert beta(precos, precos) == 1.0
