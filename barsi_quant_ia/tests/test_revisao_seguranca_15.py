"""Revisao de seguranca periodica (roadmap 1.5): regressao por achado.

Achados reproduzidos em ambiente isolado antes da correcao:
- segredo TOTP enviado a servico externo de QR;
- dado do usuario 1 vazando para outro autenticado (carteira,
  dividendos, replica inteira) e escrita de leitor;
- token legado sem versao de sessao valendo para usuario inexistente
  e papel velho apos rebaixamento;
- XSS armazenado em artefato/empresa e onclick com esc();
- UUID/chave natural da fila offline sem dono;
- PDF de anuncio sem trava de host (SSRF) e planilha zip-bomb.
"""
import gzip
import io
import sqlite3
import zipfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.adapters.history.user_repository import UserRepository
from barsi.api.http import app
from barsi.config import settings
from barsi.infra.security import create_session_token

RAIZ = Path(__file__).resolve().parents[2]


def _usuarios():
    users = UserRepository(settings.sqlite_db_path)
    users.create_user("dono", "senha-dono-123", role="admin")        # 1
    users.create_user("outro", "senha-outro-123", role="investidor")  # 2
    users.create_user("leitor1", "senha-leitor-123", role="leitor")   # 3
    repo1 = BudgetRepository(settings.sqlite_db_path, user_id=1)
    with sqlite3.connect(settings.sqlite_db_path) as conn:
        conn.execute(
            "INSERT INTO positions (ticker, empresa, setor, qtd_antes,"
            " qtd_aporte, preco_atual, div_proj, preco_teto,"
            " margem_seguranca, custo_medio, user_id) VALUES"
            " ('EXEMPLO3', 'Empresa Exemplo', 'Energia', 10, 0, 20.0,"
            " 2.0, 33.0, 39.0, 18.0, 1)")
        conn.commit()
    repo1.record_dividend_received("EXEMPLO3", "2026-01-10", 111.0)
    return users, repo1


def _client(uid, role, sv=1):
    client = TestClient(app)
    token = create_session_token(
        uid, f"u{uid}", role, settings.secret_key, session_version=sv)
    client.cookies.set("barsi_session", token)
    client.get("/api/user/profile")  # emite o CSRF da sessao
    return client


def test_totp_setup_nao_manda_segredo_para_terceiro():
    _usuarios()
    dono = _client(1, "admin")
    resp = dono.post("/api/auth/2fa/setup")
    assert resp.status_code == 200
    corpo = resp.json()
    assert "qr_code_url" not in corpo
    assert "qrserver" not in str(corpo)
    for caminho in (
            "barsi_quant_ia/src/barsi/api/routers/auth.py",
            "barsi_quant_ia/src/barsi/api/static/js/settings.js",
            "barsi_quant_ia/src/barsi/api/static/service-worker.js"):
        assert "qrserver" not in (RAIZ / caminho).read_text(
            encoding="utf-8")


def test_outro_usuario_nao_le_carteira_nem_dividendos_do_dono():
    _usuarios()
    outro = _client(2, "investidor")
    tickers = [p["ticker"] for p in outro.get("/api/carteira").json()]
    assert "EXEMPLO3" not in tickers
    assert outro.get("/api/dividends").json()["total"] == 0
    dono = _client(1, "admin")
    assert [p["ticker"] for p in dono.get("/api/carteira").json()] == [
        "EXEMPLO3"]
    assert dono.get("/api/dividends").json()["total"] == 111.0


def test_replica_so_carrega_dado_do_dono():
    _usuarios()
    leitor = _client(3, "leitor")
    resp = leitor.get("/api/sync/replica")
    assert resp.status_code == 200
    bruto = gzip.decompress(resp.content)
    caminho = Path(settings.sqlite_db_path).parent / "replica-teste.db"
    caminho.write_bytes(bruto)
    with sqlite3.connect(caminho) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM positions").fetchone()[0] == 0
        assert conn.execute(
            "SELECT id FROM usuarios").fetchall() == [(3,)]
        assert conn.execute(
            "SELECT COUNT(*) FROM dividends_received").fetchone()[0] == 0


def test_leitor_nao_escreve_sync_alertas_nem_wrapped():
    _usuarios()
    leitor = _client(3, "leitor")
    assert leitor.post("/api/sync/caixa", json={
        "valor": 999, "data": "2026-01-01"}).status_code == 403
    assert leitor.post("/api/sync/aporte", json={
        "valor": 10}).status_code == 403
    assert leitor.post("/api/sync/eventos", json={"eventos": []}
                       ).status_code == 403
    assert leitor.post("/api/alertas/scan").status_code == 403
    assert leitor.post("/api/wrapped/2026/telegram").status_code == 403
    assert leitor.get(
        "/api/cotahist/EXEMPLO3?garantir=true").status_code == 403


def test_token_legado_sem_sv_nao_vale_para_inexistente_nem_papel_velho():
    users, _ = _usuarios()
    fantasma = TestClient(app)
    fantasma.cookies.set("barsi_session", create_session_token(
        999, "fantasma", "admin", settings.secret_key))  # sem sv
    assert fantasma.get("/api/user/profile").status_code == 401
    assert fantasma.get("/api/admin/users").status_code == 401
    # Papel vem do banco: token dizendo admin de quem e leitor nao vale.
    rebaixado = _client(3, "admin")
    assert rebaixado.get("/api/user/profile").json()["role"] == "leitor"
    assert rebaixado.get("/api/admin/users").status_code == 403
    # Troca de senha sobe a versao e derruba token legado (sv ausente=1).
    users.update_password(1, "nova-senha-123")
    legado = TestClient(app)
    legado.cookies.set("barsi_session", create_session_token(
        1, "dono", "admin", settings.secret_key))
    assert legado.get("/api/user/profile").status_code == 401


def test_fila_offline_uuid_e_chave_natural_por_usuario():
    _usuarios()
    evento = {"eventos": [{
        "uuid": "22222222-2222-4222-8222-222222222222",
        "tipo": "provento_recebido",
        "payload": {"ticker": "EXEMPLO3", "valor_total": 50,
                    "data_pagamento": "2026-02-01"}}]}
    dono = _client(1, "admin")
    outro = _client(2, "investidor")
    assert dono.post("/api/sync/eventos", json=evento).json(
    )["resultados"][0]["status"] == "aplicado"
    # Mesmo UUID de outro usuario nao e duplicado do primeiro.
    assert outro.post("/api/sync/eventos", json=evento).json(
    )["resultados"][0]["status"] == "aplicado"
    assert outro.get("/api/dividends").json()["total"] == 50.0


def test_artefato_e_alerta_isolados_por_usuario():
    _, repo1 = _usuarios()
    repo2 = BudgetRepository(settings.sqlite_db_path, user_id=2)
    art = repo1.create_custom_artifact(
        name="artefato-dono", chart_type="bar", data_source="positions",
        fields=["ticker", "qtd_antes"])
    assert repo2.list_custom_artifacts() == []
    assert repo2.get_custom_artifact(art) is None
    assert repo2.delete_custom_artifact(art) is False
    dados = repo2.get_custom_artifact_data(
        repo2.create_custom_artifact(
            name="artefato-outro", chart_type="bar",
            data_source="positions", fields=["ticker", "qtd_antes"]))
    assert dados["rows"] == []
    repo1.record_thesis_alert("EXEMPLO3", "tese", "alta", "titulo",
                              "detalhe")
    assert repo2.list_thesis_alerts() == []
    assert len(repo1.list_thesis_alerts()) == 1


def test_snapshot_mesmo_dia_nao_sobrescreve_outro_usuario():
    _, repo1 = _usuarios()
    repo2 = BudgetRepository(settings.sqlite_db_path, user_id=2)
    repo1.save_portfolio_snapshot("2026-01-31", 1000.0, 10)
    repo2.save_portfolio_snapshot("2026-01-31", 2000.0, 20)
    assert repo1.get_portfolio_snapshots()[0]["patrimonio_total"] == 1000.0
    assert repo2.get_portfolio_snapshots()[0]["patrimonio_total"] == 2000.0


def test_xss_armazenado_escapado_nas_telas():
    arquivos = {
        "barsi_quant_ia/src/barsi/api/static/js/common.js":
            ["${esc(msg)}"],
        "barsi_quant_ia/src/barsi/api/static/js/analytics.js":
            ["${esc(art.name)}",
             "data-on-click=\"excluirArtefato\" "
             "data-on-click-args='[${Number(art.id)}]'"],
        "barsi_quant_ia/src/barsi/api/templates/home.html":
            ["${esc(art.name)}"],
        "barsi_quant_ia/src/barsi/api/templates/aportes.html":
            ["${esc(o.empresa)}", "${esc(s.motivo)}"],
        "barsi_quant_ia/src/barsi/api/templates/wrapped.html":
            ["${esc(r.empresa", "${esc(b.titulo)}"],
    }
    for caminho, trechos in arquivos.items():
        texto = (RAIZ / caminho).read_text(encoding="utf-8")
        for trecho in trechos:
            assert trecho in texto, caminho
    # Handler inline com string escapada quebra via entidade HTML:
    # proibido (delegacao data-on-* com id numerico no lugar).
    for js in (RAIZ / "barsi_quant_ia/src/barsi/api/static/js").glob("*.js"):
        assert "onclick=" not in js.read_text(encoding="utf-8") or \
            "'${esc(" not in js.read_text(encoding="utf-8"), js.name


def test_pdf_anuncio_so_host_oficial():
    from barsi.services.anuncios_oficiais import (
        _url_pdf_oficial, baixar_texto_pdf)
    assert _url_pdf_oficial("https://www.rad.cvm.gov.br/ENETWEB/x.pdf")
    assert _url_pdf_oficial("https://sistemaswebb3-listados.b3.com.br/x")
    assert not _url_pdf_oficial("http://www.rad.cvm.gov.br/x.pdf")
    assert not _url_pdf_oficial("https://rad.cvm.gov.br.evil.example/x")
    assert not _url_pdf_oficial("https://127.0.0.1/admin")
    with pytest.raises(ValueError):
        baixar_texto_pdf("https://127.0.0.1/admin")


def test_planilha_custodia_zip_bomb_recusada():
    from barsi.services.b3_custodia_service import B3CustodiaService
    repo = BudgetRepository(settings.sqlite_db_path, user_id=1)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", b"0" * (60 * 1024 * 1024))
    with pytest.raises(ValueError):
        B3CustodiaService(repo).parse_b3_excel(buf.getvalue())


def test_headers_e_cache_de_api():
    _usuarios()
    dono = _client(1, "admin")
    resp = dono.get("/api/carteira")
    assert resp.headers.get("cache-control") == "no-store"
    csp = resp.headers.get("content-security-policy", "")
    assert "img-src 'self' data:;" in csp
    assert "https:" not in csp.split("img-src")[1].split(";")[0]


def test_android_sem_backup():
    manifesto = (RAIZ / "android-app/app/src/main/AndroidManifest.xml"
                 ).read_text(encoding="utf-8")
    assert 'android:allowBackup="false"' in manifesto
