"""Scroll infinito dos extratos: paginacao estavel de 10 a 100 por pagina.

O endpoint alimenta a lista de Transacoes Bancarias Conciliadas, que
carrega a primeira pagina e anexa as seguintes ao chegar perto do fim.
Ordem estavel (data DESC, id DESC) garante nao repetir nem pular item
entre paginas; has_more/next_offset dizem ao frontend quando parar.
"""
from starlette.testclient import TestClient

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.api.http import app
from barsi.config import settings
from barsi.infra.security import create_session_token


def _client(uid=1):
    client = TestClient(app)
    token = create_session_token(
        user_id=uid, username=f"extratos{uid}", role="investidor",
        secret_key=settings.secret_key)
    client.cookies.set("barsi_session", token)
    return client


def _seed(uid=1, total=25):
    repo = BudgetRepository(settings.sqlite_db_path, user_id=uid)
    for i in range(1, total + 1):
        repo.persist_transacoes([{
            "fitid": f"SCROLL_{uid}_{i}",
            "data": "2026-11-01",
            "descricao": f"Transacao exemplo {i}",
            "categoria": "Geral",
            "tipo": "DEBIT",
            "valor": 10.0 + i,
        }])
    return repo


def test_paginas_de_10_sem_repetir_nem_pular():
    _seed(total=25)
    client = _client()
    ids = []
    offset = 0
    while True:
        resp = client.get(f"/api/extratos/transacoes?limit=10&offset={offset}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_count"] == 25
        assert data["limit"] == 10
        ids.extend(t["id"] for t in data["transacoes"])
        if not data["has_more"]:
            assert data["next_offset"] is None
            break
        offset = data["next_offset"]
    assert len(ids) == 25
    assert len(set(ids)) == 25


def test_limite_configuravel_entre_10_e_100():
    _seed(total=25)
    client = _client()
    # abaixo do minimo e acima do maximo sao limitados a faixa 10..100
    data = client.get("/api/extratos/transacoes?limit=1").json()
    assert data["limit"] == 10
    assert data["count"] == 10
    data = client.get("/api/extratos/transacoes?limit=500").json()
    assert data["limit"] == 100
    assert data["count"] == 25
    assert data["has_more"] is False
    # padrao sem parametro: 10
    data = client.get("/api/extratos/transacoes").json()
    assert data["limit"] == 10
    assert data["count"] == 10
    assert data["has_more"] is True
    assert data["next_offset"] == 10


def test_pagina_alem_do_fim_vem_vazia():
    _seed(total=25)
    client = _client()
    data = client.get("/api/extratos/transacoes?limit=10&offset=1000").json()
    assert data["count"] == 0
    assert data["transacoes"] == []
    assert data["total_count"] == 25
    assert data["has_more"] is False
    assert data["next_offset"] is None


def test_isolamento_por_usuario():
    _seed(uid=1, total=12)
    _seed(uid=2, total=3)
    data1 = _client(uid=1).get("/api/extratos/transacoes?limit=100").json()
    data2 = _client(uid=2).get("/api/extratos/transacoes?limit=100").json()
    assert data1["total_count"] == 12
    assert data2["total_count"] == 3
    assert all("exemplo" in t["descricao"] for t in data2["transacoes"])


def test_sem_login_retorna_401():
    _seed(total=5)
    resp = TestClient(app).get("/api/extratos/transacoes?limit=10")
    assert resp.status_code == 401


def test_pagina_tem_sentinela_botoes_e_disparo_sem_depender_so_do_observador():
    """Regressao 2026-12-27: scroll nao disparava na tela do investidor.

    A pagina precisa da sentinela, dos botoes Anterior/Proxima como
    navegacao manual garantida e do JS com conferencia da sentinela apos
    cada pagina e no evento de scroll (o IntersectionObserver so dispara
    na travessia; sentinela que continua visivel nao gera novo disparo).
    O script vai versionado para nao vir do cache antigo do aparelho.
    """
    _seed(total=25)
    client = _client()
    pagina = client.get("/extratos")
    assert pagina.status_code == 200
    assert 'id="transacoes-sentinela"' in pagina.text
    assert 'id="btn-pag-prev"' in pagina.text
    assert 'id="btn-pag-next"' in pagina.text
    assert "paginaAnteriorTransacoes()" in pagina.text
    assert "proximaPaginaTransacoes()" in pagina.text
    assert "/static/js/extratos.js?v=" in pagina.text

    js = client.get("/static/js/extratos.js")
    assert js.status_code == 200
    assert "verificarSentinelaTransacoes" in js.text
    assert 'addEventListener("scroll", verificarSentinelaTransacoes' in js.text
    assert "getBoundingClientRect" in js.text
    assert "function proximaPaginaTransacoes" in js.text
    assert "function paginaAnteriorTransacoes" in js.text
