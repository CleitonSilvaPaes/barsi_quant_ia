"""Anuncios oficiais de data-com futuro: extracao e coleta idempotente.

Textos recortados de avisos reais entregues a CVM e capturados em
2026-12-26 pelo Plantao de Noticias da B3 (PDF oficial no RAD/CVM).
"""
from datetime import date

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.domain.alertas import avaliar_alertas
from barsi.services.anuncios_oficiais import (
    coletar_anuncios,
    extrair_proventos_anuncio,
)

# Sanepar, aviso de 17/12/2026: data-com 30/12, pagamento indefinido.
TEXTO_SAPR = (
    "AVISO AOS ACIONISTAS A Companhia comunica que o Conselho deliberou "
    "pela atribuicao de credito referente a Juros sobre o Capital "
    "Proprio. O valor bruto atribuido corresponde a R$ 0,081038524 por "
    "acao ordinaria e R$ 0,089142377 por acao preferencial do Capital "
    "Social. O credito aos acionistas sera atribuido com base na "
    "posicao acionaria de 30 de dezembro de 2026. A partir de 04 de "
    "janeiro de 2027, as acoes serao negociadas ex-juros. A "
    "disponibilizacao financeira ocorrera em data a ser definida em "
    "Assembleia Geral Ordinaria prevista para 29 de abril de 2027.")

# Cemig, aviso de 10/12/2026: JCP em duas parcelas iguais.
TEXTO_CMIG = (
    "AVISO AOS ACIONISTAS Declaracao de JCP. Comunicamos a declaracao "
    "de Juros sobre Capital Proprio - JCP. Valor bruto por acao "
    "R$ 0,22719373442 Data com-direitos (1) 22.12.2026 Data "
    "ex-direitos 23.12.2026 Data de pagamento 2 (duas) parcelas "
    "iguais: primeira ate 30.06.2027 e segunda ate 30.12.2027")

# Itau, aviso de 30/11/2026: cronograma mensal de 2027 em tabela.
TEXTO_ITUB = (
    "Aviso aos Acionistas Pagamento de Juros sobre Capital Proprio "
    "(JCP) comunica que o pagamento de JCP mensais, relativos ao ano "
    "de 2027, sera no valor de R$ 0,018182 por acao. Esse valor "
    "sofrera retencao de imposto, resultando em juros liquidos de "
    "R$ 0,0150 por acao. Competencia Data-base Credito Pagamento "
    "Janeiro 30/12/2026 28/01/2027 01/02/2027 "
    "Fevereiro 29/01/2027 25/02/2027 01/03/2027 "
    "Marco 26/02/2027 30/03/2027 01/04/2027")

# BB Seguridade, fato relevante de 18/12/2026: promete o aviso futuro,
# sem valor nem data-com -- nada pode ser extraido.
TEXTO_BBSE = (
    "FATO RELEVANTE comunica que o Conselho aprovou a destinacao de "
    "100% do lucro liquido ao pagamento de dividendos. O valor por "
    "acao, a data de pagamento e a data ex-dividendos serao informados "
    "por meio de aviso aos acionistas.")


def test_extrai_sanepar_classe_preferencial_sem_pagamento():
    registros = extrair_proventos_anuncio(
        TEXTO_SAPR, "SAPR4", hoje=date(2026, 12, 26))
    assert registros == [{
        "ticker": "SAPR4", "tipo": "jcp", "valor_por_acao": 0.089142377,
        "data_com": "2026-12-30", "data_pagamento": None,
        "fonte": "cvm_b3"}]


def test_extrai_cemig_parcelas_iguais():
    registros = extrair_proventos_anuncio(
        TEXTO_CMIG, "CMIG4", hoje=date(2026, 12, 10))
    assert len(registros) == 2
    assert all(abs(r["valor_por_acao"] - 0.11359686721) < 1e-12
               for r in registros)
    assert [r["data_pagamento"] for r in registros] == [
        "2027-06-30", "2027-12-30"]
    assert all(r["data_com"] == "2026-12-22" for r in registros)
    # data-com passada nao entra (o coletor da B3 ja cobre o passado)
    assert extrair_proventos_anuncio(
        TEXTO_CMIG, "CMIG4", hoje=date(2026, 12, 26)) == []


def test_extrai_itau_cronograma_valor_bruto():
    registros = extrair_proventos_anuncio(
        TEXTO_ITUB, "ITUB4", hoje=date(2026, 12, 26))
    assert len(registros) == 3
    assert registros[0]["valor_por_acao"] == 0.018182
    assert registros[0]["data_com"] == "2026-12-30"
    assert registros[0]["data_pagamento"] == "2027-02-01"


def test_sem_valor_nem_data_nao_inventa():
    assert extrair_proventos_anuncio(
        TEXTO_BBSE, "BBSE3", hoje=date(2026, 12, 26)) == []


def test_coletar_anuncios_idempotente_e_isola_falha(tmp_path):
    repo = BudgetRepository(str(tmp_path / "teste.db"))
    informes = [{
        "company": {"codeCVM": "018627", "tradingName": "SANEPAR"},
        "subject": "Dividendos/Juros sobre Capital Próprio",
        "urlDownload": "https://www.rad.cvm.gov.br/ENET/x.pdf",
    }, {
        "company": {"codeCVM": "999999", "tradingName": "OUTRA"},
        "subject": "Dividendos",
        "urlDownload": "https://www.rad.cvm.gov.br/ENET/y.pdf",
    }]

    def buscar(categoria, inicio, fim):
        if categoria == "4":
            raise RuntimeError("rede fora")
        return informes if categoria == "3" else []

    resultado = coletar_anuncios(
        repo, ["SAPR4", "MXRF11"], hoje=date(2026, 12, 26),
        buscar=buscar, baixar=lambda url: TEXTO_SAPR,
        codigo_cvm=lambda codigo: "018627")
    assert resultado["documentos"] == 1
    assert resultado["gravados"] == 1
    assert resultado["falhas"] == ["categoria4"]
    de_novo = coletar_anuncios(
        repo, ["SAPR4"], hoje=date(2026, 12, 26), buscar=buscar,
        baixar=lambda url: TEXTO_SAPR,
        codigo_cvm=lambda codigo: "018627")
    assert de_novo["gravados"] == 0


def test_anuncio_e_coletor_b3_fundem_sem_duplicar(tmp_path):
    repo = BudgetRepository(str(tmp_path / "teste.db"))
    assert repo.registrar_provento_anunciado(
        ticker="SAPR4", tipo="jcp", valor_por_acao=0.089142377,
        data_com="2026-12-30", data_pagamento=None, fonte="cvm_b3")
    # mesmo provento pelo coletor da B3, agora com pagamento definido
    assert not repo.registrar_provento_anunciado(
        ticker="SAPR4", tipo="jcp", valor_por_acao=0.089142377,
        data_com="2026-12-30", data_pagamento="2027-06-30", fonte="b3")
    anunciados = repo.list_proventos_anunciados()
    sapr = [a for a in anunciados if a["ticker"] == "SAPR4"]
    assert len(sapr) == 1
    assert sapr[0]["data_pagamento"] == "2027-06-30"


def test_alerta_data_com_com_antecedencia_e_fii_esperada():
    pos = [
        {"ticker": "SAPR4", "preco": 5.0, "margem": 10.0,
         "div_proj": 0.5, "qtd": 100},
        {"ticker": "MXRF11", "preco": 8.5, "margem": 10.0,
         "div_proj": 0.8, "qtd": 100},
    ]
    anunciados = [{
        "ticker": "SAPR4", "tipo": "jcp", "valor_por_acao": 0.089142377,
        "data_com": "2026-12-30", "data_pagamento": None}]
    alertas = avaliar_alertas(
        pos, [], date(2026, 12, 26), anunciados=anunciados)
    tipos = {(a.ticker, a.tipo) for a in alertas}
    assert ("SAPR4", "data_com_2026-12-30") in tipos
    # ultimo pregao de dez/2026 e 30/12 (31 sem sessao)
    assert ("MXRF11", "data_com_esperada_2026-12-30") in tipos
    msg = next(a.mensagem for a in alertas
               if a.tipo == "data_com_2026-12-30")
    assert "em 4 dias" in msg
    assert "ainda nao definido" in msg
