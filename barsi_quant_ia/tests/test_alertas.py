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


def test_alerta_data_com_e_pagamento_anunciado():
    pos = [{"ticker": "PETR4", "preco": 39.79, "margem": 10.0,
            "div_proj": 2.68, "qtd": 32}]
    anunciados = [
        {"ticker": "PETR4", "tipo": "jcp", "valor_por_acao": 0.5937,
         "data_com": "2026-12-19", "data_pagamento": "2027-02-22"},
        {"ticker": "PETR4", "tipo": "dividendo", "valor_por_acao": 1.2104,
         "data_com": "2026-12-07", "data_pagamento": "2026-12-21"},
        {"ticker": "VALE3", "tipo": "jcp", "valor_por_acao": 1.0,
         "data_com": "2026-12-19", "data_pagamento": "2027-01-15"},
        {"ticker": "PETR4", "tipo": "jcp", "valor_por_acao": 0.10,
         "data_com": "2026-12-30", "data_pagamento": "2027-03-22"},
    ]
    alertas = avaliar_alertas(pos, [], HOJE, anunciados=anunciados)
    tipos = {(a.ticker, a.tipo) for a in alertas}
    assert ("PETR4", "data_com_2026-12-19") in tipos
    assert ("PETR4", "pagamento_provento_2026-12-21") in tipos
    # fora da carteira e fora da janela nao alertam
    assert not any(t == "VALE3" for t, _ in tipos)
    assert ("PETR4", "data_com_2026-12-30") not in tipos
    msg = next(a.mensagem for a in alertas
               if a.tipo == "pagamento_provento_2026-12-21")
    assert "38.73" in msg  # 32 x 1.2104 estimado na posicao
