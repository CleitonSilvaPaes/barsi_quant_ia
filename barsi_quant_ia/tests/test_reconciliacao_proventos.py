"""Testes da reconciliacao automatica entre proventos anunciados e creditos OFX."""
from datetime import date

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.domain.models import Position
from barsi.services.reconciliacao_proventos import reconciliar_anunciados_com_ofx


def _setup_repo(tmp_path):
    db_file = str(tmp_path / "test_reconcilia_prov.db")
    repo = BudgetRepository(db_file)
    repo.persist_positions([
        Position(ticker="BBAS3", row_index=1, preco_atual=26.0, div_proj=2.5, qtd_antes=100),
        Position(ticker="TAEE11", row_index=2, preco_atual=35.0, div_proj=3.5, qtd_antes=200),
    ])
    return repo


def test_reconcilia_dividendo_e_jcp_com_ir_e_idempotencia(tmp_path):
    repo = _setup_repo(tmp_path)
    repo.registrar_provento_anunciado("BBAS3", "jcp", 0.50, data_com="2026-06-01", data_pagamento="2026-06-15", fonte="b3")
    repo.registrar_provento_anunciado("TAEE11", "dividendo", 0.80, data_com="2026-06-02", data_pagamento="2026-06-16", fonte="b3")
    # Anuncio futuro ainda nao vencido
    repo.registrar_provento_anunciado("BBAS3", "dividendo", 0.40, data_com="2026-07-01", data_pagamento="2026-07-20", fonte="cvm")

    # JCP BBAS3: 100 * 0.50 * 0.85 (15% IR) = 42.50
    # Dividendo TAEE11: 200 * 0.80 = 160.00 (caiu 1 dia util depois)
    repo.persist_transacoes([
        {
            "id_transacao": "fit-jcp-bbas3",
            "data": "2026-06-15",
            "tipo": "CREDIT",
            "valor": 42.50,
            "descricao": "JCP BBAS3",
            "categoria": "Proventos B3",
            "ticker_relacionado": "BBAS3",
        },
        {
            "id_transacao": "fit-div-taee11",
            "data": "2026-06-17",
            "tipo": "CREDIT",
            "valor": 160.00,
            "descricao": "DIVIDENDO TAEE11",
            "categoria": "Proventos B3",
            "ticker_relacionado": "TAEE11",
        },
    ])

    res1 = reconciliar_anunciados_com_ofx(repo, hoje=date(2026, 6, 20))
    assert res1["conciliados"] == 2
    assert res1["ja_existentes"] == 0
    assert res1["pendentes_sem_credito"] == []

    divs = repo.list_dividends_received(year=2026)
    assert len(divs) == 2
    por_ticker = {d["ticker"]: d for d in divs}
    assert por_ticker["BBAS3"]["valor_total"] == 42.50
    assert por_ticker["BBAS3"]["tipo"] == "JCP"
    assert por_ticker["TAEE11"]["valor_total"] == 160.00
    assert por_ticker["TAEE11"]["fonte"] == "ofx_reconciliado"

    # 2a execucao deve ser 100% idempotente
    res2 = reconciliar_anunciados_com_ofx(repo, hoje=date(2026, 6, 20))
    assert res2["conciliados"] == 0
    assert res2["ja_existentes"] == 2
    assert len(repo.list_dividends_received(year=2026)) == 2


def test_reconcilia_aponta_anuncio_vencido_sem_credito(tmp_path):
    repo = _setup_repo(tmp_path)
    repo.registrar_provento_anunciado("BBAS3", "dividendo", 0.50, data_com="2026-05-01", data_pagamento="2026-05-10", fonte="b3")

    res = reconciliar_anunciados_com_ofx(repo, hoje=date(2026, 5, 25))
    assert res["conciliados"] == 0
    assert len(res["pendentes_sem_credito"]) == 1
    assert res["pendentes_sem_credito"][0]["ticker"] == "BBAS3"
    assert res["pendentes_sem_credito"][0]["esperado_liquido"] == 50.0


def test_endpoint_proventos_reconciliacao_auth(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from barsi.api.http import app
    from barsi.config import settings
    from barsi.infra.security import create_session_token

    db_file = str(tmp_path / "test_ep_reconcilia.db")
    monkeypatch.setattr(settings, "sqlite_db_path", db_file)
    repo = BudgetRepository(db_file)
    repo.persist_positions([Position(ticker="BBAS3", row_index=1, preco_atual=26.0, div_proj=2.5, qtd_antes=100)])
    repo.registrar_provento_anunciado("BBAS3", "dividendo", 0.50, data_com="2025-01-02", data_pagamento="2025-01-10", fonte="b3")

    client = TestClient(app)
    assert client.post("/api/proventos/reconciliacao").status_code == 401

    token = create_session_token(1, "investidor_teste", "investidor", settings.secret_key, jti="ep_rec_jti")
    client.cookies.set("barsi_session", token)
    # GET nao executa escrita: metodo nao permitido
    assert client.get("/api/proventos/reconciliacao").status_code in (401, 405)
    resp = client.post("/api/proventos/reconciliacao")
    assert resp.status_code == 200
    data = resp.json()
    assert data["conciliados"] == 0
    assert len(data["pendentes_sem_credito"]) == 1


def test_reconciliacao_isolamento_entre_usuarios(tmp_path):
    db_file = str(tmp_path / "test_isolamento.db")
    repo1 = BudgetRepository(db_file, user_id=1)
    repo1.persist_positions([Position(ticker="BBAS3", row_index=1, preco_atual=26.0, div_proj=2.5, qtd_antes=100)])
    repo1.registrar_provento_anunciado("BBAS3", "dividendo", 0.50, data_com="2026-06-01", data_pagamento="2026-06-15", fonte="b3")
    # Credito pertence ao usuario 2: nao pode conciliar para o usuario 1
    repo2 = BudgetRepository(db_file, user_id=2)
    repo2.persist_transacoes([{
        "id_transacao": "fit-outro-usuario", "data": "2026-06-15", "tipo": "CREDIT",
        "valor": 50.00, "descricao": "DIVIDENDO BBAS3", "categoria": "Proventos B3",
        "ticker_relacionado": "BBAS3",
    }])
    res = reconciliar_anunciados_com_ofx(repo1, hoje=date(2026, 6, 25))
    assert res["conciliados"] == 0
    assert len(res["pendentes_sem_credito"]) == 1
    assert res["pendentes_sem_credito"][0]["quantidade_fonte"] == "atual_sem_historico_data_com"


def test_reconciliacao_parcelas_distintas_nao_se_engolem(tmp_path):
    repo = _setup_repo(tmp_path)
    # Duas parcelas proximas do mesmo ticker/tipo, valores distintos
    repo.registrar_provento_anunciado("BBAS3", "dividendo", 0.50, data_com="2026-06-01", data_pagamento="2026-06-15", fonte="b3")
    repo.registrar_provento_anunciado("BBAS3", "dividendo", 0.20, data_com="2026-06-03", data_pagamento="2026-06-17", fonte="b3")
    repo.persist_transacoes([
        {"id_transacao": "fit-parcela-1", "data": "2026-06-15", "tipo": "CREDIT", "valor": 50.00,
         "descricao": "DIVIDENDO BBAS3", "categoria": "Proventos B3", "ticker_relacionado": "BBAS3"},
        {"id_transacao": "fit-parcela-2", "data": "2026-06-17", "tipo": "CREDIT", "valor": 20.00,
         "descricao": "DIVIDENDO BBAS3", "categoria": "Proventos B3", "ticker_relacionado": "BBAS3"},
    ])
    res = reconciliar_anunciados_com_ofx(repo, hoje=date(2026, 6, 25))
    assert res["conciliados"] == 2
    assert len(repo.list_dividends_received(year=2026)) == 2
