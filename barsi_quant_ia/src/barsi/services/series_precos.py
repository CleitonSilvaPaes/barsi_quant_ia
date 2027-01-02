"""Series de price_history em cache, invalidadas pelo arquivo.

A tela quant chama risco, correlacao, clusters, fronteira e trade
por ticker; cada endpoint relia as 5.080 linhas do price_history
(~65 ms na TV Box, medido em 2027-01-01). O cache guarda as series
montadas e invalida por (inode, mtime, tamanho) do banco: qualquer
escrita no SQLite muda o stat e a proxima leitura remonta, entao
nunca serve preco velho como novo. Series retornadas sao somente
leitura para os chamadores.
"""
from __future__ import annotations

import os
import threading
from typing import Dict, List, Tuple

from barsi.adapters.history.conexao import conexao

_lock = threading.Lock()
_cache: Dict[str, Tuple[Tuple[int, ...], Dict[str, List[float]],
                         Dict[str, Dict[str, float]]]] = {}


def _stat(db_path: str) -> Tuple[int, int, int, int, int]:
    # Inclui o WAL: escrita recente mora nele ate o checkpoint e o
    # arquivo principal nao muda de stat.
    try:
        st = os.stat(db_path)
        base = (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        base = (0, 0, 0)
    try:
        wal = os.stat(db_path + "-wal")
        return base + (wal.st_mtime_ns, wal.st_size)
    except OSError:
        return base + (0, 0)


def series_precos(db_path: str) -> Tuple[Dict[str, List[float]],
                                          Dict[str, Dict[str, float]]]:
    """(listas por ticker, dict data->preco por ticker), ordenado."""
    chave = os.path.abspath(db_path)
    stat = _stat(chave)
    with _lock:
        guardado = _cache.get(chave)
        if guardado and guardado[0] == stat:
            return guardado[1], guardado[2]
    listas: Dict[str, List[float]] = {}
    por_data: Dict[str, Dict[str, float]] = {}
    with conexao(chave, commit=False) as conn:
        for ticker, data, preco in conn.execute(
                "SELECT ticker, data_pregao, preco_fechamento"
                " FROM price_history ORDER BY ticker, data_pregao"):
            listas.setdefault(ticker, []).append(preco)
            por_data.setdefault(ticker, {})[data] = preco
    with _lock:
        _cache[chave] = (_stat(chave), listas, por_data)
    return listas, por_data


def invalidar_series(db_path: str) -> None:
    with _lock:
        _cache.pop(os.path.abspath(db_path), None)
