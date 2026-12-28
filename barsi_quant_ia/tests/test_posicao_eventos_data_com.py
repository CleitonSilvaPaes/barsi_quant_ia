"""Historico de posicao por data-com (roadmap 2.5).

Evento com fonte declarada torna o esperado da reconciliacao exato;
sem evento ate a data-com, a limitacao atual continua declarada.
Base inicial so da posicao vigente registrada, sem historia inventada.
"""
import sqlite3
from datetime import date

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.adapters.history.schema import SCHEMA_VERSION
from barsi.domain.models import Position
from barsi.services.reconciliacao_proventos import reconciliar_anunciados_com_ofx

HOJE = date(2025, 6, 25)


def _repo(tmp_path, nome="posicao.db", user_id=1, qtd=100):
    repo = BudgetRepository(str(tmp_path / nome), user_id=user_id)
    repo.persist_positions([
        Position(ticker="BBAS3", row_index=1, preco_atual=26.0,
                 div_proj=2.5, qtd_antes=qtd),
    ], fonte="manual")
    return repo


def _anuncio_e_credito(repo, valor, vpa=0.50, data_com="2025-06-02",
                       data_pagamento="2025-06-16", fitid="fit-1"):
    repo.registrar_provento_anunciado(
        "BBAS3", "dividendo", vpa, data_com=data_com,
        data_pagamento=data_pagamento, fonte="b3")
    repo.persist_transacoes([{
        "id_transacao": fitid, "data": data_pagamento, "tipo": "CREDIT",
        "valor": valor, "descricao": "DIVIDENDO BBAS3",
        "categoria": "Proventos B3", "ticker_relacionado": "BBAS3",
    }])


def test_schema_v12_e_base_inicial_da_posicao_vigente(tmp_path):
    db = str(tmp_path / "base.db")
    repo = BudgetRepository(db)
    assert repo.get_schema_version() == SCHEMA_VERSION == 13
    # Posicao que ja existia antes do historico, registrada em janeiro:
    # a base nasce dessa data/fonte, sem reconstruir compra anterior.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO positions (ticker, qtd_antes, preco_atual, "
            "user_id, updated_at) VALUES ('TAEE11', 200, 35.0, 1, "
            "'2025-01-15 10:00:00')")
    repo2 = BudgetRepository(db)
    assert repo2.quantidade_na_data("TAEE11", "2025-01-14") is None
    base = repo2.quantidade_na_data("TAEE11", "2025-06-02")
    assert base["quantidade"] == 200
    assert base["data_evento"] == "2025-01-15"
    assert base["fonte"] == "posicao_registrada"
    cobertura = repo2.cobertura_historico_posicao()
    assert cobertura["eventos"] == 1
    assert cobertura["eventos_recentes"][0]["quantidade_delta"] is None
    # Idempotente: reiniciar nao duplica a base.
    assert BudgetRepository(db).cobertura_historico_posicao()["eventos"] == 1


def test_mudanca_de_quantidade_vira_evento_com_fonte(tmp_path):
    repo = _repo(tmp_path, qtd=100)
    # So preco: nenhum evento novo.
    repo.persist_positions([
        Position(ticker="BBAS3", row_index=1, preco_atual=27.0,
                 div_proj=2.5, qtd_antes=100)], fonte="sincronizacao")
    assert repo.cobertura_historico_posicao()["eventos"] == 1
    # Compra e venda registradas com a fonte de quem gravou.
    repo.persist_positions([
        Position(ticker="BBAS3", row_index=1, preco_atual=27.0,
                 div_proj=2.5, qtd_antes=130)], fonte="custodia_b3")
    repo.persist_positions([
        Position(ticker="BBAS3", row_index=1, preco_atual=27.0,
                 div_proj=2.5, qtd_antes=110)], fonte="manual")
    recentes = repo.cobertura_historico_posicao()["eventos_recentes"]
    assert [(e["tipo"], e["quantidade_delta"], e["quantidade_apos"],
             e["fonte"]) for e in recentes[:2]] == [
        ("venda", -20, 110, "manual"),
        ("compra", 30, 130, "custodia_b3"),
    ]


def test_reconciliacao_exata_usa_quantidade_da_data_com(tmp_path):
    # Hoje tem 150, mas na data-com tinha 100: esperado exato e 50,00.
    repo = _repo(tmp_path, qtd=150)
    repo.registrar_evento_posicao(
        "BBAS3", "quantidade", 100, data="2025-06-01",
        fonte="manual_declarado")
    _anuncio_e_credito(repo, 50.00)
    res = reconciliar_anunciados_com_ofx(repo, hoje=HOJE)
    assert res["conciliados"] == 1
    detalhe = res["detalhes"][0]
    assert detalhe["quantidade"] == 100
    assert detalhe["quantidade_fonte"] == "historico_data_com:manual_declarado"
    assert detalhe["esperado_liquido"] == 50.0
    assert res["cobertura_quantidade"] == {
        "com_historico_data_com": 1, "sem_historico_data_com": 0}
    assert repo.list_dividends_received()[0]["quantidade"] == 100


def test_tolerancia_exata_recusa_credito_dentro_dos_10pct(tmp_path):
    # 55,00 passaria na tolerancia antiga (10% de 50); com quantidade
    # exata da data-com nao concilia e vira pendencia declarada.
    repo = _repo(tmp_path, qtd=100)
    repo.registrar_evento_posicao(
        "BBAS3", "quantidade", 100, data="2025-06-01",
        fonte="manual_declarado")
    _anuncio_e_credito(repo, 55.00)
    res = reconciliar_anunciados_com_ofx(repo, hoje=HOJE)
    assert res["conciliados"] == 0
    assert len(res["pendentes_sem_credito"]) == 1
    pendente = res["pendentes_sem_credito"][0]
    assert pendente["esperado_liquido"] == 50.0
    assert pendente["tolerancia"] == "exata_max_0.5pct_ou_2_centavos"


def test_sem_historico_mantem_limitacao_e_tolerancia_atuais(tmp_path):
    repo = _repo(tmp_path, qtd=100)
    _anuncio_e_credito(repo, 55.00)
    res = reconciliar_anunciados_com_ofx(repo, hoje=HOJE)
    assert res["conciliados"] == 1
    assert res["detalhes"][0]["quantidade_fonte"] == (
        "atual_sem_historico_data_com")
    assert res["cobertura_quantidade"]["sem_historico_data_com"] == 1


def test_parcelas_distintas_com_historico_nao_se_engolem(tmp_path):
    repo = _repo(tmp_path, qtd=100)
    repo.registrar_evento_posicao(
        "BBAS3", "quantidade", 100, data="2025-06-01",
        fonte="manual_declarado")
    _anuncio_e_credito(repo, 50.00, vpa=0.50, fitid="fit-parcela-1")
    _anuncio_e_credito(repo, 20.00, vpa=0.20, data_com="2025-06-03",
                       data_pagamento="2025-06-17", fitid="fit-parcela-2")
    res = reconciliar_anunciados_com_ofx(repo, hoje=HOJE)
    assert res["conciliados"] == 2
    assert len(repo.list_dividends_received(year=2025)) == 2
    res2 = reconciliar_anunciados_com_ofx(repo, hoje=HOJE)
    assert res2["conciliados"] == 0
    assert res2["ja_existentes"] == 2


def test_venda_depois_da_data_com_mantem_direito(tmp_path):
    repo = _repo(tmp_path, qtd=100)
    repo.registrar_evento_posicao(
        "BBAS3", "quantidade", 100, data="2025-06-01",
        fonte="manual_declarado")
    _anuncio_e_credito(repo, 50.00)
    assert repo.delete_position("BBAS3") is True
    assert repo.load_positions() == []
    res = reconciliar_anunciados_com_ofx(repo, hoje=HOJE)
    assert res["conciliados"] == 1
    assert res["detalhes"][0]["quantidade"] == 100


def test_compra_depois_da_data_com_nao_cria_direito(tmp_path):
    repo = _repo(tmp_path, qtd=100)
    repo.registrar_evento_posicao(
        "BBAS3", "quantidade", 0, data="2025-06-01",
        fonte="manual_declarado")
    _anuncio_e_credito(repo, 50.00)
    res = reconciliar_anunciados_com_ofx(repo, hoje=HOJE)
    assert res["conciliados"] == 0
    assert res["pendentes_sem_credito"] == []
    assert len(res["sem_direito_data_com"]) == 1


def test_isolamento_entre_usuarios(tmp_path):
    db = "isolamento.db"
    repo1 = _repo(tmp_path, nome=db, user_id=1, qtd=100)
    repo2 = BudgetRepository(str(tmp_path / db), user_id=2)
    repo2.registrar_evento_posicao(
        "BBAS3", "quantidade", 999, data="2025-06-01",
        fonte="manual_declarado")
    # Evento e cobertura de um nao aparecem para o outro.
    assert repo1.quantidade_na_data("BBAS3", "2025-06-02") is None
    assert repo2.quantidade_na_data("BBAS3", "2025-06-02")["quantidade"] == 999
    assert repo1.cobertura_historico_posicao()["tickers_carteira"] == 1
    # Recebido do usuario 2 nao engole a conciliacao do usuario 1.
    repo2.record_dividend_received(
        ticker="BBAS3", data_pagamento="2025-06-16", valor_total=50.0,
        quantidade=100, tipo="DIVIDENDO", fonte="manual")
    _anuncio_e_credito(repo1, 50.00)
    res = reconciliar_anunciados_com_ofx(repo1, hoje=HOJE)
    assert res["conciliados"] == 1
    assert res["detalhes"][0]["quantidade_fonte"] == (
        "atual_sem_historico_data_com")
    assert len(repo1.list_dividends_received(year=2025)) == 1
    assert len(repo2.list_dividends_received(year=2025)) == 1


def test_endpoint_posicao_eventos_auth_e_registro(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from barsi.api.http import app
    from barsi.config import settings
    from barsi.infra.security import create_session_token

    db_file = str(tmp_path / "endpoint.db")
    monkeypatch.setattr(settings, "sqlite_db_path", db_file)
    _repo(tmp_path, nome="endpoint.db", qtd=100)
    client = TestClient(app)
    assert client.get("/api/carteira/posicao-eventos").status_code == 401
    assert client.post("/api/carteira/posicao-eventos", json={
        "ticker": "BBAS3", "tipo": "compra", "quantidade_apos": 120,
    }).status_code == 401

    token = create_session_token(
        1, "investidor_teste", "investidor", settings.secret_key,
        jti="pos_eventos_jti")
    client.cookies.set("barsi_session", token)
    resp = client.post("/api/carteira/posicao-eventos", json={
        "ticker": "BBAS3", "tipo": "quantidade", "quantidade_apos": 80,
        "data": "2025-06-01", "nota": "conferido no extrato da corretora",
    })
    assert resp.status_code == 200
    assert resp.json()["evento"]["fonte"] == "manual_declarado"
    cobertura = client.get("/api/carteira/posicao-eventos").json()
    assert cobertura["tickers_com_historico"] == 1
    assert cobertura["por_ticker"][0]["ticker"] == "BBAS3"
    # Evento futuro e recusado, nao vira previsao de posicao.
    futuro = client.post("/api/carteira/posicao-eventos", json={
        "ticker": "BBAS3", "tipo": "compra", "quantidade_apos": 200,
        "data": "2999-01-01",
    })
    assert futuro.status_code == 400


def test_painel_historico_posicao_na_quant(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from barsi.api.http import app
    from barsi.config import settings
    from barsi.infra.security import create_session_token

    monkeypatch.setattr(settings, "sqlite_db_path",
                        str(tmp_path / "painel.db"))
    client = TestClient(app)
    token = create_session_token(
        1, "investidor_teste", "investidor", settings.secret_key,
        jti="pos_painel_jti")
    client.cookies.set("barsi_session", token)
    pagina = client.get("/quant")
    assert pagina.status_code == 200
    assert "Histórico de posição por data-com" in pagina.text
    assert "/api/carteira/posicao-eventos" in pagina.text
    assert "quant-posicao-eventos" in pagina.text
