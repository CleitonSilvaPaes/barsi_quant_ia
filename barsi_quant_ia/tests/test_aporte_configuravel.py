"""Aporte mensal configuravel com vigencia.

Padrao historico do plano sem registro; trocar o valor reflete no
snapshot e na alocacao; vigencia futura programa o reajuste sem
afetar o valor de hoje.
"""
from datetime import date, timedelta

from starlette.testclient import TestClient

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.api.http import app
from barsi.config import settings
from barsi.domain.models import Position
from barsi.infra.security import create_session_token


def _client(uid=1):
    client = TestClient(app)
    token = create_session_token(
        user_id=uid, username=f"aporte{uid}", role="investidor",
        secret_key=settings.secret_key)
    client.cookies.set("barsi_session", token)
    return client


def _seed(uid=1):
    repo = BudgetRepository(settings.sqlite_db_path, user_id=uid)
    repo.save_positions([
        Position(ticker="MXRF11", row_index=1, empresa="Maxi Renda",
                 setor="FIIs", qtd_antes=100, preco_atual=10.0,
                 div_proj=0.96, preco_teto=11.0, margem_seguranca=10.0,
                 custo_medio=9.0),
    ])
    return repo


def test_padrao_sem_registro_e_troca_reflete_no_snapshot():
    _seed()
    client = _client()
    snap = client.get("/api/sync/snapshot").json()
    assert snap["resumo"]["aporte_mensal"] == 750.0
    assert snap["alocacao_sugerida"]["orcamento"] == 750.0

    resp = client.post("/api/sync/aporte", json={"valor": 900.0})
    assert resp.status_code == 200
    dados = resp.json()
    assert dados["aporte_mensal"]["valor"] == 900.0
    assert dados["snapshot"]["resumo"]["aporte_mensal"] == 900.0
    assert dados["snapshot"]["alocacao_sugerida"]["orcamento"] == 900.0

    # alocacao do servidor sem orcamento usa o configurado
    aloc = client.get("/api/alocacao").json()
    assert aloc["orcamento"] == 900.0
    # orcamento explicito continua sendo simulacao pontual
    aloc2 = client.get("/api/alocacao?orcamento=500").json()
    assert aloc2["orcamento"] == 500.0


def test_vigencia_futura_programa_sem_afetar_hoje():
    repo = _seed()
    hoje = date.today()
    repo.definir_aporte_mensal(750.0, hoje.isoformat())
    futuro = (hoje + timedelta(days=30)).isoformat()
    repo.definir_aporte_mensal(790.35, futuro)
    atual = repo.aporte_mensal()
    assert atual["valor"] == 750.0
    assert atual["programado"] == {
        "valor": 790.35, "vigencia_inicio": futuro}
    # na data da vigencia, o programado vira o vigente
    assert repo.aporte_mensal(hoje=futuro)["valor"] == 790.35


def test_aporte_invalido_e_anonimo():
    _seed()
    client = _client()
    assert client.post(
        "/api/sync/aporte", json={"valor": -1}).status_code == 422
    assert client.post(
        "/api/sync/aporte", json={"valor": "x"}).status_code == 422
    assert TestClient(app).post(
        "/api/sync/aporte", json={"valor": 800}).status_code == 401
