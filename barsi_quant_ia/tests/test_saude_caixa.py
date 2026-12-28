"""Saude da caixa na tela: endpoint autenticado, card e carimbo do scan."""
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.adapters.history.schema import SCHEMA_VERSION
from barsi.api.http import app
from barsi.config import settings
from barsi.infra.security import create_session_token
from barsi.services.monitoramento_service import MonitoramentoService
from barsi.services.saude_caixa import coletar_saude_caixa, registrar_scan_alertas


def _client_autenticado():
    client = TestClient(app)
    token = create_session_token(
        user_id=1, username="saude", role="investidor",
        secret_key=settings.secret_key)
    client.cookies.set("barsi_session", token)
    return client


def test_saude_caixa_exige_autenticacao():
    res = TestClient(app).get("/api/saude-caixa")
    assert res.status_code == 401


def test_saude_caixa_autenticado_sem_vazar_caminho_host_ou_segredo():
    client = _client_autenticado()
    # Garante tabelas no banco isolado do teste.
    BudgetRepository(settings.sqlite_db_path)
    res = client.get("/api/saude-caixa")
    assert res.status_code == 200
    corpo = res.json()
    assert corpo["servico"]["status"] == "online"
    assert corpo["schema_version"] == SCHEMA_VERSION
    assert corpo["memoria"]["total_mb"] > 0
    assert corpo["memoria"]["disponivel_mb"] > 0
    assert corpo["disco"]["total_mb"] > 0
    assert corpo["disco"]["livre_mb"] >= 0
    assert "ultima_varredura" in corpo
    assert "idade_dias" in corpo["dados"]
    texto = res.text
    assert settings.sqlite_db_path not in texto
    assert "hostname" not in texto
    assert settings.secret_key not in texto


def test_coletar_idade_dos_dados_e_da_varredura(tmp_path):
    db = str(tmp_path / "saude.db")
    BudgetRepository(db)
    registrar_scan_alertas(db, alertas_ativos=2, novos=1)
    ontem = (datetime.now(timezone.utc) - timedelta(days=1)).date()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO price_history (ticker, data_pregao,"
            " preco_fechamento) VALUES (?, ?, ?)",
            ("PETR4", ontem.isoformat(), 40.0))
        conn.commit()
    saude = coletar_saude_caixa(db, time.time())
    assert saude["dados"]["ultimo_pregao"] == ontem.isoformat()
    assert saude["dados"]["idade_dias"] == 1
    assert saude["ultima_varredura"]["em"] is not None
    assert saude["ultima_varredura"]["idade_horas"] < 1
    assert "Varredura de alertas ainda sem registro" not in saude["alertas"]


def test_varredura_registra_carimbo_de_sucesso(tmp_path):
    db = str(tmp_path / "scan.db")
    repo = BudgetRepository(db)
    antes = coletar_saude_caixa(db, time.time())
    assert antes["ultima_varredura"]["em"] is None
    resultado = MonitoramentoService(repo).varrer()
    assert "alertas_ativos" in resultado
    depois = coletar_saude_caixa(db, time.time())
    assert depois["ultima_varredura"]["em"] is not None


def test_card_saude_na_home():
    home = _client_autenticado().get("/")
    assert home.status_code == 200
    assert "Saúde da caixa" in home.text
    assert "/api/saude-caixa" in home.text
    assert "saude-disco" in home.text
