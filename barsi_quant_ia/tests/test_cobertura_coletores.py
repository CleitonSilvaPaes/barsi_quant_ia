"""Cobertura dos coletores: visto, extraido e ignorado com motivo.

Regressao do item 2.3 do roadmap: anuncio oficial em formato incomum
falhava em silencio conservador. Agora cada documento/item registra o
desfecho por emissor e o painel da Quant mostra o relatorio.
"""
from datetime import date

from fastapi.testclient import TestClient

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.adapters.history.schema import SCHEMA_VERSION
from barsi.api.http import app
from barsi.config import settings
from barsi.infra.security import create_session_token
from barsi.services.anuncios_oficiais import (
    coletar_anuncios,
    diagnosticar_motivo_sem_extracao,
)
from barsi.services.cobertura_coletores import relatorio
from barsi.services.proventos_b3 import coletar as coletar_b3
from tests.test_anuncios_oficiais import TEXTO_BBSE, TEXTO_SAPR

HOJE = date(2026, 12, 26)


def _informes():
    return [
        # extraido: aviso real com valor e data-com futura
        {"company": {"codeCVM": "018627"},
         "subject": "Dividendos/Juros sobre Capital Proprio",
         "urlDownload": "https://www.rad.cvm.gov.br/ENET/a"
                        "?numProtocolo=111"},
        # ignorado: promete o aviso futuro, sem valor no texto
        {"company": {"codeCVM": "018627"},
         "subject": "Dividendos",
         "urlDownload": "https://www.rad.cvm.gov.br/ENET/b"
                        "?numProtocolo=222"},
        # ignorado: assunto fora do filtro de provento
        {"company": {"codeCVM": "018627"},
         "subject": "Assembleia Geral Extraordinaria",
         "urlDownload": "https://www.rad.cvm.gov.br/ENET/c"
                        "?numProtocolo=333"},
        # ignorado: sem link de download
        {"company": {"codeCVM": "018627"},
         "subject": "Juros sobre Capital Proprio",
         "urlDownload": ""},
        # falha: PDF nao baixa (e nao fica marcado como visto)
        {"company": {"codeCVM": "018627"},
         "subject": "Dividendos",
         "urlDownload": "https://www.rad.cvm.gov.br/ENET/d"
                        "?numProtocolo=444"},
        # fora da carteira: nao entra na cobertura por emissor
        {"company": {"codeCVM": "999999"},
         "subject": "Dividendos",
         "urlDownload": "https://www.rad.cvm.gov.br/ENET/e"
                        "?numProtocolo=555"},
    ]


def _baixar(url):
    if "numProtocolo=111" in url:
        return TEXTO_SAPR
    if "numProtocolo=222" in url:
        return TEXTO_BBSE
    raise RuntimeError("rede fora")


def _coletar_anuncios(repo):
    return coletar_anuncios(
        repo, ["SAPR4"], hoje=HOJE,
        buscar=lambda categoria, inicio, fim:
            _informes() if categoria == "3" else [],
        baixar=_baixar, codigo_cvm=lambda codigo: "018627")


def test_anuncios_registram_visto_extraido_ignorado_com_motivo(tmp_path):
    repo = BudgetRepository(str(tmp_path / "teste.db"))
    resultado = _coletar_anuncios(repo)
    assert resultado["documentos"] == 3
    assert resultado["gravados"] == 1
    assert resultado["ignorados"] == 4

    dados = relatorio(repo)
    totais = dados["totais"]
    assert totais["vistos"] == 5
    assert totais["extraidos"] == 1
    assert totais["ignorados"] == 3
    assert totais["falhas"] == 1
    assert totais["registros_extraidos"] == 1
    assert totais["documentos_antes_do_relatorio"] == 0

    emissor = dados["por_emissor"][0]
    assert emissor["coletor"] == "anuncios_oficiais"
    assert emissor["emissor"] == "SAPR4"
    assert emissor["vistos"] == 5

    motivos = {m["motivo"] for m in dados["motivos"]}
    assert motivos == {"sem_valor_por_acao", "assunto_sem_provento",
                       "sem_url_download", "falha_download_pdf"}
    assert all(m["motivo_rotulo"] for m in dados["motivos"])
    recentes = dados["ignorados_recentes"]
    assert len(recentes) == 4
    assert all(r["emissor"] == "SAPR4" for r in recentes)
    # assunto externo vai como detalhe, sem URL na resposta
    assert "rad.cvm" not in str(dados)


def test_cobertura_idempotente_na_revisita(tmp_path):
    repo = BudgetRepository(str(tmp_path / "teste.db"))
    _coletar_anuncios(repo)
    de_novo = _coletar_anuncios(repo)
    # documento ja visto nao rebaixa; a falha tenta de novo
    assert de_novo["gravados"] == 0
    totais = relatorio(repo)["totais"]
    assert totais["vistos"] == 5
    assert totais["extraidos"] == 1
    assert totais["ignorados"] == 3
    assert totais["falhas"] == 1


def test_diagnostico_de_motivos():
    assert diagnosticar_motivo_sem_extracao(
        "FATO RELEVANTE sobre aquisicao de participacao.",
        "SAPR4", HOJE) == "sem_tipo_provento"
    assert diagnosticar_motivo_sem_extracao(
        TEXTO_BBSE, "BBSE3", HOJE) == "sem_valor_por_acao"
    assert diagnosticar_motivo_sem_extracao(
        "Dividendos de R$ 0,50 por acao serao deliberados.",
        "SAPR4", HOJE) == "sem_data_com"
    assert diagnosticar_motivo_sem_extracao(
        TEXTO_SAPR, "SAPR4", date(2027, 1, 10)) == "data_com_passada"


def test_proventos_b3_registram_ignorados_com_motivo(tmp_path):
    repo = BudgetRepository(str(tmp_path / "teste.db"))
    payload = [{"code": "KNCR", "cashDividends": [
        {"isinCode": "BRKNCRCTF000", "label": "RENDIMENTO",
         "rate": "1,00000000000", "lastDatePrior": "30/11/2026",
         "paymentDate": "11/12/2026"},
        {"isinCode": "BRKNCRR37M18", "label": "RENDIMENTO",
         "rate": "1,00000000000", "lastDatePrior": "30/11/2026",
         "paymentDate": "11/12/2026"},
        {"isinCode": "BRKNCRCTF000", "label": "BONIFICACAO",
         "rate": "0,50000000000", "lastDatePrior": "30/11/2026",
         "paymentDate": "11/12/2026"},
    ]}]
    resultado = coletar_b3(
        repo, ["KNCR11"], hoje=date(2026, 12, 1),
        buscar_fii=lambda codigo: payload)
    assert resultado["gravados"] == 1

    dados = relatorio(repo)
    assert dados["totais"]["vistos"] == 3
    assert dados["totais"]["extraidos"] == 1
    assert dados["totais"]["ignorados"] == 2
    motivos = {m["motivo"] for m in dados["motivos"]}
    assert motivos == {"classe_nao_principal", "tipo_desconhecido"}
    emissores = {(e["coletor"], e["emissor"])
                 for e in dados["por_emissor"]}
    assert ("proventos_b3", "KNCR11") in emissores
    assert ("proventos_b3", "KNCR") in emissores


def test_documento_antes_do_relatorio_aparece_a_parte(tmp_path):
    repo = BudgetRepository(str(tmp_path / "teste.db"))
    assert repo.get_schema_version() == SCHEMA_VERSION == 11
    repo.registrar_anuncio_oficial_visto("999", "SAPR4")
    dados = relatorio(repo)
    assert dados["totais"]["vistos"] == 0
    assert dados["totais"]["documentos_antes_do_relatorio"] == 1


def _client_autenticado():
    client = TestClient(app)
    token = create_session_token(
        user_id=1, username="cobertura", role="investidor",
        secret_key=settings.secret_key)
    client.cookies.set("barsi_session", token)
    return client


def test_endpoint_cobertura_exige_autenticacao_e_nao_vaza():
    assert TestClient(app).get(
        "/api/coletores/cobertura").status_code == 401
    BudgetRepository(settings.sqlite_db_path)
    res = _client_autenticado().get("/api/coletores/cobertura")
    assert res.status_code == 200
    corpo = res.json()
    assert "totais" in corpo and "por_emissor" in corpo
    assert "motivos" in corpo and "ignorados_recentes" in corpo
    assert settings.sqlite_db_path not in res.text
    assert settings.secret_key not in res.text
    assert "hostname" not in res.text


def test_painel_cobertura_na_quant():
    pagina = _client_autenticado().get("/quant")
    assert pagina.status_code == 200
    assert "Cobertura dos coletores" in pagina.text
    assert "/api/coletores/cobertura" in pagina.text
    assert "quant-cobertura-coletores" in pagina.text
