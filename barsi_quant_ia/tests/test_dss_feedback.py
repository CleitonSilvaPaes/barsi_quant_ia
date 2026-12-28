"""Feedback do DSS: registro idempotente, desfecho e metricas.

Mesmo rotulo do treino: sustentou se os proventos por cota dos 12m
seguintes somam >= 80% da base dos 12m anteriores. Antes do fim da
janela so "sustentou" e decidivel; sem desfecho, aguardando janela.
"""
import sqlite3
from datetime import date, timedelta

from starlette.testclient import TestClient

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.api.http import app
from barsi.config import settings
from barsi.domain.dss_feedback import (
    conferir_desfecho, decisao_do_score, metricas_feedback)
from barsi.infra.security import create_session_token


def _repo(uid=1):
    return BudgetRepository(settings.sqlite_db_path, user_id=uid)


def _provento(ticker, data, por_cota):
    conn = sqlite3.connect(settings.sqlite_db_path)
    conn.execute(
        "INSERT INTO dividends_received"
        " (ticker, data_pagamento, mes_ano, valor_total, valor_por_cota,"
        "  quantidade, tipo, fonte) VALUES (?,?,?,?,?,?,?,?)",
        (ticker, data, data[:7], por_cota * 100, por_cota, 100,
         "RENDIMENTO", "manual"))
    conn.commit()
    conn.close()


def test_decisao_por_limiares_do_veto():
    assert decisao_do_score(0.39) == "veto"
    assert decisao_do_score(0.40) == "alerta"
    assert decisao_do_score(0.59) == "alerta"
    assert decisao_do_score(0.60) == "livre"


def test_desfecho_sustentou_antes_do_fim_da_janela():
    prev = date(2026, 1, 10)
    proventos = [(date(2026, 3, 1), 0.50), (date(2026, 6, 1), 0.40)]
    # 0.90 >= 80% de 1.00: decidido mesmo com a janela aberta.
    assert conferir_desfecho(prev, 1.0, proventos,
                             date(2026, 7, 1)) == "sustentou"


def test_desfecho_aguardando_e_cortou_no_fim_da_janela():
    prev = date(2026, 1, 10)
    proventos = [(date(2026, 3, 1), 0.30)]
    assert conferir_desfecho(prev, 1.0, proventos,
                             date(2026, 7, 1)) is None
    fim = prev + timedelta(days=365)
    assert conferir_desfecho(prev, 1.0, proventos, fim) == "cortou"
    # Sem base nao ha rotulo comparavel.
    assert conferir_desfecho(prev, 0.0, proventos, fim) is None


def test_registro_idempotente_e_conferencia_no_repo():
    repo = _repo()
    assert repo.registrar_previsao_dss(
        "2026-01-10", "MXRF11", 0.82, "livre", "gbm_walk_forward",
        features={"label": "ALTA"}, base_12m_por_cota=1.0) is True
    # Mesmo dia/ticker/modelo nao duplica nem sobrescreve.
    assert repo.registrar_previsao_dss(
        "2026-01-10", "MXRF11", 0.10, "veto", "gbm_walk_forward",
        base_12m_por_cota=1.0) is False
    _provento("MXRF11", "2026-04-01", 0.85)
    assert repo.conferir_desfechos_dss("2026-05-01") == 1
    fb = repo.feedback_dss()
    assert fb["metricas"]["total"] == 1
    assert fb["metricas"]["conferidas"] == 1
    assert fb["metricas"]["aguardando"] == 0
    assert fb["previsoes"][0]["desfecho"] == "sustentou"
    assert fb["previsoes"][0]["score"] == 0.82


def test_metricas_vs_baseline_trivial():
    previsoes = [
        {"score": 0.9, "desfecho": "sustentou"},
        {"score": 0.8, "desfecho": "cortou"},
        {"score": 0.2, "desfecho": "cortou"},
        {"score": 0.7, "desfecho": None},
    ]
    m = metricas_feedback(previsoes)
    assert m["conferidas"] == 3 and m["aguardando"] == 1
    assert m["acerto_dss"] == round(2 / 3, 4)
    assert m["acerto_baseline"] == round(1 / 3, 4)
    assert metricas_feedback([])["acerto_dss"] is None


def test_endpoint_feedback_autenticado():
    repo = _repo()
    repo.registrar_previsao_dss(
        "2026-12-26", "PETR4", 0.75, "livre", "gbm_walk_forward",
        base_12m_por_cota=2.0)
    client = TestClient(app)
    assert client.get("/api/dss/feedback").status_code == 401
    token = create_session_token(
        user_id=1, username="feedback1", role="investidor",
        secret_key=settings.secret_key)
    client.cookies.set("barsi_session", token)
    resp = client.get("/api/dss/feedback")
    assert resp.status_code == 200
    dados = resp.json()
    assert dados["metricas"]["total"] >= 1
    assert dados["metricas"]["aguardando"] >= 1
    assert any(p["ticker"] == "PETR4" for p in dados["previsoes"])


def test_feedback_metricas_contam_tabela_inteira_nao_so_a_pagina():
    repo = _repo()
    # 3 conferidas (2 sustentou, 1 cortou previsto pelo veto) e
    # 2 aguardando; pagina de 2 nao pode encolher as metricas.
    casos = [
        ("2026-01-05", "EXEMPLO3", 0.90, "livre", "sustentou"),
        ("2026-01-06", "EXEMPLO4", 0.80, "livre", "sustentou"),
        ("2026-01-07", "EXEMPLO5", 0.20, "veto", "cortou"),
        ("2026-01-08", "EXEMPLO6", 0.70, "livre", None),
        ("2026-01-09", "EXEMPLO7", 0.65, "livre", None),
    ]
    conn = sqlite3.connect(settings.sqlite_db_path)
    for data, ticker, score, decisao, desfecho in casos:
        conn.execute(
            "INSERT INTO dss_previsoes (user_id, data, ticker, score,"
            " decisao, modelo_versao, features_json, base_12m_por_cota,"
            " desfecho) VALUES (1,?,?,?,?,?,'{}',1.0,?)",
            (data, ticker, score, decisao, "teste", desfecho))
    conn.commit()
    conn.close()
    fb = repo.feedback_dss(limite=2)
    assert len(fb["previsoes"]) == 2
    m = fb["metricas"]
    assert m["total"] == 5
    assert m["conferidas"] == 3
    assert m["aguardando"] == m["total"] - m["conferidas"]
    assert m["acerto_dss"] == 1.0
    assert m["acerto_baseline"] == round(2 / 3, 4)
