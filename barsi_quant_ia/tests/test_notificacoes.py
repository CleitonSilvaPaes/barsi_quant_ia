from barsi.domain.notificacoes import extrair_payload, parse_notificacao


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


def test_payload_json_quebrado_por_aspas_no_texto():
    bruto = b'{"app":"NuInvest","titulo":"Dividendo","texto":"Recebeu "R$ 10,00" de MXRF11"}'
    d = extrair_payload(bruto)
    assert d["app"] == "NuInvest" and d["titulo"] == "Dividendo"
    assert "MXRF11" in d["texto"]


def test_payload_vazio_e_texto_puro():
    assert extrair_payload(b"") == {"app": "", "titulo": "", "texto": ""}
    assert extrair_payload("Pix recebido R$ 5,00")["texto"].startswith("Pix")
