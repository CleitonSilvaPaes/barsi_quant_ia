"""Replica SQLite sincronizada para o celular (leitura offline).

Substitui a materializacao campo a campo do snapshot, que falhou no
aparelho: o primario entrega uma copia consistente do banco canonico
(backup online do SQLite, nunca o arquivo sendo escrito), comprimida
em gzip, com versao, horario de geracao e hash de integridade. O app
so baixa quando a versao muda, confere o hash e troca a copia guardada
de forma atomica; falha de download nunca apaga a copia boa anterior.

O que a copia contem: os dados do investidor autenticado (posicoes,
transacoes, proventos, precos, alertas, caixa, aporte). Linha com
dono (user_id) de outro usuario e removida da copia antes de sair:
replica de um nao carrega carteira de outro. O que ela NAO contem:
segredo de autenticacao. Hash de
senha, segredo TOTP, codigos de backup, sessoes, tentativas de login
e trilha de auditoria sao removidos da copia antes de sair do
primario. Escrita feita no celular nunca sobrescreve o online: ela
segue na fila de eventos idempotente e o primario aplica no retorno.
"""
import gzip
import hashlib
import os
import sqlite3
import tempfile
from datetime import datetime, timezone

# Tabelas de autenticacao/auditoria que nunca descem para o celular.
TABELAS_REMOVIDAS = (
    "session_revocation", "session_csrf", "login_attempts",
    "audit_log", "notification_log", "pending_sheets_writes",
)


def versao_replica(db_path):
    """Token barato de mudanca: stat do banco e do WAL + schema.

    Nao gera copia nenhuma; o app compara com a versao guardada e so
    baixa os ~31 MB quando algo mudou de verdade no primario.
    """
    partes = []
    for sufixo in ("", "-wal"):
        try:
            st = os.stat(db_path + sufixo)
            partes.append(f"{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            partes.append("ausente")
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            schema = conn.execute("PRAGMA schema_version").fetchone()[0]
            user_version = conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error:
        schema = user_version = -1
    bruto = "|".join(partes + [str(schema), str(user_version)])
    return hashlib.sha256(bruto.encode()).hexdigest()[:32]


def meta_replica(db_path, user_id=1):
    """Metadados da replica sem gerar a copia (checagem barata)."""
    tamanho = 0
    for sufixo in ("", "-wal"):
        try:
            tamanho += os.path.getsize(db_path + sufixo)
        except OSError:
            pass
    return {
        "versao": versao_replica(db_path),
        "tamanho_db_bytes": tamanho,
        "formato": "sqlite-gzip",
        "conteudo": ("copia consistente do banco canonico, sem hash de "
                     "senha, segredo TOTP, codigos de backup, sessoes "
                     "nem trilha de auditoria"),
    }


def _sanitizar(conn, user_id=1):
    tabelas = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    # Isolamento: toda tabela com user_id so mantem linha do dono
    # (legado sem dono so desce para o usuario 1, como no primario).
    for tabela in sorted(tabelas):
        if tabela in ("usuarios", "replica_meta"):
            continue
        cols = {r[1] for r in conn.execute(
            f"PRAGMA table_info({tabela})")}
        if "user_id" in cols:
            if int(user_id) == 1:
                conn.execute(
                    f"DELETE FROM {tabela} "
                    "WHERE user_id IS NOT NULL AND user_id <> 1")
            else:
                conn.execute(
                    f"DELETE FROM {tabela} "
                    "WHERE user_id IS NULL OR user_id <> ?",
                    (int(user_id),))
    if "usuarios" in tabelas:
        conn.execute("DELETE FROM usuarios WHERE id <> ?",
                     (int(user_id),))
        cols = {r[1] for r in conn.execute("PRAGMA table_info(usuarios)")}
        sets = ["password_hash='replica-sem-senha'"]
        for col in ("totp_secret", "backup_codes_hash", "google_id",
                    "email"):
            if col in cols:
                sets.append(f"{col}=NULL")
        if "totp_enabled" in cols:
            sets.append("totp_enabled=0")
        conn.execute(f"UPDATE usuarios SET {', '.join(sets)}")
    for tabela in TABELAS_REMOVIDAS:
        if tabela in tabelas:
            conn.execute(f"DELETE FROM {tabela}")


def gerar_replica(db_path, user_id=1):
    """Gera a copia consistente comprimida. Retorna (bytes, meta).

    Backup online do SQLite: a copia e um retrato consistente mesmo
    com o primario escrevendo. A versao e lida ANTES do backup: se
    algo mudar durante a geracao, a versao guardada no celular fica
    velha e a proxima checagem baixa de novo (nunca o contrario).
    """
    versao = versao_replica(db_path)
    gerado_em = datetime.now(timezone.utc).isoformat()
    fd, caminho = tempfile.mkstemp(suffix=".db", prefix="replica-")
    os.close(fd)
    try:
        origem = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            destino = sqlite3.connect(caminho)
            try:
                origem.backup(destino)
                _sanitizar(destino, user_id=user_id)
                destino.execute(
                    "CREATE TABLE IF NOT EXISTS replica_meta ("
                    "id INTEGER PRIMARY KEY CHECK (id = 1),"
                    " gerado_em TEXT, versao TEXT)")
                destino.execute(
                    "INSERT OR REPLACE INTO replica_meta"
                    " (id, gerado_em, versao) VALUES (1, ?, ?)",
                    (gerado_em, versao))
                destino.commit()
                destino.execute("PRAGMA journal_mode=DELETE")
                destino.execute("VACUUM")
            finally:
                destino.close()
        finally:
            origem.close()
        with open(caminho, "rb") as fh:
            bruto = fh.read()
    finally:
        if os.path.exists(caminho):
            os.unlink(caminho)
    comprimido = gzip.compress(bruto, compresslevel=6)
    meta = {
        "versao": versao,
        "gerado_em": gerado_em,
        "sha256": hashlib.sha256(comprimido).hexdigest(),
        "tamanho_db_bytes": len(bruto),
        "tamanho_transferencia_bytes": len(comprimido),
        "formato": "sqlite-gzip",
    }
    return comprimido, meta
