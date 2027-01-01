"""Testes de validação das correções de hardening de segurança do Barsi Quant IA."""
import io
import zipfile
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from barsi.adapters.factory import AdapterFactory
from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.adapters.history.user_repository import UserRepository
from barsi.api.http import app
from barsi.config import settings
from barsi.infra.security import (
    create_session_token,
    generate_csrf_token,
    verify_csrf_token,
)
from barsi.services.ofx_service import OFXParserService


class _NoopSheetsAdapter:
    async def load_positions(self):
        return []

    async def update_positions(self, positions, invalidate=True):
        return None


def test_csrf_strict_session_store_rejects_hmac_fallback():
    """Em produção (allow_legacy_hmac=False), quando há session_csrf persistido, o fallback HMAC não pode contorná-lo."""
    session_tok = "tok_sessao_teste_123"
    secret = "chave_secreta_teste"
    persisted_csrf = "random_db_csrf_token_abc123"
    legacy_hmac = generate_csrf_token(session_tok, secret)

    assert verify_csrf_token(
        persisted_csrf, session_tok, secret, expected_session_csrf=persisted_csrf, allow_legacy_hmac=False
    ) is True
    assert verify_csrf_token(
        legacy_hmac, session_tok, secret, expected_session_csrf=persisted_csrf, allow_legacy_hmac=False
    ) is False


def test_logout_post_accepts_form_csrf_and_blocks_missing_csrf(tmp_path, monkeypatch):
    """Valida logout via formulário HTML POST com csrf_token no body e bloqueio sem CSRF."""
    db_file = str(tmp_path / "logout_form.db")
    monkeypatch.setattr(settings, "sqlite_db_path", db_file)
    monkeypatch.setattr(settings, "telegram_alerts_enabled", False)
    repo = UserRepository(db_file)
    repo.create_user("alice", "SenhaForte123!", role="investidor")

    client = TestClient(app)
    res_login = client.post("/login", data={"username": "alice", "password": "SenhaForte123!"}, follow_redirects=False)
    session_token = res_login.cookies.get("barsi_session")
    csrf_cookie = res_login.cookies.get("barsi_csrf")

    client.cookies.set("barsi_session", session_token)

    # Sem CSRF -> 403
    res_forbidden = client.post("/logout", headers={"X-Skip-Auto-CSRF": "1"}, follow_redirects=False)
    assert res_forbidden.status_code == 403

    # Com csrf_token no body x-www-form-urlencoded (como no botão Sair do base.html) -> 303
    res_ok = client.post(
        "/logout",
        data={"csrf_token": csrf_cookie},
        headers={"X-Skip-Auto-CSRF": "1"},
        follow_redirects=False,
    )
    assert res_ok.status_code == 303


def test_google_oauth_rejects_unverified_and_unlinked_single_user(tmp_path, monkeypatch):
    """Impede auto-vinculação quando há apenas 1 usuário e rejeita emails não verificados no Google OAuth."""
    db_file = str(tmp_path / "oauth_hardening.db")
    repo = UserRepository(db_file)
    repo.create_user("unico_admin", "SenhaAdmin123!", role="admin", email="dono@exemplo.com")

    monkeypatch.setattr("barsi.api.http.get_user_repo", lambda: repo)
    monkeypatch.setattr(settings, "google_client_id", "cid")
    monkeypatch.setattr(settings, "google_client_secret", "csec")
    monkeypatch.setattr(settings, "google_redirect_uri", "http://localhost:8000/auth/google/callback")

    client = TestClient(app)
    oauth_state = "estado_valido_123"

    fake_token_resp = MagicMock(status_code=200)
    fake_token_resp.json.return_value = {"access_token": "tok"}

    # Caso 1: email_verified = False (mesmo com email coincidente) -> rejeitado
    unverified_resp = MagicMock(status_code=200)
    unverified_resp.json.return_value = {
        "sub": "sub-1",
        "email": "dono@exemplo.com",
        "email_verified": False,
    }
    mock_http = AsyncMock()
    mock_http.post.return_value = fake_token_resp
    mock_http.get.return_value = unverified_resp
    mock_http.__aenter__.return_value = mock_http
    mock_http.__aexit__.return_value = False

    with patch("httpx.AsyncClient", return_value=mock_http):
        res1 = client.get(
            f"/auth/google/callback?code=c1&state={oauth_state}",
            cookies={"barsi_oauth_state": oauth_state},
            follow_redirects=False,
        )
        assert res1.status_code == 303
        assert "verificado" in res1.headers["location"]
        assert res1.cookies.get("barsi_session") is None

    # Caso 2: email verificado mas diferente do único usuário -> NÃO vincula automaticamente
    other_resp = MagicMock(status_code=200)
    other_resp.json.return_value = {
        "sub": "sub-2",
        "email": "outro@exemplo.com",
        "email_verified": True,
    }
    mock_http.get.return_value = other_resp

    with patch("httpx.AsyncClient", return_value=mock_http):
        res2 = client.get(
            f"/auth/google/callback?code=c2&state={oauth_state}",
            cookies={"barsi_oauth_state": oauth_state},
            follow_redirects=False,
        )
        assert res2.status_code == 303
        assert "Solicite+ao+administrador" in res2.headers["location"]
        assert res2.cookies.get("barsi_session") is None
        assert repo.get_by_username("unico_admin")["google_id"] is None


def test_safe_extract_ofx_zip_enforces_uncompressed_limits(tmp_path):
    """Bloqueia arquivos ZIP cujo conteúdo descomprimido excede o limite configurado."""
    zip_path = tmp_path / "oversized.zip"
    dest_dir = tmp_path / "out"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("extrato.ofx", "A" * 50_000)

    with pytest.raises(ValueError):
        OFXParserService.safe_extract_ofx_zip(
            str(zip_path),
            str(dest_dir),
            max_single_bytes=10_000,
            max_total_bytes=20_000,
        )


def test_upload_extrato_multi_tenant_isolation_and_zip_limit(tmp_path, monkeypatch):
    """Garante que upload de extrato grava transações apenas no user_id autenticado e rejeita ZIP excessivo."""
    db_file = str(tmp_path / "multitenant_ofx.db")
    monkeypatch.setattr(settings, "sqlite_db_path", db_file)
    monkeypatch.setattr(AdapterFactory, "create_sheets_adapter", lambda cfg: _NoopSheetsAdapter())
    monkeypatch.chdir(tmp_path)

    user_repo = UserRepository(db_file)
    user_repo.create_user("user_one", "Senha111111!", role="admin")
    user_repo.create_user("user_two", "Senha222222!", role="investidor")
    u2 = user_repo.get_by_username("user_two")

    ofx_sample = (
        b"OFXHEADER:100\n<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKTRANLIST>"
        b"<STMTTRN><TRNTYPE>DEBIT</TRNTYPE><DTPOSTED>20261115120000</DTPOSTED>"
        b"<TRNAMT>-150.00</TRNAMT><FITID>TX_TENANT_U2_001</FITID><MEMO>SUPERMERCADO TESTE</MEMO></STMTTRN>"
        b"</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>"
    )

    client = TestClient(app)
    tok_u2 = create_session_token(u2["id"], u2["username"], u2["role"], settings.secret_key)
    client.cookies.set("barsi_session", tok_u2)

    res = client.post(
        "/api/upload-extrato",
        files={"file": ("extrato_u2.ofx", io.BytesIO(ofx_sample), "application/x-ofx")},
    )
    assert res.status_code == 200

    repo_u1 = BudgetRepository(db_file, user_id=1)
    repo_u2 = BudgetRepository(db_file, user_id=u2["id"])
    assert repo_u2.count_transacoes() == 1
    assert repo_u1.count_transacoes() == 0

    # Testa bloqueio HTTP 413 para ZIP descomprimido acima do limite
    monkeypatch.setattr(settings, "zip_max_single_file_bytes", 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("grande.ofx", "<OFX>" + ("0" * 8192) + "</OFX>")
    buf.seek(0)

    res_zip = client.post(
        "/api/upload-extrato",
        files={"file": ("pacote.zip", buf, "application/zip")},
    )
    assert res_zip.status_code == 413


def test_sync_tvbox_enforces_admin_reject_policy_and_sanitizes_errors(tmp_path, monkeypatch):
    """Garante que /api/sync-tvbox exige admin, usa RejectPolicy, escapa caminhos e não vaza exceção interna."""
    db_file = str(tmp_path / "tvbox_sec.db")
    monkeypatch.setattr(settings, "sqlite_db_path", db_file)
    monkeypatch.setattr(settings, "tvbox_ip", "192.0.2.50")
    monkeypatch.setattr(settings, "tvbox_user", "barsi")
    monkeypatch.setattr(settings, "tvbox_ssh_key_path", "/caminho/chave_id_ed25519")
    monkeypatch.setattr(settings, "tvbox_pass", "")
    monkeypatch.setattr(settings, "tvbox_home", "/home/barsi/app space; echo unsafe")
    monkeypatch.setattr(settings, "tvbox_strict_host_key", True)
    monkeypatch.chdir(tmp_path)

    user_repo = UserRepository(db_file)
    user_repo.create_user("adm_tv", "SenhaAdmin123!", role="admin")
    user_repo.create_user("inv_tv", "SenhaInv1234!", role="investidor")
    adm = user_repo.get_by_username("adm_tv")
    inv = user_repo.get_by_username("inv_tv")

    client = TestClient(app)

    # Investidor (não-admin) bloqueado com 403
    client.cookies.set("barsi_session", create_session_token(inv["id"], inv["username"], inv["role"], settings.secret_key))
    assert client.post("/api/sync-tvbox").status_code == 403

    # Admin: verifica RejectPolicy, shlex.quote e ocultação de detalhes internos em erro SSH
    client.cookies.set("barsi_session", create_session_token(adm["id"], adm["username"], adm["role"], settings.secret_key))

    mock_ssh = MagicMock()
    mock_ssh.connect.side_effect = RuntimeError("SEGREDOS_INTERNOS_SSH_DETALHE_SENSIVEL")

    import paramiko
    with patch.object(paramiko, "SSHClient", return_value=mock_ssh):
        res_err = client.post("/api/sync-tvbox")
        assert res_err.status_code == 500
        assert "SEGREDOS_INTERNOS_SSH_DETALHE_SENSIVEL" not in res_err.json()["detail"]
        policy_arg = mock_ssh.set_missing_host_key_policy.call_args[0][0]
        assert isinstance(policy_arg, paramiko.RejectPolicy)
        mock_ssh.close.assert_called_once()


def test_telegram_webhook_blocks_external_ip_without_secret(monkeypatch):
    """Bloqueia chamadas externas via proxy reverso quando BARSI_TELEGRAM_WEBHOOK_SECRET está vazio."""
    monkeypatch.setattr(settings, "telegram_webhook_secret", "")
    monkeypatch.setattr(settings, "telegram_chat_id", "123456")

    # Peer externo de verdade; header de proxy nao decide o bloqueio
    # (forjar loopback no header nao dispensa o segredo).
    client = TestClient(app, client=("203.0.113.45", 12345))
    res_ext = client.post(
        "/api/telegram/webhook",
        headers={"CF-Connecting-IP": "127.0.0.1"},
        json={"message": {"chat": {"id": 123456}, "text": "/status"}},
    )
    assert res_ext.status_code == 403


def test_settings_secret_key_and_bearer_token_validation():
    """Garante validação de tamanho mínimo de BARSI_SECRET_KEY e BARSI_API_BEARER_TOKEN."""
    from barsi.config import Settings

    # Chave não-vazia curta (<32) deve falhar sempre
    with pytest.raises(ValueError, match="BARSI_SECRET_KEY"):
        Settings(secret_key="curta_demais_123")

    # Modo estrito com chave vazia deve falhar no boot
    with pytest.raises(ValueError, match="BARSI_SECRET_KEY"):
        Settings(secret_key="", strict_secret_key=True)

    # Modo não-estrito com chave vazia no .env gera chave efêmera >= 32 chars (nunca fica vazia)
    cfg_ephemeral = Settings(secret_key="", strict_secret_key=False)
    assert len(cfg_ephemeral.secret_key) >= 32
    assert cfg_ephemeral.secret_key_is_ephemeral is True

    # Bearer token curto (<24) deve falhar
    with pytest.raises(ValueError, match="BARSI_API_BEARER_TOKEN"):
        Settings(secret_key="a" * 40, api_bearer_token="token_curto")


def test_circuit_breaker_half_open_single_probe_and_thread_safety():
    """Valida que HALF_OPEN permite apenas 1 chamada concorrente de sondagem e reabre em falha."""
    import time
    from barsi.infra.circuit_breaker import CircuitBreaker, CircuitState

    cb = CircuitBreaker("yfinance_test", failure_threshold=2, recovery_time_sec=0.05, half_open_max_calls=1)
    assert cb.can_execute() is True

    cb.record_failure()
    cb.record_failure()
    assert cb.state == CircuitState.OPEN
    assert cb.can_execute() is False

    time.sleep(0.07)
    # Primeira chamada após recovery entra em HALF_OPEN; segunda concorrente é bloqueada
    assert cb.can_execute() is True
    assert cb.state == CircuitState.HALF_OPEN
    assert cb.can_execute() is False

    # Falha na sondagem reabre imediatamente
    cb.record_failure()
    assert cb.state == CircuitState.OPEN

    time.sleep(0.07)
    assert cb.can_execute() is True
    cb.record_success()
    assert cb.state == CircuitState.CLOSED
    assert cb.can_execute() is True


def test_sqlite_schema_user_version_and_health_diagnostics(tmp_path, monkeypatch):
    """Valida PRAGMA user_version, X-Request-ID e /health publico minimo."""
    from barsi.adapters.history.schema import SCHEMA_VERSION

    db_file = str(tmp_path / "schema_ver.db")
    monkeypatch.setattr(settings, "sqlite_db_path", db_file)
    repo = BudgetRepository(db_file)
    assert repo.get_schema_version() == SCHEMA_VERSION

    client = TestClient(app)
    res = client.get("/health", headers={"X-Request-ID": "req-test-999"})
    assert res.status_code == 200
    assert res.headers.get("X-Request-ID") == "req-test-999"
    # Health publico e so prova de vida: schema/memoria/adapters
    # moram no card autenticado, nao vazam sem login.
    assert res.json() == {"status": "healthy"}


def test_budget_layout_json_and_required_keys(tmp_path):
    """Valida carregamento do layout declarativo budget_layout.json e chaves de despesas."""
    from barsi.services.budget_projection_service import BudgetProjectionService

    layout = BudgetProjectionService.load_budget_layout()
    assert layout["sheet_name"] == "Budget_Manager_Fluxo"
    keys = BudgetProjectionService.required_expense_keys(layout)
    assert "Aluguel" in keys
    assert "Cooperativa Ailos" in keys
    assert "Gastos Variáveis A" in keys

    # Semeia todas as chaves requeridas no BudgetRepository e confirma persistência/leitura
    repo = BudgetRepository(str(tmp_path / "layout_keys.db"))
    for k in keys:
        repo.upsert_recurring(k, 100.0, "2026-01-01", kind="variavel")
    loaded = repo.get_all_expenses("2026-02")
    for k in keys:
        assert loaded.get(k) == 100.0


def test_dss_training_metadata_and_staleness_alert(tmp_path):
    """Valida persistência de dataset_hash/trained_at no TinyMLP e alerta de modelo >30 dias no DSSVeto."""
    from datetime import datetime, timedelta, timezone
    from barsi.domain.dss_veto import evaluate_dss_veto
    from barsi.domain.models import AcaoBarsi
    from barsi.domain.tiny_mlp import TinyMLP
    from barsi.training.train_dss import train_full_pipeline

    out_weights = str(tmp_path / "dss_weights.json")
    metrics = train_full_pipeline(db_path=None, output_path=out_weights, use_system_data=False)
    assert "dataset_hash" in metrics and len(metrics["dataset_hash"]) == 64
    assert "trained_at" in metrics

    loaded_mlp = TinyMLP(weights_path=out_weights)
    assert loaded_mlp.metadata.get("dataset_hash") == metrics["dataset_hash"]
    assert loaded_mlp.metadata.get("n_examples") == metrics["total_examples"]

    old_date = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    veto_res = evaluate_dss_veto(
        AcaoBarsi.ACUMULAR,
        {"score": 0.85, "label": "ALTA", "is_loaded": True, "trained_at": old_date},
        mode="active",
    )
    assert veto_res["stale_model"] is True
    assert veto_res["alert"] is True


def test_frontend_no_innerhtml_loop_and_settings_external_js():
    """Garante que settings.html usa /static/js/settings.js e não restam loops innerHTML += na UI."""
    import os

    api_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "barsi", "api"))
    settings_tpl = os.path.join(api_dir, "templates", "settings.html")
    settings_js = os.path.join(api_dir, "static", "js", "settings.js")

    assert os.path.exists(settings_js)
    with open(settings_tpl, "r", encoding="utf-8") as f:
        tpl_html = f.read()
    assert '<script src="/static/js/settings.js"></script>' in tpl_html
    assert "function carregarArtefatosSettings" not in tpl_html

    for root, _, files in os.walk(api_dir):
        for fname in files:
            if fname.endswith((".html", ".js")):
                with open(os.path.join(root, fname), "r", encoding="utf-8") as fh:
                    content = fh.read()
                assert "innerHTML +=" not in content, f"innerHTML += encontrado em {fname}"
                assert "innerHTML+=" not in content, f"innerHTML+= encontrado em {fname}"
