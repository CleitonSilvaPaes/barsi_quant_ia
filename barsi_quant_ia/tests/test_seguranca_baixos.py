"""Itens baixos da revisao de seguranca: CSP com nonce, sessao
deslizante de 24h com teto absoluto de 7 dias e /health minimo.
"""
import re
import time

from fastapi.testclient import TestClient

from barsi.api.http import app
from barsi.config import settings
from barsi.infra.security import (
    SESSION_ABSOLUTE_SEC,
    SESSION_TTL_SEC,
    create_session_token,
    decode_session_token,
)


def _nonce_do_csp(resp):
    csp = resp.headers.get("Content-Security-Policy", "")
    m = re.search(r"script-src-elem 'self' 'nonce-([^']+)'", csp)
    return csp, (m.group(1) if m else None)


def test_csp_script_inline_so_com_nonce():
    client = TestClient(app)
    resp = client.get("/login")
    assert resp.status_code == 200
    csp, nonce = _nonce_do_csp(resp)
    assert nonce, csp
    # Sem unsafe-inline liberando elemento script/style.
    assert "script-src 'self' 'unsafe-inline'" not in csp
    assert "style-src 'self' 'unsafe-inline'" not in csp
    assert f"style-src-elem 'self' 'nonce-{nonce}'" in csp
    # Atributo inline nao passa: handler e delegacao, estilo e classe.
    assert "script-src-attr 'none'" in csp
    assert "style-src-attr 'none'" in csp
    assert "unsafe-inline" not in csp
    # O nonce do header e o mesmo das tags do template proprio.
    assert f'<style nonce="{nonce}">' in resp.text
    assert "{{CSP_NONCE}}" not in resp.text


def test_csp_nonce_muda_a_cada_resposta():
    client = TestClient(app)
    _, n1 = _nonce_do_csp(client.get("/login"))
    _, n2 = _nonce_do_csp(client.get("/login"))
    assert n1 and n2 and n1 != n2


def test_health_publico_minimo():
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "healthy"}


def test_sessao_padrao_24h_com_teto_absoluto():
    token = create_session_token(1, "investidor", "admin", settings.secret_key)
    dados = decode_session_token(token, settings.secret_key)
    assert dados is not None
    assert dados["exp"] - dados["iat"] <= SESSION_TTL_SEC
    assert dados["auth_time"] == dados["iat"]


def test_sessao_renovada_nao_passa_do_teto_absoluto():
    auth_antigo = int(time.time()) - SESSION_ABSOLUTE_SEC + 3600
    token = create_session_token(
        1, "investidor", "admin", settings.secret_key, auth_time=auth_antigo)
    dados = decode_session_token(token, settings.secret_key)
    assert dados is not None
    assert dados["exp"] <= auth_antigo + SESSION_ABSOLUTE_SEC
    # Passado o teto, nem token recem-emitido vale.
    vencido = create_session_token(
        1, "investidor", "admin", settings.secret_key,
        auth_time=int(time.time()) - SESSION_ABSOLUTE_SEC - 60)
    assert decode_session_token(vencido, settings.secret_key) is None


def test_middleware_renova_sessao_perto_de_expirar():
    client = TestClient(app)
    # Token com 1h de vida restante: dentro da janela de renovacao.
    token = create_session_token(
        1, "investidor", "admin", settings.secret_key, expires_in_sec=3600)
    client.cookies.set("barsi_session", token)
    resp = client.get("/login")
    cookies = resp.headers.get_list("set-cookie")
    renovado = [c for c in cookies if c.startswith("barsi_session=")]
    assert renovado, cookies
    assert f"Max-Age={SESSION_TTL_SEC}" in renovado[0]
    novo = renovado[0].split(";", 1)[0].split("=", 1)[1]
    dados = decode_session_token(novo, settings.secret_key)
    assert dados is not None
    assert dados["exp"] - time.time() > SESSION_TTL_SEC - 120
    # Mesmo jti: revogacao e CSRF da sessao seguem valendo.
    assert dados["jti"] == decode_session_token(
        token, settings.secret_key)["jti"]


def test_middleware_nao_renova_sessao_nova():
    client = TestClient(app)
    token = create_session_token(1, "investidor", "admin", settings.secret_key)
    client.cookies.set("barsi_session", token)
    resp = client.get("/login")
    cookies = resp.headers.get_list("set-cookie")
    assert not [c for c in cookies if c.startswith("barsi_session=")]
