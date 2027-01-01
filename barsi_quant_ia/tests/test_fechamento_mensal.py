"""Cadencia mensal de fechamento: conferencia de leitura sem inventar.

Snapshot, ancora do caixa, OFX, varredura, proventos e aporte
vigente lidos do banco; ausencia vira pendencia declarada.
"""
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.api.http import app
from barsi.config import settings
from barsi.infra.security import create_session_token
from barsi.services.fechamento_mensal import conferir_fechamento_mensal

HOJE = date(2027, 1, 10)


def _banco(tmp_path):
    db = str(tmp_path / "fechamento.db")
    BudgetRepository(db)
    return db


def _semear(db):
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO portfolio_snapshots"
            " (data_snapshot, patrimonio_total, cotas_totais, user_id)"
            " VALUES ('2026-12-30', 9773.89, 644, 1)")
        conn.execute(
            "INSERT INTO saldo_caixa_registros"
            " (user_id, data, valor) VALUES (1, '2026-12-23', 8315.91)")
        conn.execute(
            "INSERT INTO transacoes"
            " (fitid, data, mes_ano, tipo, valor, descricao, user_id)"
            " VALUES ('f1', '2026-12-04', '2026-12', 'CREDIT', 100.0,"
            " 'salario', 1)")
        conn.execute(
            "INSERT INTO audit_log (action, target, reason, created_at)"
            " VALUES ('scan_alertas', 'monitoramento', '',"
            " '2027-01-04 12:00:00')")
        conn.execute(
            "INSERT INTO dividends_received"
            " (ticker, data_pagamento, mes_ano, valor_total)"
            " VALUES ('MXRF11', '2026-12-15', '2026-12', 30.5)")
        conn.execute(
            "INSERT INTO aporte_mensal_config"
            " (user_id, valor, vigencia_inicio)"
            " VALUES (1, 790.35, '2027-01-01')")
        conn.commit()


def test_mes_anterior_fechado_sem_pendencia(tmp_path):
    db = _banco(tmp_path)
    _semear(db)
    # Ancora dentro de dezembro: caixa ok mesmo sendo do dia 23.
    resultado = conferir_fechamento_mensal(db, hoje=HOJE)
    assert resultado["mes"] == "2026-12"
    assert resultado["fechado"] is True
    assert resultado["pendencias"] == []
    estados = {i["chave"]: i["estado"] for i in resultado["itens"]}
    assert estados == {
        "snapshot": "ok", "caixa": "ok", "ofx": "ok",
        "varredura": "ok", "proventos": "informativo", "aporte": "ok",
    }
    proventos = next(i for i in resultado["itens"]
                     if i["chave"] == "proventos")
    assert proventos["dados"]["total"] == 30.5


def test_ausencias_viram_pendencia_declarada(tmp_path):
    db = _banco(tmp_path)
    resultado = conferir_fechamento_mensal(db, hoje=HOJE)
    assert resultado["fechado"] is False
    chaves = {i["chave"] for i in resultado["itens"]
              if i["estado"] == "pendente"}
    assert chaves == {"snapshot", "caixa", "ofx", "varredura", "aporte"}
    assert len(resultado["pendencias"]) == 5


def test_ancora_velha_e_varredura_antiga_sao_pendencia(tmp_path):
    db = _banco(tmp_path)
    _semear(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE saldo_caixa_registros"
                     " SET data = '2026-11-20'")
        conn.execute("UPDATE audit_log"
                     " SET created_at = '2026-12-30 12:00:00'")
        conn.commit()
    resultado = conferir_fechamento_mensal(db, hoje=HOJE)
    estados = {i["chave"]: i["estado"] for i in resultado["itens"]}
    assert estados["caixa"] == "pendente"
    assert estados["varredura"] == "pendente"
    caixa = next(i for i in resultado["itens"] if i["chave"] == "caixa")
    assert caixa["dados"]["idade_dias_fim_mes"] == 41


def test_isolamento_por_usuario(tmp_path):
    db = _banco(tmp_path)
    _semear(db)
    resultado = conferir_fechamento_mensal(db, user_id=2, hoje=HOJE)
    estados = {i["chave"]: i["estado"] for i in resultado["itens"]}
    assert estados["snapshot"] == "pendente"
    assert estados["ofx"] == "pendente"
    assert estados["aporte"] == "pendente"


def test_mes_invalido_recusa(tmp_path):
    db = _banco(tmp_path)
    with pytest.raises(ValueError):
        conferir_fechamento_mensal(db, mes="2026-13", hoje=HOJE)
    with pytest.raises(ValueError):
        conferir_fechamento_mensal(db, mes="dezembro", hoje=HOJE)


def test_endpoint_exige_autenticacao_e_valida_mes():
    assert TestClient(app).get("/api/fechamento-mensal").status_code == 401
    client = TestClient(app)
    token = create_session_token(
        user_id=1, username="fechamento", role="investidor",
        secret_key=settings.secret_key)
    client.cookies.set("barsi_session", token)
    BudgetRepository(settings.sqlite_db_path)
    res = client.get("/api/fechamento-mensal", params={"mes": "2026-12"})
    assert res.status_code == 200
    corpo = res.json()
    assert corpo["mes"] == "2026-12"
    assert {i["chave"] for i in corpo["itens"]} >= {"snapshot", "ofx"}
    assert settings.sqlite_db_path not in res.text
    assert client.get(
        "/api/fechamento-mensal",
        params={"mes": "2026-13"}).status_code == 422


def test_card_na_home_sem_handler_inline():
    home = (Path(__file__).resolve().parents[1]
            / "src/barsi/api/templates/home.html").read_text(
                encoding="utf-8")
    assert 'id="card-fechamento-mensal"' in home
    assert "/api/fechamento-mensal" in home
    assert "onclick=" not in home
    assert 'style="' not in home
