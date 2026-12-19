from datetime import date

from barsi.domain.alertas import avaliar_alertas

HOJE = date(2026, 12, 19)


def test_alertas_teto_dy_concentracao():
    pos = [
        {"ticker": "MXRF11", "preco": 8.52, "margem": -25.0, "div_proj": 0.78, "qtd": 367},
        {"ticker": "BBAS3", "preco": 14.90, "margem": 13.3, "div_proj": 0.44, "qtd": 70},
        {"ticker": "PETR4", "preco": 39.26, "margem": 18.0, "div_proj": 2.68, "qtd": 32},
    ]
    tipos = {(a.ticker, a.tipo) for a in avaliar_alertas(pos, [], HOJE)}
    assert ("MXRF11", "acima_do_teto") in tipos
    assert ("MXRF11", "concentracao") in tipos
    assert ("BBAS3", "dy_abaixo_minimo") in tipos
    assert ("PETR4", "margem_atrativa") in tipos


def test_alerta_provento_atrasado_e_queda():
    pos = [{"ticker": "KNCR11", "preco": 101.0, "margem": 5.0, "div_proj": 9.3, "qtd": 17}]
    prov = [
        {"ticker": "KNCR11", "data": "2026-10-01", "valor": 15.0},
        {"ticker": "KNCR11", "data": "2025-06-01", "valor": 100.0},
    ]
    tipos = {a.tipo for a in avaliar_alertas(pos, prov, HOJE)}
    assert "provento_atrasado" in tipos
    assert "queda_proventos" in tipos
