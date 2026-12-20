from barsi.domain.market_maker import bs_call, simular


def test_bs_call_atm():
    assert 2.0 < bs_call(100, 100, 30 / 252, 0.20) < 3.5


def test_theta_gamma():
    calmo = simular(vol_realizada=0.12, simulacoes=500)
    agitado = simular(vol_realizada=0.28, simulacoes=500)
    assert calmo["lucro_medio"] > 0 > agitado["lucro_medio"]


def test_custo_hedge_come_o_spread():
    sem = simular(vol_realizada=0.20, simulacoes=1000)
    com = simular(vol_realizada=0.20, simulacoes=1000, custo_hedge_bps=5.0)
    assert com["custo_hedge_medio"] > 0.10  # mais que o meio spread
    assert com["lucro_medio"] < sem["lucro_medio"]


def test_gap_engorda_a_cauda_sem_mudar_a_vol():
    sem = simular(vol_realizada=0.16, simulacoes=2000)
    com = simular(vol_realizada=0.16, simulacoes=2000,
                  prob_gap_diaria=0.01, gap_vol=0.05)
    # Mesma volatilidade total: a media sobrevive, a cauda nao.
    assert abs(com["lucro_medio"] - sem["lucro_medio"]) < 0.15
    assert com["desvio"] > sem["desvio"] * 1.5
    assert com["lucro_p10"] < sem["lucro_p10"]
    assert com["pct_lucrativas"] < sem["pct_lucrativas"]
