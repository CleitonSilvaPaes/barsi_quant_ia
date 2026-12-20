from barsi.domain.market_maker import bs_call, simular


def test_bs_call_atm():
    assert 2.0 < bs_call(100, 100, 30 / 252, 0.20) < 3.5


def test_theta_gamma():
    calmo = simular(vol_realizada=0.12, simulacoes=500)
    agitado = simular(vol_realizada=0.28, simulacoes=500)
    assert calmo["lucro_medio"] > 0 > agitado["lucro_medio"]
