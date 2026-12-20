from barsi.domain.trade_score import trade_score


def test_trade_score_alta():
    precos = [100.0 * (1.002 ** i) for i in range(60)]
    r = trade_score(precos, dy=0.09, perenidade=0.9, margem=10.0)
    assert r["score"] > 55 and r["grau"] in ("A+", "A", "B")


def test_trade_score_sem_historico():
    assert "erro" in trade_score([10.0, 11.0])
