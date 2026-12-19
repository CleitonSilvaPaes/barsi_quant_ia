from barsi.domain.notificacoes import parse_notificacao


def test_provento_com_ticker_e_valor():
    e = parse_notificacao("NuInvest", "Dividendo recebido",
                          "Você recebeu R$ 42,50 de dividendos de PETR4")
    assert e["tipo"] == "provento" and e["valor"] == 42.50 and e["ticker"] == "PETR4"


def test_debito_e_compra():
    assert parse_notificacao("Nubank", "Compra aprovada",
                             "Compra de R$ 1.234,56 no cartão")["tipo"] == "debito"
    e = parse_notificacao("NuInvest", "Ordem executada",
                          "Compra executada: 10 MXRF11 por R$ 85,20")
    assert e["tipo"] == "compra" and e["ticker"] == "MXRF11"
