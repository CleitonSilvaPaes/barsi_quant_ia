"""Conexao SQLite reutilizada por thread (otimizacao de carregamento).

Medido na TV Box em 2027-01-01: cada conexao nova paga ~9 ms na
primeira consulta real (abrir o arquivo de 32 MB no armazenamento
lento da caixa), e um snapshot abria 12 conexoes. Reutilizar a
conexao da thread derruba esse custo fixo de todo endpoint sem
mudar semantica: commit ao sair do bloco mais externo, rollback
em excecao, pragmas aplicados uma vez por conexao.

A chave inclui o inode do arquivo: troca atomica da replica
(arquivo novo no mesmo caminho) abre conexao nova e fecha a velha,
nunca le do arquivo substituido.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Dict, Iterator, Optional, Tuple

_local = threading.local()
_MAX_CONEXOES_POR_THREAD = 16


def _chave(db_path: str) -> Tuple[str, int]:
    caminho = os.path.abspath(db_path)
    try:
        inode = os.stat(caminho).st_ino
    except OSError:
        inode = 0
    return caminho, inode


def _conexoes() -> Dict[Tuple[str, int], sqlite3.Connection]:
    conexoes = getattr(_local, "conexoes", None)
    if conexoes is None:
        conexoes = {}
        _local.conexoes = conexoes
        _local.profundidade = {}
    return conexoes


def obter_conexao(db_path: str) -> sqlite3.Connection:
    """Conexao da thread atual para o arquivo, criada uma vez."""
    chave = _chave(db_path)
    conexoes = _conexoes()
    conn = conexoes.get(chave)
    if conn is not None:
        return conn
    # Arquivo substituido (replica): isola WAL/SHM do inode velho
    # antes de fechar, senao o checkpoint do fechamento aplicaria
    # frames antigos sobre o arquivo novo no mesmo caminho.
    for velha in [k for k in conexoes if k[0] == chave[0]]:
        conn_velha = conexoes.pop(velha)
        _local.profundidade.pop(velha, None)
        isolados = []
        for sufixo in ("-wal", "-shm"):
            origem = chave[0] + sufixo
            destino = f"{origem}.substituido-{velha[1]}"
            try:
                os.replace(origem, destino)
                isolados.append(destino)
            except OSError:
                pass
        try:
            conn_velha.close()
        except Exception:
            pass
        for destino in isolados:
            try:
                os.unlink(destino)
            except OSError:
                pass
    while len(conexoes) >= _MAX_CONEXOES_POR_THREAD:
        antiga = next(iter(conexoes))
        try:
            conexoes.pop(antiga).close()
        except Exception:
            pass
        _local.profundidade.pop(antiga, None)
    conn = sqlite3.connect(chave[0])
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA cache_size = -8000;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    # Arquivo recem-criado pela conexao: a chave passa a ser o
    # inode real, senao a proxima chamada pareceria troca de arquivo.
    conexoes[_chave(chave[0])] = conn
    return conn


@contextmanager
def conexao(db_path: str, commit: bool = True) -> Iterator[sqlite3.Connection]:
    """Bloco de uso da conexao reutilizada.

    Aninhamento na mesma thread compartilha a transacao: so o bloco
    mais externo commita (ou faz rollback em excecao), igual ao
    efeito pratico das conexoes separadas de antes para o chamador.
    """
    chave = _chave(db_path)
    conn = obter_conexao(db_path)
    profundidade = _local.profundidade
    profundidade[chave] = profundidade.get(chave, 0) + 1
    try:
        yield conn
    except Exception:
        profundidade[chave] -= 1
        if profundidade[chave] == 0 and conn.in_transaction:
            conn.rollback()
        raise
    profundidade[chave] -= 1
    if profundidade[chave] == 0 and commit and conn.in_transaction:
        conn.commit()


def fechar_conexoes(db_path: Optional[str] = None) -> None:
    """Fecha as conexoes da thread (troca de replica, testes)."""
    conexoes = _conexoes()
    alvo = os.path.abspath(db_path) if db_path else None
    for chave in [k for k in conexoes if alvo is None or k[0] == alvo]:
        try:
            conexoes.pop(chave).close()
        except Exception:
            pass
        _local.profundidade.pop(chave, None)
