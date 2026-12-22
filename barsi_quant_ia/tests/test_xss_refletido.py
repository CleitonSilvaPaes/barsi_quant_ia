"""XSS refletido: parametro error nunca entra cru no HTML/JS das paginas."""
import pytest
from fastapi.testclient import TestClient

from barsi.api.http import app
from barsi.config import settings
from barsi.infra.security import create_session_token

PAYLOAD = "<script>alert(1)</script>"


@pytest.fixture
def client():
    return TestClient(app)


def test_login_escapa_error_refletido(client):
    resp = client.get("/login", params={"error": PAYLOAD})
    assert resp.status_code == 200
    assert PAYLOAD not in resp.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp.text


def test_login_mostra_erro_legitimo(client):
    resp = client.get("/login", params={"error": "Usuário ou senha incorretos"})
    assert resp.status_code == 200
    assert "Usuário ou senha incorretos" in resp.text


def test_home_toast_nao_fecha_script(client):
    token = create_session_token(1, "admin", "admin", settings.secret_key)
    client.cookies.set("barsi_session", token)
    resp = client.get("/", params={"error": "</script>" + PAYLOAD})
    assert resp.status_code == 200
    assert PAYLOAD not in resp.text
    assert "\\u003c/script\\u003e" in resp.text
