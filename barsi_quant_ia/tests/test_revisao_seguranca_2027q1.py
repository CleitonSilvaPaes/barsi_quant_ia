"""Revisao de seguranca trimestral 2027-Q1 (roadmap 1.4).

Achados corrigidos: proventos do fechamento mensal sem filtro de
usuario, webhook do Telegram dispensando segredo por header de
proxy forjado, paginas HTML autenticadas sem no-store e erro sem
escape em innerHTML.
"""
import sqlite3
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.api.http import app
from barsi.config import settings
from barsi.services.fechamento_mensal import conferir_fechamento_mensal

SRC = Path(__file__).resolve().parents[1] / "src" / "barsi"


def test_fechamento_proventos_so_do_dono(tmp_path):
    db = str(tmp_path / "fechamento.db")
    BudgetRepository(db)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO dividends_received"
            " (ticker, data_pagamento, mes_ano, valor_total, user_id)"
            " VALUES ('MXRF11', '2026-12-15', '2026-12', 30.5, 1)")
        conn.execute(
            "INSERT INTO dividends_received"
            " (ticker, data_pagamento, mes_ano, valor_total, user_id)"
            " VALUES ('PETR4', '2026-12-15', '2026-12', 999.0, 2)")
        conn.commit()
    resultado = conferir_fechamento_mensal(
        db, user_id=1, mes="2026-12", hoje=date(2027, 1, 10))
    proventos = next(i for i in resultado["itens"]
                     if i["chave"] == "proventos")
    assert proventos["dados"] == {"registros": 1, "total": 30.5}


def test_webhook_telegram_header_forjado_nao_dispensa_segredo(monkeypatch):
    monkeypatch.setattr(settings, "telegram_webhook_secret", "",
                        raising=False)
    client = TestClient(app, client=("203.0.113.9", 12345))
    resp = client.post(
        "/api/telegram/webhook",
        json={"message": {"chat": {"id": 1}, "text": "/status"}},
        headers={"X-Forwarded-For": "127.0.0.1",
                 "CF-Connecting-IP": "127.0.0.1"})
    assert resp.status_code == 403


def test_pagina_html_autenticada_sem_cache_compartilhado():
    client = TestClient(app)
    resp = client.get("/login")
    assert resp.headers.get("Cache-Control") == "no-store"
    resp = client.get("/manifest.json")
    assert resp.headers.get("Cache-Control") != "no-store"


def test_erro_em_innerhtml_escapado():
    for relativo in ("api/static/js/carteira.js",
                     "api/static/js/insights.js",
                     "api/templates/aportes.html"):
        texto = (SRC / relativo).read_text(encoding="utf-8")
        assert "${err}" not in texto, relativo
        assert "${esc(err)}" in texto, relativo
