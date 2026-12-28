"""Replica SQLite sincronizada: paridade, sanitizacao e versao."""
import gzip
import hashlib
import sqlite3

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.adapters.history.user_repository import UserRepository
from barsi.mobile_lite import (
    caminho_fila,
    confirmar_fila,
    listar_fila_pendente,
    registrar_fila_pendente,
)
from barsi.services.replica_sqlite import (
    gerar_replica,
    meta_replica,
    versao_replica,
)


def _banco_origem(tmp_path):
    db = str(tmp_path / "origem.db")
    usuarios = UserRepository(db)
    usuarios.create_user("investidor", "senha-de-teste", role="admin")
    repo = BudgetRepository(db, user_id=1)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO positions (ticker, empresa, setor, qtd_antes,"
            " qtd_aporte, preco_atual, div_proj, preco_teto,"
            " margem_seguranca, custo_medio, user_id)"
            " VALUES ('EXEMPLO3','Exemplo','Energia',10,0,20.0,2.0,"
            "33.0,39.0,18.0,1)")
        conn.execute(
            "UPDATE usuarios SET totp_secret='segredo-totp',"
            " totp_enabled=1, backup_codes_hash='hash-backup'")
        conn.commit()
    repo.registrar_saldo_caixa("2026-12-23", 1000.0, fonte="manual")
    return db


def test_replica_paridade_e_sanitizacao(tmp_path):
    db = _banco_origem(tmp_path)
    comprimido, meta = gerar_replica(db)
    assert meta["sha256"] == hashlib.sha256(comprimido).hexdigest()
    assert meta["tamanho_transferencia_bytes"] == len(comprimido)
    assert meta["tamanho_transferencia_bytes"] < meta["tamanho_db_bytes"]
    destino = tmp_path / "replica.db"
    destino.write_bytes(gzip.decompress(comprimido))
    with sqlite3.connect(destino) as conn:
        # Mesmos numeros do primario: e o mesmo banco.
        assert conn.execute(
            "SELECT qtd_antes, preco_atual FROM positions"
            " WHERE ticker='EXEMPLO3'").fetchone() == (10, 20.0)
        assert conn.execute(
            "SELECT valor FROM saldo_caixa_registros"
            " WHERE user_id=1").fetchone()[0] == 1000.0
        # Nenhum segredo de autenticacao desce para o celular.
        senha, totp, backup = conn.execute(
            "SELECT password_hash, totp_secret, backup_codes_hash"
            " FROM usuarios WHERE id=1").fetchone()
        assert senha == "replica-sem-senha"
        assert totp is None and backup is None
        assert conn.execute(
            "SELECT gerado_em, versao FROM replica_meta WHERE id=1"
        ).fetchone() == (meta["gerado_em"], meta["versao"])


def test_versao_estavel_sem_mudanca_e_muda_com_escrita(tmp_path):
    db = _banco_origem(tmp_path)
    v1 = versao_replica(db)
    assert versao_replica(db) == v1
    assert meta_replica(db)["versao"] == v1
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE positions SET preco_atual=21.0"
            " WHERE ticker='EXEMPLO3'")
        conn.commit()
    assert versao_replica(db) != v1


def test_fila_mora_fora_da_replica(tmp_path):
    replica = str(tmp_path / "replica.db")
    fila = caminho_fila(replica)
    assert fila != replica and fila.endswith("barsi_fila.db")
    evento = {"uuid": "22222222-2222-4222-8222-222222222222",
              "tipo": "aporte_registrado",
              "payload": {"valor": 750.0, "data": "2026-12-28"}}
    assert registrar_fila_pendente(fila, [evento]) == 1
    assert registrar_fila_pendente(fila, [evento]) == 0
    # Trocar a replica nao toca a fila pendente.
    with open(replica, "wb") as fh:
        fh.write(b"replica nova")
    assert listar_fila_pendente(fila) == [evento]
    assert confirmar_fila(fila, [evento["uuid"]]) == 1
    assert listar_fila_pendente(fila) == []


def test_endpoints_replica_exigem_login_e_entregam_hash():
    from starlette.testclient import TestClient

    from barsi.api.http import app
    from barsi.config import settings
    from barsi.infra.security import create_session_token

    anon = TestClient(app)
    assert anon.get("/api/sync/replica/meta").status_code == 401
    assert anon.get("/api/sync/replica").status_code == 401
    client = TestClient(app)
    token = create_session_token(
        user_id=1, username="replica1", role="investidor",
        secret_key=settings.secret_key)
    client.cookies.set("barsi_session", token)
    meta = client.get("/api/sync/replica/meta")
    assert meta.status_code == 200
    assert meta.json()["versao"]
    resp = client.get("/api/sync/replica")
    assert resp.status_code == 200
    assert resp.headers["x-replica-sha256"] == hashlib.sha256(
        resp.content).hexdigest()
    assert resp.headers["x-replica-versao"]
    assert resp.headers["x-replica-gerado-em"]
    bruto = gzip.decompress(resp.content)
    assert bruto[:15] == b"SQLite format 3"


def test_app_normaliza_endereco_salvo_para_origem():
    """Regressao: endereco salvo com caminho de pagina gerava 404.

    O app montava as rotas de sincronizacao sobre o endereco salvo;
    com caminho de login no fim, a rota da replica nao existia e
    voltava 404, enquanto a navegacao funcionava. A normalizacao
    devolve so a origem e vale tambem para o endereco ja salvo,
    sem o investidor redigitar.
    """
    from pathlib import Path

    fonte = (
        Path(__file__).resolve().parents[2]
        / "android-app/app/src/main/java/br/barsi/app/MainActivity.kt"
    ).read_text(encoding="utf-8")
    assert 'normalizarEndereco(prefs.getString("servidor"' in fonte
    assert '"${uri.scheme}://${uri.host}$porta"' in fonte
    assert 'contains("already started")' in fonte
