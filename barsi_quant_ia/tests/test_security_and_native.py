"""Testes de seguranca (WebSocket, multi-tenancy, bounds/DoS) e motor nativo Rust."""
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from barsi.api.http import app
from barsi.api.common import get_user_repo
from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.config import settings
from barsi.domain import native_core, quant_risco, market_maker
from barsi.domain.models import Position
from barsi.infra.security import create_session_token, decode_session_token


def test_ws_rejects_revoked_token():
    """WebSocket /ws/live rejeita token com JTI revogado."""
    token = create_session_token(
        user_id=1, username="admin_ws", role="admin",
        secret_key=settings.secret_key, session_version=1,
    )
    data = decode_session_token(token, settings.secret_key)
    get_user_repo().revoke_session(data["jti"], user_id=1, expires_at=data["exp"])

    client = TestClient(app)
    client.cookies.set("barsi_session", token)
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/live"):
            pass
    assert exc.value.code == 4401


def test_analytics_respects_uid_multitenancy():
    """Usuario com uid=2 nao acessa posicoes do uid=1 em /api/alocacao."""
    repo1 = BudgetRepository(settings.sqlite_db_path, user_id=1)
    repo1.save_positions([
        Position(ticker="BBAS3", row_index=1, setor="BANCOS",
                 qtd_antes=100, preco_atual=25.0, div_proj=2.5,
                 margem_seguranca=30.0)
    ])

    client = TestClient(app)
    token_u2 = create_session_token(
        user_id=2, username="user2", role="investidor",
        secret_key=settings.secret_key,
    )
    client.cookies.set("barsi_session", token_u2)
    resp = client.get("/api/alocacao?orcamento=1000")
    assert resp.status_code == 200
    assert resp.json()["patrimonio"] == 0.0


def test_quant_endpoints_bounds_and_notif_payload_limit(monkeypatch):
    """Previne DoS por parametros extremos e payload gigante em /api/notificacoes."""
    client = TestClient(app)
    token = create_session_token(
        user_id=1, username="admin_q", role="admin",
        secret_key=settings.secret_key,
    )
    client.cookies.set("barsi_session", token)

    # Anos fora do limite [1, 60] -> HTTP 422
    assert client.get("/api/quant/projecao?anos=10000").status_code == 422
    assert client.get("/api/quant/market-maker?vol_implicita=50.0").status_code == 422

    # Payload > 16 KB em /api/notificacoes -> HTTP 413
    monkeypatch.setenv("BARSI_NOTIF_TOKEN", "segredo-notif-teste")
    resp_big = client.post(
        "/api/notificacoes",
        headers={"X-Notif-Token": "segredo-notif-teste"},
        content=b"x" * (17 * 1024),
    )
    assert resp_big.status_code == 413

    # Token errado -> HTTP 401
    resp_bad = client.post(
        "/api/notificacoes",
        headers={"X-Notif-Token": "errado"},
        json={"app": "nubank", "titulo": "t", "texto": "x"},
    )
    assert resp_bad.status_code == 401


def test_native_rust_quant_engines_and_python_fallback(monkeypatch):
    """Valida motor Rust compilado (se presente) e fallback Python puro."""
    precos_a = [20.0 + (i % 7) * 0.4 + i * 0.05 for i in range(60)]
    precos_b = [30.0 + ((i + 3) % 5) * 0.5 + i * 0.03 for i in range(60)]
    series = {"BBAS3": precos_a, "TAEE11": precos_b}

    # 1. Caminho nativo (Rust)
    monkeypatch.setenv("BARSI_NATIVE", "1")
    native_core._tried = False
    native_core._lib = None
    mc_nat = quant_risco.monte_carlo(10_000.0, 500.0, 24, 0.12, 0.18, simulacoes=1000)
    fe_nat = quant_risco.fronteira_eficiente(series, simulacoes=500)
    mm_nat = market_maker.simular(vol_implicita=0.20, vol_realizada=0.16, simulacoes=500)

    # 2. Caminho Python puro (BARSI_NATIVE=0)
    monkeypatch.setenv("BARSI_NATIVE", "0")
    native_core._tried = False
    native_core._lib = None
    mc_py = quant_risco.monte_carlo(10_000.0, 500.0, 24, 0.12, 0.18, simulacoes=1000)
    fe_py = quant_risco.fronteira_eficiente(series, simulacoes=500)
    mm_py = market_maker.simular(vol_implicita=0.20, vol_realizada=0.16, simulacoes=500)

    for res in (mc_nat, mc_py):
        assert res["p10"] < res["p50"] < res["p90"]
    for res in (fe_nat, fe_py):
        assert "maior_sharpe" in res and "menor_volatilidade" in res
        assert res["maior_sharpe"]["sharpe"] >= res["menor_volatilidade"]["sharpe"] - 1e-6
    for res in (mm_nat, mm_py):
        assert res["preco_justo"] == pytest.approx(mm_py["preco_justo"], abs=0.02)
        assert res["lucro_medio"] > 0.0


def test_native_iforest_parity_with_python(monkeypatch, tmp_path):
    """Valida paridade exata (< 1e-12) entre Isolation Forest Rust zero-copy e Python."""
    import numpy as np
    from barsi.domain.anomaly_detector import AnomalyDetector

    npz_path = str(tmp_path / "iforest_test.npz")
    np.savez(
        npz_path,
        children_left=np.array([[1, -1, -1, -1, -1], [1, 3, -1, -1, -1]], dtype=np.int32),
        children_right=np.array([[2, -1, -1, -1, -1], [2, 4, -1, -1, -1]], dtype=np.int32),
        feature=np.array([[0, -2, -2, -2, -2], [0, 1, -2, -2, -2]], dtype=np.int32),
        threshold=np.array([[5.0, 0.0, 0.0, 0.0, 0.0], [3.0, 0.5, 0.0, 0.0, 0.0]], dtype=np.float32),
        n_node_samples=np.array([[100, 90, 10, 0, 0], [100, 60, 40, 35, 25]], dtype=np.int32),
        max_samples=np.float64(100.0),
    )
    det = AnomalyDetector(model_path=npz_path)
    feats = np.array([6.0, 0.8, 0.5, 0.0, 1.0, 0.0, 0.0], dtype=np.float32)

    monkeypatch.setenv("BARSI_NATIVE", "1")
    native_core._tried = False
    native_core._lib = None
    score_nat = det.score_features(feats)

    monkeypatch.setenv("BARSI_NATIVE", "0")
    native_core._tried = False
    native_core._lib = None
    score_py = det.score_features(feats)

    assert score_nat == pytest.approx(score_py, abs=1e-12)
