"""Serviço e repositório SQLite isolado do Simulador de Treino de Trader (MT5).

Usa um banco dedicado (`trader_sim.db`) no mesmo diretório do banco canônico,
garantindo isolamento total entre sessões de treino e a carteira previdenciária
(`barsi_memory.db` nunca recebe escritas deste módulo).
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

from barsi.domain.rules import is_fii
from barsi.domain.trader_sim import (
    LIMITE_PERDA_SESSAO_PADRAO_PCT,
    RISCO_POR_OPERACAO_PADRAO_PCT,
    TIMEFRAME_MINUTOS,
    RecusaRiscoCamada0,
    TraderSimEngine,
    arredondar_tick,
    calcular_ema,
    calcular_imposto_simulado,
    calcular_medicao_criterio,
    calcular_painel_registro,
    contexto_de_candle_book,
    gerar_book_ofertas,
    gerar_candles_sinteticos,
    normalizar_motivo,
    novo_estado_inicial,
    obter_tick_size,
    resumo_camada0,
)
from barsi.domain.book_simulado import ROTULO_SIMULACAO, estudar_ml_book, gerar_passos_book
from barsi.domain.curso_trader import conferir_resposta, licoes_publicas
from barsi.infra.logging import logger

INIT_TRADER_SIM_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sim_sessions (
    id                TEXT PRIMARY KEY,
    user_id           INTEGER NOT NULL,
    ticker            TEXT NOT NULL,
    timeframe         TEXT NOT NULL,
    modo_fonte        TEXT NOT NULL,
    seed              INTEGER NOT NULL,
    tick_size         REAL NOT NULL,
    saldo_inicial     REAL NOT NULL,
    saldo_atual       REAL NOT NULL,
    pico_patrimonio   REAL NOT NULL,
    drawdown_max_pct  REAL NOT NULL DEFAULT 0.0,
    cursor_idx        INTEGER NOT NULL,
    estado_json       TEXT NOT NULL,
    candles_json      TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'ativa',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sim_sessions_user ON sim_sessions(user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS sim_trades (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id     TEXT NOT NULL,
    user_id        INTEGER NOT NULL,
    ticker         TEXT NOT NULL,
    lado           TEXT NOT NULL,
    quantidade     INTEGER NOT NULL,
    preco_entrada  REAL NOT NULL,
    preco_saida    REAL NOT NULL,
    pnl_bruto      REAL NOT NULL,
    taxas          REAL NOT NULL,
    pnl_liquido    REAL NOT NULL,
    motivo_saida   TEXT NOT NULL,
    aberto_em      TEXT NOT NULL,
    fechado_em     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sim_trades_session ON sim_trades(session_id, user_id, id DESC);

CREATE TABLE IF NOT EXISTS sim_curso_progresso (
    user_id     INTEGER NOT NULL,
    licao_id    TEXT NOT NULL,
    concluida_em TEXT NOT NULL,
    PRIMARY KEY (user_id, licao_id)
);

-- Etapa 1 do robô ML: oportunidade avaliada e não operada, com
-- contrafactual por regra fixa (long no ask, stop -1%, alvo +2%, horizonte
-- de 20 candles, stop antes do alvo). Sem ela o dataset só vê o viés de
-- seleção de quando o investidor já quis entrar.
CREATE TABLE IF NOT EXISTS sim_oportunidades (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id        TEXT NOT NULL,
    user_id           INTEGER NOT NULL,
    ticker            TEXT NOT NULL,
    modo_fonte        TEXT NOT NULL,
    timeframe         TEXT NOT NULL,
    cursor_idx        INTEGER NOT NULL,
    preco_referencia  REAL NOT NULL,
    quantidade_ref    INTEGER NOT NULL,
    stop_ref          REAL NOT NULL,
    alvo_ref          REAL NOT NULL,
    horizonte_candles INTEGER NOT NULL,
    motivo            TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'pendente',
    preco_saida_ref   REAL,
    motivo_saida      TEXT,
    pnl_bruto         REAL,
    taxas             REAL,
    imposto           REAL,
    pnl_liquido_final REAL,
    contexto_json     TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    concluida_em      TEXT
);
CREATE INDEX IF NOT EXISTS idx_sim_oportunidades_user
    ON sim_oportunidades(user_id, id DESC);

-- Camada 0 de risco: recusa determinística também é dado do dataset do
-- operador (regra aplicada, risco planejado e contexto da tentativa).
CREATE TABLE IF NOT EXISTS sim_recusas_risco (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id        TEXT NOT NULL,
    user_id           INTEGER NOT NULL,
    ticker            TEXT NOT NULL,
    lado              TEXT NOT NULL,
    tipo              TEXT NOT NULL,
    quantidade        INTEGER NOT NULL,
    preco_referencia  REAL,
    stop_loss         REAL,
    modo_risco        TEXT NOT NULL,
    regra_aplicada    TEXT NOT NULL,
    mensagem          TEXT NOT NULL,
    risco_planejado   REAL,
    quantidade_maxima INTEGER,
    contexto_json     TEXT NOT NULL,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sim_recusas_risco_user
    ON sim_recusas_risco(user_id, id DESC);
"""

# Colunas do registro com contexto em sim_trades (migração aditiva; trades
# antigos ficam sem contexto e são declarados assim no painel).
COLUNAS_REGISTRO = {
    "modo_fonte": "TEXT",
    "timeframe": "TEXT",
    "cursor_entrada": "INTEGER",
    "cursor_saida": "INTEGER",
    "duracao_candles": "INTEGER",
    "data_entrada": "TEXT",
    "data_saida": "TEXT",
    "motivo_entrada": "TEXT",
    "motivo_texto": "TEXT",
    "stop_planejado": "REAL",
    "take_planejado": "REAL",
    "aderencia": "TEXT",
    "mfe_pct": "REAL",
    "mae_pct": "REAL",
    "spread_entrada": "REAL",
    "spread_saida": "REAL",
    "spread_pago": "REAL",
    "corretagem": "REAL",
    "regime_imposto": "TEXT",
    "aliquota_pct": "REAL",
    "imposto": "REAL",
    "pnl_liquido_final": "REAL",
    "contexto_json": "TEXT",
    "registrado_em": "TEXT",
    # Camada 0: risco planejado e regra aplicada na entrada (dataset).
    "modo_risco": "TEXT",
    "risco_planejado": "REAL",
    "risco_pct_capital": "REAL",
    "regra_risco": "TEXT",
}


def resolve_trader_sim_db_path(canonical_sqlite_path: str) -> str:
    """Resolve o caminho do banco isolado `trader_sim.db` ao lado do banco canônico."""
    base_dir = os.path.dirname(os.path.abspath(canonical_sqlite_path))
    os.makedirs(base_dir, exist_ok=True)
    return os.path.join(base_dir, "trader_sim.db")


def _agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def contar_candles_historicos(db_canonico_path: str, ticker: str) -> Tuple[Optional[str], int]:
    """Tabela fonte e total de pregões do ticker, somente-leitura."""
    if not db_canonico_path or not os.path.exists(db_canonico_path):
        return None, 0
    t = (ticker or "").strip().upper()
    try:
        conn = sqlite3.connect(f"file:{os.path.abspath(db_canonico_path)}?mode=ro", uri=True)
    except sqlite3.Error:
        return None, 0
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        for tabela in ("precos_brutos_b3", "price_history"):
            if tabela in tables:
                total = conn.execute(
                    f"SELECT COUNT(*) FROM {tabela} WHERE ticker = ?", (t,)
                ).fetchone()[0]
                if total:
                    return tabela, int(total)
        return None, 0
    except sqlite3.Error:
        return None, 0
    finally:
        conn.close()


def carregar_candles_historicos(
    db_canonico_path: str,
    ticker: str,
    limit: int = 200,
    offset: int = 0,
    tabela: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Bloco de candles reais somente-leitura, em ordem cronológica.

    `offset` pagina a fonte (`precos_brutos_b3` ou `price_history`) para o
    replay andar em blocos sem carregar o histórico inteiro na memória.
    """
    if not db_canonico_path or not os.path.exists(db_canonico_path):
        return []
    t = (ticker or "").strip().upper()
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    tick = obter_tick_size(t)
    candles: List[Dict[str, Any]] = []

    try:
        conn = sqlite3.connect(f"file:{os.path.abspath(db_canonico_path)}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        logger.warning("trader_sim_ro_open_failed", error=str(exc))
        return []

    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        rows = []
        if "precos_brutos_b3" in tables and tabela in (None, "precos_brutos_b3"):
            rows = conn.execute(
                """
                SELECT data_pregao, abertura, maxima, minima, fechamento, volume
                  FROM precos_brutos_b3
                 WHERE ticker = ?
                 ORDER BY data_pregao ASC
                 LIMIT ? OFFSET ?
                """,
                (t, limit, offset),
            ).fetchall()
            for r in rows:
                dt_str = str(r["data_pregao"])[:10]
                try:
                    dt_obj = datetime.strptime(dt_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                close_p = arredondar_tick(float(r["fechamento"] or 0.0), tick)
                if close_p <= 0:
                    continue
                open_p = arredondar_tick(float(r["abertura"] or close_p), tick)
                high_p = arredondar_tick(max(float(r["maxima"] or close_p), open_p, close_p), tick)
                low_p = arredondar_tick(min(float(r["minima"] or close_p), open_p, close_p), tick)
                vol = int(float(r["volume"] or 0.0))
                candles.append({
                    "ts": int(dt_obj.timestamp()),
                    "label": dt_obj.strftime("%d/%m/%y"),
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "close": close_p,
                    "volume": max(0, vol),
                })
        if not candles and "price_history" in tables and tabela in (None, "price_history"):
            rows = conn.execute(
                """
                SELECT data_pregao, preco_fechamento, volume
                  FROM price_history
                 WHERE ticker = ?
                 ORDER BY data_pregao ASC
                 LIMIT ? OFFSET ?
                """,
                (t, limit, offset),
            ).fetchall()
            prev_close: Optional[float] = None
            for r in rows:
                dt_str = str(r["data_pregao"])[:10]
                try:
                    dt_obj = datetime.strptime(dt_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                close_p = arredondar_tick(float(r["preco_fechamento"] or 0.0), tick)
                if close_p <= 0:
                    continue
                open_p = prev_close if prev_close is not None else close_p
                high_p = arredondar_tick(max(open_p, close_p) * 1.003, tick)
                low_p = arredondar_tick(min(open_p, close_p) * 0.997, tick)
                vol = int(float(r["volume"] or 0.0))
                candles.append({
                    "ts": int(dt_obj.timestamp()),
                    "label": dt_obj.strftime("%d/%m/%y"),
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "close": close_p,
                    "volume": max(0, vol),
                })
                prev_close = close_p
    except sqlite3.Error as exc:
        logger.warning("trader_sim_history_query_failed", error=str(exc))
    finally:
        conn.close()

    return candles


class TraderSimRepository:
    """Persistência SQLite isolada para sessões e trades de simulação."""

    def __init__(self, db_path: str):
        self.db_path = os.path.abspath(db_path)
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._conn() as c:
            c.executescript(INIT_TRADER_SIM_SCHEMA_SQL)
            existentes = {r[1] for r in c.execute("PRAGMA table_info(sim_trades)")}
            for coluna, tipo in COLUNAS_REGISTRO.items():
                if coluna not in existentes:
                    c.execute(f"ALTER TABLE sim_trades ADD COLUMN {coluna} {tipo}")

    def create_session(
        self,
        session_id: str,
        user_id: int,
        ticker: str,
        timeframe: str,
        modo_fonte: str,
        seed: int,
        tick_size: float,
        estado: Dict[str, Any],
        candles: List[Dict[str, Any]],
        cursor_idx: int,
    ) -> None:
        now = _agora_iso()
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO sim_sessions (
                    id, user_id, ticker, timeframe, modo_fonte, seed, tick_size,
                    saldo_inicial, saldo_atual, pico_patrimonio, drawdown_max_pct,
                    cursor_idx, estado_json, candles_json, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ativa', ?, ?)
                """,
                (
                    session_id,
                    int(user_id),
                    ticker,
                    timeframe,
                    modo_fonte,
                    int(seed),
                    float(tick_size),
                    float(estado["saldo_inicial"]),
                    float(estado["saldo_atual"]),
                    float(estado["pico_patrimonio"]),
                    float(estado["drawdown_max_pct"]),
                    int(cursor_idx),
                    json.dumps(estado, ensure_ascii=False),
                    json.dumps(candles, ensure_ascii=False),
                    now,
                    now,
                ),
            )

    def get_session(self, session_id: str, user_id: int) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM sim_sessions WHERE id = ? AND user_id = ?",
                (session_id, int(user_id)),
            ).fetchone()
            return dict(row) if row else None

    def update_session_state(
        self,
        session_id: str,
        user_id: int,
        cursor_idx: int,
        estado: Dict[str, Any],
        status: str,
        novos_trades: List[Dict[str, Any]],
        candles: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        now = _agora_iso()
        with self._conn() as c:
            if candles is not None:
                c.execute(
                    """
                    UPDATE sim_sessions
                       SET saldo_atual = ?, pico_patrimonio = ?,
                           drawdown_max_pct = ?, cursor_idx = ?,
                           estado_json = ?, candles_json = ?,
                           status = ?, updated_at = ?
                     WHERE id = ? AND user_id = ?
                    """,
                    (
                        float(estado["saldo_atual"]), float(estado["pico_patrimonio"]),
                        float(estado["drawdown_max_pct"]), int(cursor_idx),
                        json.dumps(estado, ensure_ascii=False),
                        json.dumps(candles, ensure_ascii=False),
                        status, now, session_id, int(user_id),
                    ),
                )
            else:
                c.execute(
                    """
                    UPDATE sim_sessions
                       SET saldo_atual = ?, pico_patrimonio = ?,
                           drawdown_max_pct = ?, cursor_idx = ?,
                           estado_json = ?, status = ?, updated_at = ?
                     WHERE id = ? AND user_id = ?
                    """,
                    (
                        float(estado["saldo_atual"]), float(estado["pico_patrimonio"]),
                        float(estado["drawdown_max_pct"]), int(cursor_idx),
                        json.dumps(estado, ensure_ascii=False),
                        status, now, session_id, int(user_id),
                    ),
                )
            for tr in novos_trades:
                c.execute(
                    """
                    INSERT INTO sim_trades (
                        session_id, user_id, ticker, lado, quantidade,
                        preco_entrada, preco_saida, pnl_bruto, taxas,
                        pnl_liquido, motivo_saida, aberto_em, fechado_em,
                        modo_fonte, timeframe, cursor_entrada, cursor_saida,
                        duracao_candles, data_entrada, data_saida,
                        motivo_entrada, motivo_texto, stop_planejado,
                        take_planejado, aderencia, mfe_pct, mae_pct,
                        spread_entrada, spread_saida, spread_pago, corretagem,
                        regime_imposto, aliquota_pct, imposto,
                        pnl_liquido_final, contexto_json, registrado_em,
                        modo_risco, risco_planejado, risco_pct_capital, regra_risco
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        int(user_id),
                        str(tr.get("ticker", "")),
                        str(tr["lado"]),
                        int(tr["quantidade"]),
                        float(tr["preco_entrada"]),
                        float(tr["preco_saida"]),
                        float(tr["pnl_bruto"]),
                        float(tr["taxas"]),
                        float(tr["pnl_liquido"]),
                        str(tr["motivo_saida"]),
                        str(tr["aberto_em"]),
                        str(tr["fechado_em"]),
                        tr.get("modo_fonte"),
                        tr.get("timeframe"),
                        tr.get("cursor_entrada"),
                        tr.get("cursor_saida"),
                        tr.get("duracao_candles"),
                        tr.get("data_entrada"),
                        tr.get("data_saida"),
                        tr.get("motivo_entrada"),
                        tr.get("motivo_texto"),
                        tr.get("stop_planejado"),
                        tr.get("take_planejado"),
                        tr.get("aderencia"),
                        tr.get("mfe_pct"),
                        tr.get("mae_pct"),
                        tr.get("spread_entrada"),
                        tr.get("spread_saida"),
                        tr.get("spread_pago"),
                        tr.get("corretagem"),
                        tr.get("regime_imposto"),
                        tr.get("aliquota_pct"),
                        tr.get("imposto"),
                        tr.get("pnl_liquido_final"),
                        tr.get("contexto_json"),
                        tr.get("registrado_em") or _agora_iso(),
                        tr.get("modo_risco"),
                        tr.get("risco_planejado"),
                        tr.get("risco_pct_capital"),
                        tr.get("regra_risco"),
                    ),
                )

    def list_trades(self, session_id: str, user_id: int, limit: int = 200) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(
                """
                SELECT * FROM sim_trades
                 WHERE session_id = ? AND user_id = ?
                 ORDER BY id DESC
                 LIMIT ?
                """,
                (session_id, int(user_id), int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_registros(self, user_id: int, limit: int = 5000) -> List[Dict[str, Any]]:
        """Operações com contexto de todas as sessões do usuário (dataset)."""
        with self._conn() as c:
            rows = c.execute(
                """
                SELECT * FROM sim_trades
                 WHERE user_id = ? AND contexto_json IS NOT NULL
                 ORDER BY id ASC
                 LIMIT ?
                """,
                (int(user_id), int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def contar_trades_sem_contexto(self, user_id: int) -> int:
        with self._conn() as c:
            return int(c.execute(
                "SELECT COUNT(*) FROM sim_trades WHERE user_id = ? AND contexto_json IS NULL",
                (int(user_id),),
            ).fetchone()[0])

    def registrar_recusa_risco(self, dados: Dict[str, Any]) -> int:
        with self._conn() as c:
            cur = c.execute(
                """
                INSERT INTO sim_recusas_risco (
                    session_id, user_id, ticker, lado, tipo, quantidade,
                    preco_referencia, stop_loss, modo_risco, regra_aplicada,
                    mensagem, risco_planejado, quantidade_maxima,
                    contexto_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dados["session_id"], int(dados["user_id"]), dados["ticker"],
                    dados["lado"], dados["tipo"], int(dados["quantidade"]),
                    dados.get("preco_referencia"), dados.get("stop_loss"),
                    dados["modo_risco"], dados["regra_aplicada"], dados["mensagem"],
                    dados.get("risco_planejado"), dados.get("quantidade_maxima"),
                    dados["contexto_json"], _agora_iso(),
                ),
            )
            return int(cur.lastrowid)

    def list_recusas_risco(
        self, user_id: int, session_id: Optional[str] = None, limit: int = 5000
    ) -> List[Dict[str, Any]]:
        with self._conn() as c:
            if session_id:
                rows = c.execute(
                    "SELECT * FROM sim_recusas_risco WHERE user_id = ? AND session_id = ? "
                    "ORDER BY id ASC LIMIT ?",
                    (int(user_id), session_id, int(limit)),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM sim_recusas_risco WHERE user_id = ? ORDER BY id ASC LIMIT ?",
                    (int(user_id), int(limit)),
                ).fetchall()
            return [dict(r) for r in rows]

    def soma_vendas_mes(self, user_id: int, ano_mes: str) -> float:
        """Valor vendido no mês simulado, para a isenção da operação comum."""
        with self._conn() as c:
            row = c.execute(
                """
                SELECT COALESCE(SUM(preco_saida * quantidade), 0)
                  FROM sim_trades
                 WHERE user_id = ? AND substr(data_saida, 1, 7) = ?
                """,
                (int(user_id), ano_mes),
            ).fetchone()
            return float(row[0] or 0.0)

    def criar_oportunidade(self, dados: Dict[str, Any]) -> int:
        with self._conn() as c:
            cur = c.execute(
                """
                INSERT INTO sim_oportunidades (
                    session_id, user_id, ticker, modo_fonte, timeframe,
                    cursor_idx, preco_referencia, quantidade_ref, stop_ref,
                    alvo_ref, horizonte_candles, motivo, contexto_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dados["session_id"], int(dados["user_id"]), dados["ticker"],
                    dados["modo_fonte"], dados["timeframe"], int(dados["cursor_idx"]),
                    float(dados["preco_referencia"]), int(dados["quantidade_ref"]),
                    float(dados["stop_ref"]), float(dados["alvo_ref"]),
                    int(dados["horizonte_candles"]), dados["motivo"],
                    dados["contexto_json"], _agora_iso(),
                ),
            )
            return int(cur.lastrowid)

    def list_oportunidades(
        self, user_id: int, session_id: Optional[str] = None, limit: int = 5000
    ) -> List[Dict[str, Any]]:
        with self._conn() as c:
            if session_id:
                rows = c.execute(
                    "SELECT * FROM sim_oportunidades WHERE user_id = ? AND session_id = ? "
                    "ORDER BY id ASC LIMIT ?",
                    (int(user_id), session_id, int(limit)),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM sim_oportunidades WHERE user_id = ? ORDER BY id ASC LIMIT ?",
                    (int(user_id), int(limit)),
                ).fetchall()
            return [dict(r) for r in rows]

    def concluir_oportunidade(self, opp_id: int, user_id: int, resultado: Dict[str, Any]) -> None:
        with self._conn() as c:
            c.execute(
                """
                UPDATE sim_oportunidades
                   SET status = 'concluida', preco_saida_ref = ?, motivo_saida = ?,
                       pnl_bruto = ?, taxas = ?, imposto = ?,
                       pnl_liquido_final = ?, concluida_em = ?
                 WHERE id = ? AND user_id = ? AND status = 'pendente'
                """,
                (
                    float(resultado["preco_saida_ref"]), resultado["motivo_saida"],
                    float(resultado["pnl_bruto"]), float(resultado["taxas"]),
                    float(resultado["imposto"]), float(resultado["pnl_liquido_final"]),
                    _agora_iso(), int(opp_id), int(user_id),
                ),
            )

    def list_sessions(self, user_id: int, limit: int = 20) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(
                """
                SELECT id, ticker, timeframe, modo_fonte, saldo_inicial, saldo_atual,
                       drawdown_max_pct, cursor_idx, status, created_at, updated_at
                  FROM sim_sessions
                 WHERE user_id = ?
                 ORDER BY updated_at DESC
                 LIMIT ?
                """,
                (int(user_id), int(limit)),
            ).fetchall()
            itens: List[Dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                t_count = c.execute(
                    "SELECT COUNT(*) FROM sim_trades WHERE session_id = ? AND user_id = ?",
                    (d["id"], int(user_id)),
                ).fetchone()[0]
                d["total_trades"] = int(t_count)
                d["retorno_pct"] = (
                    round(((d["saldo_atual"] - d["saldo_inicial"]) / d["saldo_inicial"]) * 100.0, 2)
                    if d["saldo_inicial"] > 0
                    else 0.0
                )
                itens.append(d)
            return itens


class TraderSimService:
    """Orquestra sessões de treino, replay passo a passo e execução de ordens."""

    CURSOR_INICIAL = 39  # 40 candles visíveis inicialmente
    # Replay contínuo em blocos: o servidor busca/gera blocos de 40 candles
    # antes de o cursor chegar ao fim do buffer, a tela recebe só a janela
    # deslizante de 180 e o buffer guardado nunca passa de janela + bloco.
    # Memória estável independente do tamanho do replay; sem teto de 180.
    TAMANHO_BLOCO = 40
    MARGEM_PREFETCH = 20  # busca o próximo bloco 20 candles antes de acabar
    JANELA_TELA = 180
    HORIZONTE_HISTORICO = 1000  # pregões reais à frente do início da sessão

    def __init__(self, canonical_sqlite_path: str):
        self.canonical_sqlite_path = canonical_sqlite_path
        self.repo = TraderSimRepository(resolve_trader_sim_db_path(canonical_sqlite_path))

    def _carregar_sessao_e_dados(
        self, session_id: str, user_id: int
    ) -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
        row = self.repo.get_session(session_id, user_id)
        if not row:
            raise KeyError("Sessão não encontrada.")
        estado = json.loads(row["estado_json"])
        candles = json.loads(row["candles_json"])
        self._meta_replay(estado, candles)
        return row, estado, candles

    @staticmethod
    def _meta_replay(estado: Dict[str, Any], candles: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Metadados do replay em blocos; sessões antigas viram finitas."""
        meta = estado.setdefault("_replay", {})
        meta.setdefault("base_idx", 0)
        meta.setdefault("total", len(candles))
        meta.setdefault("proxima_linha", len(candles))
        meta.setdefault("total_linhas", meta["total"])
        meta.setdefault("tabela", None)
        return meta

    def _garantir_bloco(
        self,
        row: Dict[str, Any],
        estado: Dict[str, Any],
        candles: List[Dict[str, Any]],
        cursor_idx: int,
    ) -> None:
        """Busca/gera o próximo bloco antes de acabar e descarta o passado.

        Nunca expõe futuro no payload: o buffer pode ter candles à frente
        do cursor no servidor, mas `_montar_payload` só entrega até ele.
        """
        meta = self._meta_replay(estado, candles)
        while cursor_idx + self.MARGEM_PREFETCH >= meta["base_idx"] + len(candles):
            if meta["total"] is not None and meta["base_idx"] + len(candles) >= meta["total"]:
                break
            if row["modo_fonte"] == "historico":
                if meta["proxima_linha"] >= (meta["total_linhas"] or 0):
                    meta["total"] = meta["base_idx"] + len(candles)
                    break
                bloco = carregar_candles_historicos(
                    self.canonical_sqlite_path, row["ticker"],
                    limit=self.TAMANHO_BLOCO, offset=meta["proxima_linha"],
                    tabela=meta["tabela"],
                )
                meta["proxima_linha"] += self.TAMANHO_BLOCO
                if not bloco:
                    if meta["proxima_linha"] >= (meta["total_linhas"] or 0):
                        meta["total"] = meta["base_idx"] + len(candles)
                        break
                    continue
            else:
                ultimo = candles[-1]
                minutos = TIMEFRAME_MINUTOS.get(row["timeframe"], 5)
                dt = datetime.fromtimestamp(int(ultimo["ts"]), tz=timezone.utc) + timedelta(
                    minutes=minutos
                )
                bloco = gerar_candles_sinteticos(
                    row["ticker"], row["timeframe"], qtd=self.TAMANHO_BLOCO,
                    preco_inicial=float(ultimo["close"]),
                    seed=int(row["seed"]) + meta["base_idx"] + len(candles),
                    dt_inicio=dt,
                )
            candles.extend(bloco)
        # Janela deslizante: passado fora da vista sai do buffer guardado.
        corte = cursor_idx - self.JANELA_TELA + 1 - meta["base_idx"]
        if corte > 0:
            del candles[:corte]
            meta["base_idx"] += corte

    @staticmethod
    def _contexto_base(
        row: Dict[str, Any],
        cursor_idx: int,
        motivo: Optional[str] = None,
        motivo_texto: Optional[str] = None,
    ) -> Dict[str, Any]:
        return {
            "modo_fonte": row["modo_fonte"],
            "timeframe": row["timeframe"],
            "cursor_idx": int(cursor_idx),
            "seed": int(row["seed"]),
            "motivo_entrada": normalizar_motivo(motivo),
            "motivo_texto": (motivo_texto or "").strip()[:200] or None,
        }

    def _enriquecer_trades(
        self,
        row: Dict[str, Any],
        user_id: int,
        trades: List[Dict[str, Any]],
        cursor_saida: int,
    ) -> List[Dict[str, Any]]:
        """Completa cada trade fechado como linha de dataset do operador.

        Imposto simulado pela regra real; o spread já está nos preços
        executados e é só declarado. Aderência compara o plano declarado
        (stop/alvo) com o motivo real da saída.
        """
        vendas_extra_mes: Dict[str, float] = {}
        for tr in trades:
            ctx_e = dict(tr.get("contexto_entrada") or {})
            ctx_s = dict(tr.get("contexto_saida") or {})
            ts_e = int(ctx_e.get("candle_ts") or 0)
            ts_s = int(ctx_s.get("candle_ts") or 0)
            data_e = (
                datetime.fromtimestamp(ts_e, tz=timezone.utc).date().isoformat()
                if ts_e else None
            )
            data_s = (
                datetime.fromtimestamp(ts_s, tz=timezone.utc).date().isoformat()
                if ts_s else None
            )
            cursor_e = ctx_e.get("cursor_idx")
            valor_venda = round(float(tr["preco_saida"]) * int(tr["quantidade"]), 2)
            ano_mes = (data_s or "")[:7]
            vendas_mes = (
                self.repo.soma_vendas_mes(user_id, ano_mes)
                + vendas_extra_mes.get(ano_mes, 0.0)
                + valor_venda
            )
            vendas_extra_mes[ano_mes] = vendas_extra_mes.get(ano_mes, 0.0) + valor_venda
            imposto = calcular_imposto_simulado(
                float(tr["pnl_liquido"]),
                mesmo_dia=bool(data_e and data_e == data_s),
                eh_fii=is_fii(str(tr.get("ticker") or row["ticker"])),
                vendas_no_mes=vendas_mes,
            )
            tem_plano = tr.get("stop_planejado") is not None or tr.get("take_planejado") is not None
            if not tem_plano:
                aderencia = "sem_plano"
            elif tr.get("motivo_saida") in ("stop_loss", "take_profit"):
                aderencia = "seguiu_plano"
            else:
                aderencia = "desviou_plano"
            camada0 = dict(ctx_e.get("camada0") or {})
            tr.update({
                "modo_risco": camada0.get("modo_risco"),
                "risco_planejado": camada0.get("risco_planejado"),
                "risco_pct_capital": camada0.get("risco_pct_capital"),
                "regra_risco": camada0.get("regra_aplicada"),
                "modo_fonte": row["modo_fonte"],
                "timeframe": row["timeframe"],
                "cursor_entrada": int(cursor_e) if cursor_e is not None else None,
                "cursor_saida": int(ctx_s.get("cursor_idx", cursor_saida)),
                "duracao_candles": (
                    int(ctx_s.get("cursor_idx", cursor_saida)) - int(cursor_e)
                    if cursor_e is not None else None
                ),
                "data_entrada": data_e,
                "data_saida": data_s,
                "motivo_entrada": normalizar_motivo(ctx_e.get("motivo_entrada")),
                "motivo_texto": ctx_e.get("motivo_texto"),
                "aderencia": aderencia,
                "spread_entrada": ctx_e.get("spread"),
                "spread_saida": ctx_s.get("spread"),
                "regime_imposto": imposto["regime"],
                "aliquota_pct": imposto["aliquota_pct"],
                "imposto": imposto["imposto"],
                "pnl_liquido_final": round(float(tr["pnl_liquido"]) - imposto["imposto"], 2),
                "contexto_json": json.dumps(
                    {"entrada": ctx_e, "saida": ctx_s, "imposto": imposto},
                    ensure_ascii=False,
                ),
                "registrado_em": _agora_iso(),
            })
        return trades

    def _painel_registro(self, user_id: int) -> Dict[str, Any]:
        registros = self.repo.list_registros(user_id)
        oportunidades = self.repo.list_oportunidades(user_id)
        painel = calcular_painel_registro(registros, oportunidades)
        painel["medicao"] = calcular_medicao_criterio(registros, oportunidades)
        painel["trades_antigos_sem_contexto"] = self.repo.contar_trades_sem_contexto(user_id)
        recusas = self.repo.list_recusas_risco(user_id)
        por_regra: Dict[str, int] = {}
        for r in recusas:
            por_regra[str(r["regra_aplicada"])] = por_regra.get(str(r["regra_aplicada"]), 0) + 1
        painel["recusas_risco"] = {
            "total": len(recusas),
            "por_regra": por_regra,
            "recentes": [
                {k: r.get(k) for k in (
                    "ticker", "lado", "tipo", "quantidade", "regra_aplicada",
                    "mensagem", "risco_planejado", "quantidade_maxima", "created_at",
                )}
                for r in recusas[-10:][::-1]
            ],
        }
        painel["recentes"] = [
            {
                k: r.get(k)
                for k in (
                    "ticker", "lado", "quantidade", "preco_entrada", "preco_saida",
                    "pnl_bruto", "taxas", "corretagem", "spread_pago", "imposto",
                    "pnl_liquido_final", "motivo_entrada", "motivo_saida",
                    "aderencia", "modo_fonte", "timeframe", "duracao_candles",
                    "regime_imposto", "data_saida", "modo_risco",
                    "risco_planejado", "risco_pct_capital", "regra_risco",
                )
            }
            for r in registros[-20:][::-1]
        ]
        return painel

    def _avaliar_oportunidades(
        self,
        row: Dict[str, Any],
        user_id: int,
        candle: Dict[str, Any],
        cursor_idx: int,
    ) -> None:
        """Fecha contrafactuais pendentes da sessão neste candle.

        Regra fixa declarada: long no ask do registro, stop -1%, alvo +2%,
        horizonte de 20 candles, stop antes do alvo no mesmo candle.
        """
        for opp in self.repo.list_oportunidades(user_id, session_id=row["id"]):
            if opp["status"] != "pendente" or cursor_idx <= int(opp["cursor_idx"]):
                continue
            high_p, low_p, close_p = float(candle["high"]), float(candle["low"]), float(candle["close"])
            preco_saida: Optional[float] = None
            motivo = ""
            if low_p <= float(opp["stop_ref"]):
                preco_saida, motivo = float(opp["stop_ref"]), "stop_contrafactual"
            elif high_p >= float(opp["alvo_ref"]):
                preco_saida, motivo = float(opp["alvo_ref"]), "alvo_contrafactual"
            elif cursor_idx - int(opp["cursor_idx"]) >= int(opp["horizonte_candles"]):
                preco_saida, motivo = close_p, "horizonte_contrafactual"
            if preco_saida is None:
                continue
            qtd = int(opp["quantidade_ref"])
            pnl_bruto = round((preco_saida - float(opp["preco_referencia"])) * qtd, 2)
            taxas = round(
                TraderSimEngine._calcular_taxa(float(opp["preco_referencia"]), qtd)
                + TraderSimEngine._calcular_taxa(preco_saida, qtd),
                2,
            )
            ctx = json.loads(opp["contexto_json"] or "{}")
            data_e = ctx.get("data_registro")
            data_s = datetime.fromtimestamp(
                int(candle.get("ts", 0) or 0), tz=timezone.utc
            ).date().isoformat()
            imposto = calcular_imposto_simulado(
                pnl_bruto - taxas,
                mesmo_dia=bool(data_e and data_e == data_s),
                eh_fii=is_fii(str(opp["ticker"])),
                vendas_no_mes=preco_saida * qtd,
            )
            self.repo.concluir_oportunidade(opp["id"], user_id, {
                "preco_saida_ref": preco_saida,
                "motivo_saida": motivo,
                "pnl_bruto": pnl_bruto,
                "taxas": taxas,
                "imposto": imposto["imposto"],
                "pnl_liquido_final": round(pnl_bruto - taxas - imposto["imposto"], 2),
            })

    def _montar_payload(
        self,
        row: Dict[str, Any],
        estado: Dict[str, Any],
        candles: List[Dict[str, Any]],
        user_id: int,
        ultimos_trades: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        meta = self._meta_replay(estado, candles)
        cursor_idx = int(row["cursor_idx"])
        local_idx = min(cursor_idx - meta["base_idx"], len(candles) - 1)
        # Só até o cursor (sem futuro) e só a janela deslizante da tela.
        visiveis = candles[: local_idx + 1][-self.JANELA_TELA:]
        fechamentos = [float(c["close"]) for c in visiveis]
        ema9 = calcular_ema(fechamentos, 9)
        ema21 = calcular_ema(fechamentos, 21)
        candle_atual = visiveis[-1]
        tick_size = float(row["tick_size"])
        seed = int(row["seed"])

        ordens_pendentes = estado.get("ordens_pendentes", [])
        book = gerar_book_ofertas(
            candle=candle_atual,
            tick_size=tick_size,
            niveis=8,
            seed=seed,
            ordens_pendentes=ordens_pendentes,
        )
        TraderSimEngine._atualizar_metricas_patrimonio(estado, float(candle_atual["close"]))
        trades = self.repo.list_trades(row["id"], user_id)
        stats = TraderSimEngine.calcular_estatisticas(
            saldo_inicial=float(estado["saldo_inicial"]),
            saldo_atual=float(estado["saldo_atual"]),
            pnl_aberto=float(estado["posicao"].get("pnl_aberto", 0.0)),
            drawdown_max_pct=float(estado.get("drawdown_max_pct", 0.0)),
            trades=trades,
        )

        return {
            "session_id": row["id"],
            "ticker": row["ticker"],
            "timeframe": row["timeframe"],
            "modo_fonte": row["modo_fonte"],
            "tick_size": tick_size,
            "status": row["status"],
            "cursor_idx": cursor_idx,
            "total_candles": meta["total"],
            "replay": {
                "continuo": True,
                "tamanho_bloco": self.TAMANHO_BLOCO,
                "janela_tela": self.JANELA_TELA,
                "buffer": len(candles),
                "base_idx": meta["base_idx"],
            },
            "progresso": {
                "atual": cursor_idx + 1,
                "total": meta["total"],
                "pct": (
                    round(((cursor_idx + 1) / meta["total"]) * 100.0, 1)
                    if meta["total"] else None
                ),
                "concluida": bool(meta["total"]) and cursor_idx >= meta["total"] - 1,
            },
            "candles": visiveis,
            "ema9": ema9,
            "ema21": ema21,
            "candle_atual": candle_atual,
            "book": book,
            "saldo_inicial": float(estado["saldo_inicial"]),
            "saldo_atual": float(estado["saldo_atual"]),
            "posicao": estado["posicao"],
            "ordens_pendentes": ordens_pendentes,
            "estatisticas": stats,
            "trades": trades,
            "executados_agora": ultimos_trades or [],
            "margem": {
                "regra": "Sem alavancagem: exposição máxima de 100% do patrimônio; "
                         "liquidação ao atingir 20% de margem de manutenção.",
                "exposicao_atual": round(
                    abs(int(estado["posicao"].get("quantidade", 0)))
                    * float(candle_atual["close"]), 2
                ),
                "patrimonio_liquido": float(estado.get("patrimonio_liquido", estado["saldo_atual"])),
            },
            "ultimo_alerta": estado.get("ultimo_alerta"),
            "camada0": resumo_camada0(estado, float(candle_atual["close"])),
            "corretagem_por_ordem": float(estado.get("corretagem_por_ordem", 0.0) or 0.0),
            "painel_registro": self._painel_registro(user_id),
            "book_simulado": self._book_simulado_snapshot(visiveis, len(visiveis) - 1, seed),
            "candle_diario": row["modo_fonte"] == "historico",
        }

    def criar_sessao(
        self,
        user_id: int,
        ticker: str = "BBAS3",
        timeframe: str = "M5",
        saldo_inicial: float = 100000.0,
        qtd_candles: int = 180,
        modo_fonte: str = "sintetico",
        seed: Optional[int] = None,
        corretagem_por_ordem: float = 0.0,
        modo_risco: str = "avaliado",
        risco_por_operacao_pct: float = RISCO_POR_OPERACAO_PADRAO_PCT,
        limite_perda_sessao_pct: float = LIMITE_PERDA_SESSAO_PADRAO_PCT,
    ) -> Dict[str, Any]:
        ticker_norm = (ticker or "BBAS3").strip().upper()
        tf_norm = (timeframe or "M5").strip().upper()
        if tf_norm not in ("M1", "M5", "M15", "D1"):
            tf_norm = "M5"
        saldo = max(1000.0, min(float(saldo_inicial), 100_000_000.0))
        # qtd_candles virou compatibilidade: o replay é contínuo em blocos,
        # sem teto; o buffer inicial guarda só dois blocos.
        _ = qtd_candles
        buffer_inicial = self.TAMANHO_BLOCO * 2
        fonte_req = (modo_fonte or "sintetico").strip().lower()
        seed_val = int(seed) if seed is not None else random.SystemRandom().randint(1, 2**31 - 1)
        tick = obter_tick_size(ticker_norm)

        fonte_efetiva = "sintetico"
        candles: List[Dict[str, Any]] = []
        meta: Dict[str, Any] = {"base_idx": 0, "total": None,
                                "proxima_linha": 0, "total_linhas": None, "tabela": None}
        if fonte_req == "historico":
            tabela, total_linhas = contar_candles_historicos(
                self.canonical_sqlite_path, ticker_norm
            )
            # Começa HORIZONTE pregões antes do fim: replay anda pelos
            # pregões reais até o fim do dado, em blocos, sem teto de 180.
            inicio = max(0, total_linhas - self.HORIZONTE_HISTORICO)
            candles = carregar_candles_historicos(
                self.canonical_sqlite_path, ticker_norm,
                limit=buffer_inicial, offset=inicio, tabela=tabela,
            )
            if len(candles) >= 60:
                fonte_efetiva = "historico"
                tf_norm = "D1"
                meta = {
                    "base_idx": 0,
                    "total": total_linhas - inicio,
                    "proxima_linha": inicio + min(buffer_inicial, total_linhas - inicio),
                    "total_linhas": total_linhas,
                    "tabela": tabela,
                }
            else:
                fonte_efetiva = "sintetico_fallback"
                candles = gerar_candles_sinteticos(
                    ticker_norm, tf_norm, qtd=buffer_inicial, seed=seed_val
                )
        else:
            candles = gerar_candles_sinteticos(
                ticker_norm, tf_norm, qtd=buffer_inicial, seed=seed_val
            )
        cursor_idx = min(self.CURSOR_INICIAL, len(candles) - 1)
        estado = novo_estado_inicial(
            saldo,
            corretagem_por_ordem=max(0.0, min(float(corretagem_por_ordem or 0.0), 1000.0)),
            modo_risco=modo_risco,
            risco_por_operacao_pct=float(risco_por_operacao_pct),
            limite_perda_sessao_pct=float(limite_perda_sessao_pct),
        )
        estado["_replay"] = meta
        TraderSimEngine._atualizar_metricas_patrimonio(estado, float(candles[cursor_idx]["close"]))

        session_id = uuid.uuid4().hex[:16]
        self.repo.create_session(
            session_id=session_id,
            user_id=user_id,
            ticker=ticker_norm,
            timeframe=tf_norm,
            modo_fonte=fonte_efetiva,
            seed=seed_val,
            tick_size=tick,
            estado=estado,
            candles=candles,
            cursor_idx=cursor_idx,
        )
        row = self.repo.get_session(session_id, user_id)
        return self._montar_payload(row, estado, candles, user_id)  # type: ignore[arg-type]

    def obter_estado(self, session_id: str, user_id: int) -> Dict[str, Any]:
        row, estado, candles = self._carregar_sessao_e_dados(session_id, user_id)
        return self._montar_payload(row, estado, candles, user_id)

    def avancar(self, session_id: str, user_id: int, passos: int = 1) -> Dict[str, Any]:
        row, estado, candles = self._carregar_sessao_e_dados(session_id, user_id)
        passos = max(1, min(int(passos), 20))
        cursor_idx = int(row["cursor_idx"])
        meta = self._meta_replay(estado, candles)
        novos_trades: List[Dict[str, Any]] = []

        for _ in range(passos):
            self._garantir_bloco(row, estado, candles, cursor_idx + 1)
            if cursor_idx + 1 >= meta["base_idx"] + len(candles):
                break
            cursor_idx += 1
            candle = candles[cursor_idx - meta["base_idx"]]
            book = gerar_book_ofertas(
                candle=candle,
                tick_size=float(row["tick_size"]),
                niveis=8,
                seed=int(row["seed"]),
                ordens_pendentes=estado.get("ordens_pendentes", []),
            )
            novos_trades.extend(
                TraderSimEngine.processar_candle(
                    estado=estado,
                    candle=candle,
                    book=book,
                    ticker=row["ticker"],
                    contexto_extra=self._contexto_base(row, cursor_idx),
                )
            )
            self._avaliar_oportunidades(row, user_id, candle, cursor_idx)

        self._garantir_bloco(row, estado, candles, cursor_idx)
        self._drenar_recusas(row, user_id, estado)
        novos_trades = self._enriquecer_trades(row, user_id, novos_trades, cursor_idx)
        status = (
            "concluida"
            if meta["total"] and cursor_idx >= meta["total"] - 1
            else "ativa"
        )
        self.repo.update_session_state(
            session_id=session_id,
            user_id=user_id,
            cursor_idx=cursor_idx,
            estado=estado,
            status=status,
            novos_trades=novos_trades,
            candles=candles,
        )
        row["cursor_idx"] = cursor_idx
        row["status"] = status
        return self._montar_payload(row, estado, candles, user_id, ultimos_trades=novos_trades)

    def _registrar_recusa(
        self, row: Dict[str, Any], user_id: int, decisao: Dict[str, Any],
        contexto: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.repo.registrar_recusa_risco({
            "session_id": row["id"],
            "user_id": int(user_id),
            "ticker": row["ticker"],
            "lado": decisao.get("lado") or "",
            "tipo": decisao.get("tipo") or "MARKET",
            "quantidade": int(decisao.get("quantidade_solicitada") or 0),
            "preco_referencia": decisao.get("preco_referencia"),
            "stop_loss": decisao.get("stop_loss"),
            "modo_risco": decisao.get("modo_risco") or "avaliado",
            "regra_aplicada": decisao.get("regra_aplicada") or "camada0",
            "mensagem": decisao.get("mensagem") or "Recusada pela Camada 0.",
            "risco_planejado": decisao.get("risco_planejado"),
            "quantidade_maxima": decisao.get("quantidade_maxima_por_risco"),
            "contexto_json": json.dumps(
                {"camada0": decisao, "contexto": contexto or {}},
                ensure_ascii=False,
            ),
        })

    def _drenar_recusas(self, row: Dict[str, Any], user_id: int, estado: Dict[str, Any]) -> None:
        for decisao in estado.pop("recusas_risco", []) or []:
            self._registrar_recusa(row, user_id, decisao)

    def enviar_ordem(
        self,
        session_id: str,
        user_id: int,
        lado: str,
        tipo: str,
        quantidade: int,
        preco_gatilho: Optional[float] = None,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        motivo: Optional[str] = None,
        motivo_texto: Optional[str] = None,
    ) -> Dict[str, Any]:
        row, estado, candles = self._carregar_sessao_e_dados(session_id, user_id)
        lado_up = (lado or "").strip().upper()
        tipo_up = (tipo or "").strip().upper()
        qtd = int(quantidade)
        if lado_up not in ("BUY", "SELL"):
            raise ValueError("Lado inválido. Use BUY ou SELL.")
        if tipo_up not in ("MARKET", "LIMIT", "STOP"):
            raise ValueError("Tipo inválido. Use MARKET, LIMIT ou STOP.")
        if qtd <= 0:
            raise ValueError("Quantidade deve ser maior que zero.")

        cursor_idx = int(row["cursor_idx"])
        candle = candles[cursor_idx - self._meta_replay(estado, candles)["base_idx"]]
        tick = float(row["tick_size"])
        sl = arredondar_tick(stop_loss, tick) if stop_loss is not None and stop_loss > 0 else None
        tp = arredondar_tick(take_profit, tick) if take_profit is not None and take_profit > 0 else None
        novos_trades: List[Dict[str, Any]] = []

        try:
            novos_trades = self._executar_ou_registrar_ordem(
                row, estado, candle, cursor_idx, lado_up, tipo_up, qtd,
                preco_gatilho, sl, tp, motivo, motivo_texto,
            )
        except RecusaRiscoCamada0 as exc:
            self._registrar_recusa(
                row, user_id, exc.decisao,
                self._contexto_base(row, cursor_idx, motivo, motivo_texto),
            )
            raise

        novos_trades = self._enriquecer_trades(row, user_id, novos_trades, cursor_idx)
        self.repo.update_session_state(
            session_id=session_id,
            user_id=user_id,
            cursor_idx=cursor_idx,
            estado=estado,
            status=row["status"],
            novos_trades=novos_trades,
            candles=candles,
        )
        return self._montar_payload(row, estado, candles, user_id, ultimos_trades=novos_trades)

    def _executar_ou_registrar_ordem(
        self, row, estado, candle, cursor_idx, lado_up, tipo_up, qtd,
        preco_gatilho, sl, tp, motivo, motivo_texto,
    ) -> List[Dict[str, Any]]:
        tick = float(row["tick_size"])
        novos_trades: List[Dict[str, Any]] = []
        if tipo_up == "MARKET":
            book = gerar_book_ofertas(
                candle=candle,
                tick_size=tick,
                niveis=8,
                seed=int(row["seed"]),
                ordens_pendentes=estado.get("ordens_pendentes", []),
            )
            novos_trades = TraderSimEngine.executar_ordem_mercado(
                estado=estado,
                lado=lado_up,
                quantidade=qtd,
                book=book,
                candle=candle,
                stop_loss=sl,
                take_profit=tp,
                ticker=row["ticker"],
                contexto_extra=self._contexto_base(row, cursor_idx, motivo, motivo_texto),
            )
        else:
            if preco_gatilho is None or float(preco_gatilho) <= 0:
                raise ValueError("Ordens LIMIT e STOP exigem preco_gatilho > 0.")
            preco_g = arredondar_tick(float(preco_gatilho), tick)
            TraderSimEngine.registrar_ordem_pendente(
                estado=estado,
                lado=lado_up,
                tipo=tipo_up,
                quantidade=qtd,
                preco_gatilho=preco_g,
                stop_loss=sl,
                take_profit=tp,
                criado_em=str(candle.get("label", "")),
                contexto=contexto_de_candle_book(
                    candle,
                    gerar_book_ofertas(
                        candle=candle, tick_size=tick, niveis=8, seed=int(row["seed"]),
                        ordens_pendentes=estado.get("ordens_pendentes", []),
                    ),
                    self._contexto_base(row, cursor_idx, motivo, motivo_texto),
                ),
            )
        return novos_trades

    def cancelar_ordem(self, session_id: str, user_id: int, order_id: str) -> Dict[str, Any]:
        row, estado, candles = self._carregar_sessao_e_dados(session_id, user_id)
        antes = len(estado.get("ordens_pendentes", []))
        estado["ordens_pendentes"] = [
            o for o in estado.get("ordens_pendentes", []) if o.get("id") != order_id
        ]
        if len(estado["ordens_pendentes"]) == antes:
            raise KeyError("Ordem pendente não encontrada.")
        self.repo.update_session_state(
            session_id=session_id,
            user_id=user_id,
            cursor_idx=int(row["cursor_idx"]),
            estado=estado,
            status=row["status"],
            novos_trades=[],
            candles=candles,
        )
        return self._montar_payload(row, estado, candles, user_id)

    def zerar_posicao(self, session_id: str, user_id: int) -> Dict[str, Any]:
        row, estado, candles = self._carregar_sessao_e_dados(session_id, user_id)
        qtd = int(estado["posicao"].get("quantidade", 0))
        estado["ordens_pendentes"] = []
        novos_trades: List[Dict[str, Any]] = []
        cursor_idx = int(row["cursor_idx"])
        if qtd != 0:
            candle = candles[cursor_idx - self._meta_replay(estado, candles)["base_idx"]]
            book = gerar_book_ofertas(
                candle=candle,
                tick_size=float(row["tick_size"]),
                niveis=8,
                seed=int(row["seed"]),
            )
            lado_fecho = "SELL" if qtd > 0 else "BUY"
            novos_trades = TraderSimEngine.executar_ordem_mercado(
                estado=estado,
                lado=lado_fecho,
                quantidade=abs(qtd),
                book=book,
                candle=candle,
                ticker=row["ticker"],
                contexto_extra=self._contexto_base(row, cursor_idx),
            )
            for t in novos_trades:
                t["motivo_saida"] = "flatten"
        novos_trades = self._enriquecer_trades(row, user_id, novos_trades, cursor_idx)
        self.repo.update_session_state(
            session_id=session_id,
            user_id=user_id,
            cursor_idx=cursor_idx,
            estado=estado,
            status=row["status"],
            novos_trades=novos_trades,
            candles=candles,
        )
        return self._montar_payload(row, estado, candles, user_id, ultimos_trades=novos_trades)

    def registrar_oportunidade(
        self,
        session_id: str,
        user_id: int,
        motivo: Optional[str] = None,
        motivo_texto: Optional[str] = None,
        quantidade_ref: int = 100,
    ) -> Dict[str, Any]:
        """Registra oportunidade avaliada e não operada, com contrafactual.

        Regra fixa declarada: long hipotético no best_ask atual, stop -1%,
        alvo +2%, horizonte de 20 candles. O replay fecha o contrafactual
        candle a candle; nada é operado de verdade.
        """
        row, estado, candles = self._carregar_sessao_e_dados(session_id, user_id)
        cursor_idx = int(row["cursor_idx"])
        candle = candles[cursor_idx - self._meta_replay(estado, candles)["base_idx"]]
        tick = float(row["tick_size"])
        book = gerar_book_ofertas(
            candle=candle, tick_size=tick, niveis=8, seed=int(row["seed"]),
            ordens_pendentes=estado.get("ordens_pendentes", []),
        )
        preco_ref = float(book.get("best_ask") or candle["close"])
        qtd_ref = max(1, min(int(quantidade_ref or 100), 1_000_000))
        contexto = contexto_de_candle_book(
            candle, book, self._contexto_base(row, cursor_idx, motivo, motivo_texto)
        )
        contexto["data_registro"] = datetime.fromtimestamp(
            int(candle.get("ts", 0) or 0), tz=timezone.utc
        ).date().isoformat()
        contexto["regra_contrafactual"] = (
            "long no best_ask, stop -1%, alvo +2%, horizonte 20 candles, stop antes do alvo"
        )
        opp_id = self.repo.criar_oportunidade({
            "session_id": session_id,
            "user_id": user_id,
            "ticker": row["ticker"],
            "modo_fonte": row["modo_fonte"],
            "timeframe": row["timeframe"],
            "cursor_idx": cursor_idx,
            "preco_referencia": preco_ref,
            "quantidade_ref": qtd_ref,
            "stop_ref": arredondar_tick(preco_ref * 0.99, tick),
            "alvo_ref": arredondar_tick(preco_ref * 1.02, tick),
            "horizonte_candles": 20,
            "motivo": normalizar_motivo(motivo),
            "contexto_json": json.dumps(contexto, ensure_ascii=False),
        })
        payload = self._montar_payload(row, estado, candles, user_id)
        payload["oportunidade_registrada"] = opp_id
        return payload

    def listar_sessoes(self, user_id: int, limit: int = 20) -> List[Dict[str, Any]]:
        return self.repo.list_sessions(user_id=user_id, limit=limit)

    @staticmethod
    def _book_simulado_snapshot(
        candles: List[Dict[str, Any]], cursor_idx: int, seed: int
    ) -> Dict[str, Any]:
        # Book sintetico calibrado pelos candles visiveis; rotulado simulacao.
        passos = gerar_passos_book(candles[: cursor_idx + 1], seed=seed, passos_por_candle=4)
        atual = passos[-1] if passos else {}
        return {**atual, "rotulo": ROTULO_SIMULACAO}

    def curso_estado(self, user_id: int) -> Dict[str, Any]:
        with self.repo._conn() as c:
            rows = c.execute(
                "SELECT licao_id FROM sim_curso_progresso WHERE user_id = ?",
                (int(user_id),),
            ).fetchall()
        concluidas = {r[0] for r in rows}
        licoes = licoes_publicas()
        for licao in licoes:
            licao["concluida"] = licao["id"] in concluidas
        return {"licoes": licoes, "concluidas": len(concluidas), "total": len(licoes)}

    def concluir_licao(self, user_id: int, licao_id: str, opcao: int) -> Dict[str, Any]:
        if not conferir_resposta(licao_id, opcao):
            return {"correta": False, **self.curso_estado(user_id)}
        with self.repo._conn() as c:
            c.execute(
                "INSERT OR IGNORE INTO sim_curso_progresso (user_id, licao_id, concluida_em) "
                "VALUES (?, ?, ?)",
                (int(user_id), licao_id, _agora_iso()),
            )
        return {"correta": True, **self.curso_estado(user_id)}

    def estudo_book(self, ticker: str = "BBAS3") -> Dict[str, Any]:
        ticker_norm = (ticker or "BBAS3").strip().upper()
        tabela, total_linhas = contar_candles_historicos(
            self.canonical_sqlite_path, ticker_norm
        )
        candles = carregar_candles_historicos(
            self.canonical_sqlite_path, ticker_norm, limit=500,
            offset=max(0, total_linhas - 500), tabela=tabela,
        )
        fonte = "candles diarios oficiais do banco (calibracao)"
        if len(candles) < 60:
            candles = gerar_candles_sinteticos(ticker_norm, "D1", qtd=500, seed=42)
            fonte = "candles sinteticos (sem historico suficiente no banco)"
        resultado = estudar_ml_book(candles, seed=42)
        resultado["ticker"] = ticker_norm
        resultado["fonte_calibracao"] = fonte
        return resultado
