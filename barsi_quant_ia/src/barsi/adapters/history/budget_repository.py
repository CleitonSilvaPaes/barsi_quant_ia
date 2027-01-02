"""Repositório de orçamento, despesas recorrentes e transações OFX persistidas.

Esta é a ÚNICA fonte da verdade para valores monetários mensais.
Regra permanente: NENHUM valor monetário mensal pode ser hardcoded no código.
Se o valor não existe em `recurring_expenses`, ele NÃO EXISTE.
"""

from __future__ import annotations

import os
import sqlite3
import json
import calendar
import threading
from datetime import datetime, timedelta
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

from barsi.domain.models import Position
from barsi.adapters.history.conexao import conexao as _conexao_reutilizada
from barsi.infra.logging import logger
from barsi.adapters.history.schema import (
    SCHEMA_VERSION,
    INIT_BUDGET_SCHEMA_SQL,
    DEFAULT_KEYWORDS,
    DEFAULT_BUDGET_SEEDS,
    DEFAULT_SYNTHETIC_CURVE_FACTORS,
    DEFAULT_SCHEDULER_DAYS,
    DEFAULT_SCHEDULER_HOURS,
    DEFAULT_NOTIFICATION_PREFS,
    VALID_ALERT_TYPES,
    VALID_CHART_TYPES,
    VALID_DATA_SOURCES,
    DEFAULT_GOAL_SEEDS,
)


@dataclass(frozen=True)
class RecurringExpense:
    category: str
    amount: float
    valid_from: str
    valid_to: Optional[str]
    source: str


def resolve_db_path(path: Optional[str] = None) -> str:
    """Resolve o caminho do SQLite com segurança para execução na raiz ou em subpastas."""
    from barsi.config import settings

    target = path if path is not None else settings.sqlite_db_path
    if os.path.isabs(target):
        return target
    if os.path.exists(target):
        return os.path.abspath(target)

    # Procura em subdiretório barsi_quant_ia
    sub_path = os.path.join("barsi_quant_ia", target.lstrip("./"))
    if os.path.exists(sub_path):
        return os.path.abspath(sub_path)

    # Procura no diretório pai
    parent_path = os.path.join("..", target.lstrip("./"))
    if os.path.exists(parent_path):
        return os.path.abspath(parent_path)

    return os.path.abspath(target)


def validate_target_month(target_month: Optional[str]) -> Optional[str]:
    """Valida e normaliza o parâmetro target_month.

    Formato esperado: 'YYYY-MM' (ex: '2026-11').
    Faixa aceita: Ano entre 2020 e 2100, Mês entre 01 e 12.
    Retorna None se target_month for nulo ou vazio.
    Levanta ValueError se o formato ou a data forem inválidos.
    """
    if target_month is None:
        return None
    val = target_month.strip()
    if not val:
        return None
    import re

    if not re.match(r"^\d{4}-\d{2}$", val):
        raise ValueError(f"target_month inválido: '{val}'. Formato esperado: YYYY-MM (ex: 2026-11).")
    ano, mes = int(val[:4]), int(val[5:7])
    if not (2020 <= ano <= 2100) or not (1 <= mes <= 12):
        raise ValueError(
            f"target_month fora de faixa: '{val}'. O ano deve estar entre 2020 e 2100 e mês entre 01 e 12."
        )
    return val


class BudgetRepository:
    """Leitura e escrita de orçamento no SQLite. Sem I/O de rede, sem dependência do Google Sheets."""

    # Filtro de tenant para a tabela `transacoes` (params: user_id, user_id)
    _TX_TENANT_SQL = "(user_id = ? OR (user_id IS NULL AND ? = 1))"

    def __init__(self, db_path: Optional[str] = None, user_id: int = 1):
        self.db_path = resolve_db_path(db_path)
        self.user_id = int(user_id or 1)
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_tables()

    @contextmanager
    def _conn(self):
        # Conexao reutilizada por thread: abrir conexao nova custava
        # ~9 ms por bloco na TV Box (medido em 2027-01-01).
        with _conexao_reutilizada(self.db_path) as conn:
            yield conn

    def get_schema_version(self) -> int:
        """Retorna a versão atual do schema SQLite (PRAGMA user_version)."""
        with self._conn() as conn:
            row = conn.execute("PRAGMA user_version").fetchone()
            return int(row[0]) if row else 0

    # ------------------------------------------------------------------ #
    # Historico de posicao por data (roadmap 2.5)
    # ------------------------------------------------------------------ #
    @staticmethod
    def _backfill_posicao_eventos(conn) -> int:
        """Base inicial honesta: posicao vigente de cada ticker vira um
        evento 'quantidade' na data de positions.updated_at (ultimo
        registro daquela quantidade no banco). Sem evento anterior
        conhecido, quantidade_delta fica NULL e nenhuma compra antiga
        e reconstruida. Idempotente: ticker que ja tem evento (de
        qualquer fonte) nao ganha base nova."""
        try:
            rows = conn.execute(
                """
                SELECT p.ticker, COALESCE(p.qtd_antes, 0) AS qtd,
                       COALESCE(p.user_id, 1) AS uid,
                       substr(COALESCE(p.updated_at, ''), 1, 10) AS data
                  FROM positions p
                 WHERE NOT EXISTS (
                       SELECT 1 FROM posicao_eventos e
                        WHERE e.user_id = COALESCE(p.user_id, 1)
                          AND e.ticker = UPPER(p.ticker))
                """
            ).fetchall()
        except Exception:
            return 0
        inseridos = 0
        for r in rows:
            ticker = str(r["ticker"]).strip().upper()
            data = str(r["data"] or "")
            try:
                datetime.strptime(data, "%Y-%m-%d")
            except ValueError:
                data = datetime.now().strftime("%Y-%m-%d")
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO posicao_eventos
                    (user_id, ticker, data, tipo, quantidade_delta,
                     quantidade_apos, fonte, nota, chave)
                VALUES (?, ?, ?, 'quantidade', NULL, ?, 'posicao_registrada',
                        ?, ?)
                """,
                (int(r["uid"]), ticker, data, int(r["qtd"]),
                 "quantidade vigente registrada na criacao do historico; "
                 "sem reconstrucao anterior",
                 f"base:{ticker}:{data}:{int(r['qtd'])}"),
            )
            inseridos += cur.rowcount
        return inseridos

    def _registrar_evento_posicao_conn(
        self, conn, ticker: str, tipo: str, quantidade_apos: int,
        data: Optional[str] = None, fonte: str = "manual",
        nota: Optional[str] = None, chave: Optional[str] = None,
    ) -> int:
        ticker = str(ticker).strip().upper()
        tipo = str(tipo).strip().lower()
        if tipo not in ("compra", "venda", "quantidade"):
            raise ValueError(f"tipo de evento invalido: {tipo!r}")
        qtd_apos = int(quantidade_apos)
        if qtd_apos < 0:
            raise ValueError("quantidade_apos nao pode ser negativa")
        data_evento = (data or datetime.now().strftime("%Y-%m-%d"))[:10]
        try:
            dt = datetime.strptime(data_evento, "%Y-%m-%d").date()
        except ValueError:
            raise ValueError(f"data invalida (esperado YYYY-MM-DD): {data!r}")
        if dt > datetime.now().date():
            raise ValueError("evento de posicao no futuro nao e registro, e previsao")
        anterior = conn.execute(
            """
            SELECT quantidade_apos FROM posicao_eventos
             WHERE user_id = ? AND ticker = ? AND data <= ?
             ORDER BY data DESC, id DESC LIMIT 1
            """,
            (self.user_id, ticker, data_evento),
        ).fetchone()
        delta = (qtd_apos - int(anterior["quantidade_apos"])
                 if anterior is not None else None)
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO posicao_eventos
                (user_id, ticker, data, tipo, quantidade_delta,
                 quantidade_apos, fonte, nota, chave)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (self.user_id, ticker, data_evento, tipo, delta, qtd_apos,
             str(fonte).strip() or "manual", nota, chave),
        )
        return cur.lastrowid if cur.rowcount else 0

    def registrar_evento_posicao(
        self, ticker: str, tipo: str, quantidade_apos: int,
        data: Optional[str] = None, fonte: str = "manual",
        nota: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Registra compra/venda/quantidade declarada, com fonte.

        A data pode ser a do pregao quando o investidor a declara
        (fonte 'manual_declarado'); sem data, vale a data do registro.
        Nao altera a posicao atual: evento e historico, posicao e a
        foto vigente; divergencia entre os dois aparece na cobertura.
        """
        with self._conn() as c:
            evento_id = self._registrar_evento_posicao_conn(
                c, ticker, tipo, quantidade_apos, data=data,
                fonte=fonte, nota=nota)
            row = c.execute(
                "SELECT * FROM posicao_eventos WHERE id = ? AND user_id = ?",
                (evento_id, self.user_id)).fetchone()
        return dict(row) if row else {}

    def quantidade_na_data(self, ticker: str, data: str) -> Optional[Dict[str, Any]]:
        """Quantidade registrada na data (ex.: data-com) ou None.

        None significa sem registro ate aquela data: quem chama deve
        declarar a limitacao, nao tratar como zero nem como atual.
        """
        with self._conn() as c:
            row = c.execute(
                """
                SELECT ticker, data, tipo, quantidade_apos, fonte
                  FROM posicao_eventos
                 WHERE user_id = ? AND ticker = ? AND data <= ?
                 ORDER BY data DESC, id DESC LIMIT 1
                """,
                (self.user_id, str(ticker).strip().upper(), str(data)[:10]),
            ).fetchone()
        if row is None:
            return None
        return {
            "ticker": row["ticker"],
            "quantidade": int(row["quantidade_apos"]),
            "data_evento": row["data"],
            "tipo": row["tipo"],
            "fonte": row["fonte"],
        }

    def tickers_com_historico_posicao(self) -> List[str]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT DISTINCT ticker FROM posicao_eventos "
                "WHERE user_id = ? ORDER BY ticker",
                (self.user_id,)).fetchall()
        return [r["ticker"] for r in rows]

    def cobertura_historico_posicao(self, limite_eventos: int = 30) -> Dict[str, Any]:
        """Cobertura do historico na carteira atual, com fonte por ticker."""
        posicoes = {p.ticker.upper(): int(p.qtd_antes or 0)
                    for p in self.load_positions()}
        with self._conn() as c:
            resumo = [dict(r) for r in c.execute(
                """
                SELECT ticker, COUNT(*) AS eventos, MIN(data) AS desde,
                       MAX(data) AS ultimo_evento
                  FROM posicao_eventos WHERE user_id = ?
                 GROUP BY ticker ORDER BY ticker
                """, (self.user_id,)).fetchall()]
            recentes = [dict(r) for r in c.execute(
                """
                SELECT ticker, data, tipo, quantidade_delta,
                       quantidade_apos, fonte, nota
                  FROM posicao_eventos WHERE user_id = ?
                 ORDER BY data DESC, id DESC LIMIT ?
                """, (self.user_id, int(limite_eventos))).fetchall()]
        por_ticker = []
        for item in resumo:
            atual = posicoes.get(item["ticker"])
            ultimo = self.quantidade_na_data(
                item["ticker"], datetime.now().strftime("%Y-%m-%d"))
            por_ticker.append({
                **item,
                "quantidade_atual": atual,
                "ultima_quantidade_registrada": (
                    ultimo["quantidade"] if ultimo else None),
                "ultima_fonte": ultimo["fonte"] if ultimo else None,
                "divergente": bool(
                    atual is not None and ultimo
                    and ultimo["quantidade"] != atual),
            })
        com_historico = [t for t in posicoes
                         if any(r["ticker"] == t for r in resumo)]
        return {
            "tickers_carteira": len(posicoes),
            "tickers_com_historico": len(com_historico),
            "eventos": sum(int(r["eventos"]) for r in resumo),
            "desde": min((r["desde"] for r in resumo), default=None),
            "por_ticker": por_ticker,
            "eventos_recentes": recentes,
            "nota": (
                "A reconciliacao usa a quantidade do ultimo evento ate a "
                "data-com, com a fonte declarada; sem evento ate a "
                "data-com, usa a quantidade atual com a limitacao "
                "declarada. A base inicial e a posicao vigente "
                "registrada, sem reconstruir compra antiga sem fonte."),
        }

    _init_feito: set = set()
    _init_lock = threading.Lock()

    def _init_tables(self) -> None:
        # Schema + seeds custavam ~89 ms por instancia na TV Box e o
        # repositorio e criado a cada requisicao. Uma vez por arquivo
        # (caminho+inode) por processo basta: troca de replica muda o
        # inode e reinicializa; versao divergente tambem.
        try:
            chave = (self.db_path, os.stat(self.db_path).st_ino)
        except OSError:
            chave = (self.db_path, 0)
        with BudgetRepository._init_lock:
            if chave in BudgetRepository._init_feito:
                with self._conn() as conn:
                    ver = conn.execute("PRAGMA user_version").fetchone()
                if ver and int(ver[0]) == SCHEMA_VERSION:
                    return
            self._init_tables_completo()
            BudgetRepository._init_feito.add(chave)

    def _init_tables_completo(self) -> None:
        with self._conn() as conn:
            prev_ver_row = conn.execute("PRAGMA user_version").fetchone()
            prev_ver = int(prev_ver_row[0]) if prev_ver_row else 0
            if 0 < prev_ver < SCHEMA_VERSION and os.path.exists(self.db_path) and not os.getenv("PYTEST_CURRENT_TEST"):
                backup_path = f"{self.db_path}.pre_v{SCHEMA_VERSION}.bak"
                try:
                    with sqlite3.connect(backup_path) as bkp_conn:
                        conn.backup(bkp_conn)
                    logger.info("sqlite_pre_migration_backup_created", from_version=prev_ver, to_version=SCHEMA_VERSION, path=backup_path)
                except Exception as exc:
                    logger.warning("sqlite_pre_migration_backup_failed", error=str(exc))

            conn.executescript(INIT_BUDGET_SCHEMA_SQL)
            try:
                # Migrações incrementais seguras e multi-tenancy
                cols_snap = [r["name"] for r in conn.execute("PRAGMA table_info(portfolio_snapshots)").fetchall()]
                if "setores_json" not in cols_snap:
                    conn.execute("ALTER TABLE portfolio_snapshots ADD COLUMN setores_json TEXT DEFAULT '{}'")
                if "user_id" not in cols_snap:
                    conn.execute("ALTER TABLE portfolio_snapshots ADD COLUMN user_id INTEGER DEFAULT 1")

                cols_pos = [r["name"] for r in conn.execute("PRAGMA table_info(positions)").fetchall()]
                if "teto_manual" not in cols_pos:
                    conn.execute("ALTER TABLE positions ADD COLUMN teto_manual INTEGER DEFAULT 0")
                if "custo_medio" not in cols_pos:
                    conn.execute("ALTER TABLE positions ADD COLUMN custo_medio REAL DEFAULT 0.0")
                if "user_id" not in cols_pos:
                    conn.execute("ALTER TABLE positions ADD COLUMN user_id INTEGER DEFAULT 1")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_positions_user_id ON positions(user_id)")

                cols_goals = [r["name"] for r in conn.execute("PRAGMA table_info(financial_goals)").fetchall()]
                if "user_id" not in cols_goals:
                    conn.execute("ALTER TABLE financial_goals ADD COLUMN user_id INTEGER DEFAULT 1")

                cols_tx = [r["name"] for r in conn.execute("PRAGMA table_info(transacoes)").fetchall()]
                if "user_id" not in cols_tx:
                    conn.execute("ALTER TABLE transacoes ADD COLUMN user_id INTEGER DEFAULT 1")
                if "feedback_usuario" not in cols_tx:
                    conn.execute("ALTER TABLE transacoes ADD COLUMN feedback_usuario TEXT")
                if "anomaly_score" not in cols_tx:
                    conn.execute("ALTER TABLE transacoes ADD COLUMN anomaly_score REAL")

                cols_rec = [r["name"] for r in conn.execute("PRAGMA table_info(recurring_expenses)").fetchall()]
                if "user_id" not in cols_rec:
                    conn.execute("ALTER TABLE recurring_expenses ADD COLUMN user_id INTEGER DEFAULT 1")

                cols_divs = [r["name"] for r in conn.execute("PRAGMA table_info(dividends_received)").fetchall()]
                if "user_id" not in cols_divs:
                    conn.execute("ALTER TABLE dividends_received ADD COLUMN user_id INTEGER DEFAULT 1")

                cols_dss = [r["name"] for r in conn.execute("PRAGMA table_info(dss_previsoes)").fetchall()]
                if cols_dss and "base_fonte" not in cols_dss:
                    conn.execute("ALTER TABLE dss_previsoes ADD COLUMN base_fonte TEXT")

                # Isolamento por usuario (revisao de seguranca 1.5):
                # artefato e alerta de tese ganham dono; legado = 1.
                for tabela in ("custom_artifacts", "thesis_alerts"):
                    cols = [r["name"] for r in conn.execute(
                        f"PRAGMA table_info({tabela})").fetchall()]
                    if cols and "user_id" not in cols:
                        conn.execute(
                            f"ALTER TABLE {tabela} "
                            "ADD COLUMN user_id INTEGER DEFAULT 1")
                # Snapshot era UNIQUE(data) global: um usuario
                # sobrescrevia o dia do outro. Rebuild p/ (data, dono).
                sql_snap = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' "
                    "AND name='portfolio_snapshots'").fetchone()
                if sql_snap and "UNIQUE(data_snapshot)" in (
                        sql_snap[0] or ""):
                    conn.execute(
                        "CREATE TABLE portfolio_snapshots_nova ("
                        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                        " data_snapshot TEXT NOT NULL,"
                        " patrimonio_total REAL NOT NULL DEFAULT 0,"
                        " cotas_totais INTEGER NOT NULL DEFAULT 0,"
                        " dividendos_mes REAL NOT NULL DEFAULT 0,"
                        " aporte_planejado REAL NOT NULL DEFAULT 0,"
                        " rentabilidade_mes REAL DEFAULT 0,"
                        " setores_json TEXT DEFAULT '{}',"
                        " user_id INTEGER DEFAULT 1,"
                        " created_at TEXT NOT NULL "
                        "DEFAULT (datetime('now')),"
                        " UNIQUE(data_snapshot, user_id))")
                    conn.execute(
                        "INSERT OR IGNORE INTO portfolio_snapshots_nova"
                        " (id, data_snapshot, patrimonio_total,"
                        " cotas_totais, dividendos_mes, aporte_planejado,"
                        " rentabilidade_mes, setores_json, user_id,"
                        " created_at) SELECT id, data_snapshot,"
                        " patrimonio_total, cotas_totais, dividendos_mes,"
                        " aporte_planejado, rentabilidade_mes,"
                        " setores_json, COALESCE(user_id, 1), created_at"
                        " FROM portfolio_snapshots")
                    conn.execute("DROP TABLE portfolio_snapshots")
                    conn.execute(
                        "ALTER TABLE portfolio_snapshots_nova "
                        "RENAME TO portfolio_snapshots")
            except Exception:
                pass

            self._backfill_posicao_eventos(conn)

            if prev_ver != SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")
        self.seed_default_categories()
        self.seed_default_keywords()
        self.seed_default_notification_prefs()
        self.seed_default_goals()

    DEFAULT_EXPENSE_CATEGORIES = [
        ("Moradia", "fixa"),
        ("Alimentação", "variavel"),
        ("Transporte", "variavel"),
        ("Saúde", "variavel"),
        ("Educação", "fixa"),
        ("Lazer", "variavel"),
        ("Tributos & Taxas", "tributo"),
        ("Reserva / RDB", "reserva"),
        ("Investimentos", "investimento"),
        ("Salário / Proventos", "entrada"),
        ("Despesas Variáveis", "variavel"),
        ("Cooperativa Ailos", "fixa"),
    ]

    def seed_default_categories(self) -> int:
        """Garante que as categorias de despesa padrão existam de forma idempotente."""
        inserted = 0
        with self._conn() as c:
            for name, kind in self.DEFAULT_EXPENSE_CATEGORIES:
                cur = c.execute(
                    """
                    INSERT OR IGNORE INTO expense_categories (name, kind, active)
                    VALUES (?, ?, 1)
                """,
                    (name, kind),
                )
                inserted += cur.rowcount
        return inserted

    def list_categories(self, active_only: bool = False) -> List[Dict[str, Any]]:
        """Retorna todas as categorias de despesa cadastradas."""
        query = "SELECT id, name, kind, active, created_at FROM expense_categories"
        if active_only:
            query += " WHERE active = 1"
        query += " ORDER BY name ASC"
        with self._conn() as c:
            rows = c.execute(query).fetchall()
            return [dict(r) for r in rows]

    def create_category(self, name: str, kind: str = "variavel") -> Dict[str, Any]:
        """Cria uma nova categoria de despesa."""
        name = name.strip()
        kind = kind.strip().lower()
        valid_kinds = {"fixa", "variavel", "tributo", "reserva", "investimento", "entrada"}
        if kind not in valid_kinds:
            kind = "variavel"
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO expense_categories (name, kind, active)
                VALUES (?, ?, 1)
            """,
                (name, kind),
            )
            row = c.execute(
                "SELECT id, name, kind, active, created_at FROM expense_categories WHERE name = ?", (name,)
            ).fetchone()
            return dict(row)

    def update_category(self, category_id: int, name: str, kind: str, active: bool = True) -> bool:
        """Atualiza nome, tipo ou status de uma categoria."""
        name = name.strip()
        kind = kind.strip().lower()
        valid_kinds = {"fixa", "variavel", "tributo", "reserva", "investimento", "entrada"}
        if kind not in valid_kinds:
            kind = "variavel"
        with self._conn() as c:
            cur = c.execute(
                """
                UPDATE expense_categories
                   SET name = ?, kind = ?, active = ?
                 WHERE id = ?
            """,
                (name, kind, 1 if active else 0, category_id),
            )
            return cur.rowcount > 0

    def delete_category(self, category_id: int) -> bool:
        """Exclui uma categoria de despesa pelo ID."""
        with self._conn() as c:
            cur = c.execute("DELETE FROM expense_categories WHERE id = ?", (category_id,))
            return cur.rowcount > 0

    def seed_default_keywords(self) -> int:
        """Popula a tabela category_keywords de forma estritamente idempotente."""
        inserted = 0
        with self._conn() as c:
            for kw, cat, bucket, prio in DEFAULT_KEYWORDS:
                cur = c.execute(
                    """
                    INSERT OR IGNORE INTO category_keywords (keyword, category, bucket, priority)
                    VALUES (?, ?, ?, ?)
                """,
                    (kw, cat, bucket, prio),
                )
                inserted += cur.rowcount
        return inserted

    def get_keywords(self) -> List[Tuple[str, str, str, int]]:
        """Retorna keywords ordenadas por prioridade decrescente e comprimento decrescente."""
        with self._conn() as c:
            rows = c.execute("""
                SELECT keyword, category, bucket, priority
                  FROM category_keywords
                 ORDER BY priority DESC, LENGTH(keyword) DESC
            """).fetchall()
            return [(r["keyword"], r["category"], r["bucket"], r["priority"]) for r in rows]

    def keywords_version(self) -> int:
        """Retorna uma chave de versão para invalidação de cache."""
        with self._conn() as c:
            row = c.execute("SELECT count(*), coalesce(max(id), 0) FROM category_keywords").fetchone()
            return int((row[0] or 0) + (row[1] or 0))

    def upsert_keyword(self, keyword: str, category: str, bucket: str = "variavel", priority: int = 100) -> None:
        """Insere ou atualiza uma palavra-chave para classificação automática de transações."""
        kw = keyword.strip().upper()
        with self._conn() as conn:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cat_keywords_kw ON category_keywords(keyword);")
            conn.execute(
                """
                INSERT INTO category_keywords (keyword, category, bucket, priority)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(keyword) DO UPDATE SET
                    category = excluded.category,
                    bucket = excluded.bucket,
                    priority = excluded.priority;
                """,
                (kw, category, bucket, priority),
            )
            conn.commit()

    def delete_keyword(self, keyword: str) -> bool:
        """Remove uma palavra-chave do banco."""
        kw = keyword.strip().upper()
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM category_keywords WHERE keyword = ?", (kw,))
            conn.commit()
            return cur.rowcount > 0

    def seed_defaults(self, seeds: Optional[List[Tuple[str, float, str, str]]] = None) -> int:
        """Popula as despesas recorrentes padrão de forma 100% idempotente.

        Prioridade de carregamento:
        1. Parâmetro explícito `seeds`.
        2. Arquivo JSON em `BARSI_SEEDS_JSON` ou `memory/seeds_local.json`.
        3. Constante `DEFAULT_BUDGET_SEEDS` como fallback sintético.
        """
        if seeds is None:
            custom_path = os.getenv("BARSI_SEEDS_JSON") or os.path.join(
                os.path.dirname(self.db_path), "seeds_local.json"
            )
            if os.path.exists(custom_path):
                try:
                    with open(custom_path, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                        if isinstance(loaded, list):
                            seeds = [(str(item[0]), float(item[1]), str(item[2]), str(item[3])) for item in loaded]
                except Exception as exc:
                    logger.warning("failed_loading_custom_seeds", path=custom_path, error=str(exc))

        target_seeds = seeds if seeds is not None else DEFAULT_BUDGET_SEEDS
        for cat, amt, dt, kind in target_seeds:
            self.upsert_recurring(cat, amt, dt, kind=kind, source="seed")
        return len(target_seeds)

    # ------------------------------------------------------------------ #
    # Leitura — substitui magic numbers hardcoded
    # ------------------------------------------------------------------ #
    def get_expense_amount(self, mes_ano: str, category: str) -> float:
        """Resolve o valor mensal de uma categoria.

        Prioridade:
        1. Snapshot conciliado (budget_entries) tem prioridade (dado real > estimado).
        2. Despesas recorrentes vigentes (recurring_expenses).
        """
        with self._conn() as c:
            # 1. Snapshot conciliado
            row = c.execute(
                """
                SELECT be.amount
                  FROM budget_entries be
                  JOIN expense_categories ec ON ec.id = be.category_id
                 WHERE ec.name = ? AND be.mes_ano = ?
                 LIMIT 1
            """,
                (category, mes_ano),
            ).fetchone()
            if row:
                return float(row["amount"])

            # 2. Recorrente vigente
            mes_iso = f"{mes_ano}-01"
            row = c.execute(
                """
                SELECT re.amount
                  FROM recurring_expenses re
                  JOIN expense_categories ec ON ec.id = re.category_id
                 WHERE ec.name = ?
                   AND re.valid_from <= ?
                   AND (re.valid_to IS NULL OR re.valid_to >= ?)
                 ORDER BY re.valid_from DESC
                 LIMIT 1
            """,
                (category, mes_iso, mes_iso),
            ).fetchone()
            if row:
                return float(row["amount"])

            return 0.0

    def get_all_expenses(self, mes_ano: str) -> Dict[str, float]:
        """Retorna {categoria: valor} para um mês em 1 query consolidada."""
        mes_iso = f"{mes_ano}-01"
        res: Dict[str, float] = {}
        with self._conn() as c:
            # 1. Despesas recorrentes vigentes
            rows_recurring = c.execute(
                """
                WITH latest AS (
                    SELECT re.category_id, re.amount,
                           ROW_NUMBER() OVER (PARTITION BY re.category_id
                                              ORDER BY re.valid_from DESC) AS rn
                      FROM recurring_expenses re
                     WHERE re.valid_from <= ?
                       AND (re.valid_to IS NULL OR re.valid_to >= ?)
                )
                SELECT ec.name, latest.amount
                  FROM latest
                  JOIN expense_categories ec ON ec.id = latest.category_id
                 WHERE latest.rn = 1
            """,
                (mes_iso, mes_iso),
            ).fetchall()
            for r in rows_recurring:
                res[r["name"]] = float(r["amount"])

            # 2. Snapshot conciliado do mês (budget_entries) sobrepõe (dado real > estimado)
            rows_snapshot = c.execute(
                """
                SELECT ec.name, be.amount
                  FROM budget_entries be
                  JOIN expense_categories ec ON ec.id = be.category_id
                 WHERE be.mes_ano = ?
            """,
                (mes_ano,),
            ).fetchall()
            for r in rows_snapshot:
                res[r["name"]] = float(r["amount"])

        return res

    # ------------------------------------------------------------------ #
    # Escrita — usada pelo migration script e pelo CLI `barsi budget set`
    # ------------------------------------------------------------------ #
    def upsert_recurring(
        self,
        category: str,
        amount: float,
        valid_from: str,
        valid_to: Optional[str] = None,
        kind: str = "fixa",
        source: str = "manual",
        notes: Optional[str] = None,
    ) -> None:
        """Cria/atualiza uma despesa recorrente de forma estritamente idempotente.

        Se já existir vigente no mesmo período, fecha a anterior em `valid_from - 1 dia`
        e faz upsert com ON CONFLICT(category_id, valid_from).
        """
        with self._conn() as c:
            c.execute(
                """INSERT OR IGNORE INTO expense_categories (name, kind)
                         VALUES (?, ?)""",
                (category, kind),
            )
            row = c.execute("SELECT id FROM expense_categories WHERE name = ?", (category,)).fetchone()
            cat_id = row["id"]

            # Fecha vigência anterior aberta (apenas se for anterior à data informada)
            c.execute(
                """
                UPDATE recurring_expenses
                   SET valid_to = date(?, '-1 day')
                 WHERE category_id = ? AND valid_to IS NULL AND valid_from < ?
            """,
                (valid_from, cat_id, valid_from),
            )

            c.execute(
                """
                INSERT INTO recurring_expenses
                    (category_id, amount, valid_from, valid_to, source, notes)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(category_id, valid_from) DO UPDATE SET
                    amount = excluded.amount,
                    valid_to = excluded.valid_to,
                    source = excluded.source,
                    notes = excluded.notes
            """,
                (cat_id, amount, valid_from, valid_to, source, notes),
            )
        logger.info("recurring_expense_upserted", category=category, amount=amount, valid_from=valid_from)

    def list_recurring(self) -> List[Dict[str, Any]]:
        """Lista todas as despesas recorrentes cadastradas."""
        with self._conn() as c:
            rows = c.execute("""
                SELECT re.id, ec.name as category, ec.kind, re.amount,
                       re.valid_from, re.valid_to, re.source, re.notes
                  FROM recurring_expenses re
                  JOIN expense_categories ec ON ec.id = re.category_id
                 ORDER BY ec.kind, ec.name, re.valid_from DESC
            """).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------ #
    # OFX → transações (persistência do extrato para não ser volátil)
    # ------------------------------------------------------------------ #
    def persist_transacoes(self, transacoes: Iterable[Any]) -> int:
        """Grava transações no SQLite com deduplicação rigorosa por (fitid, tipo, valor)."""
        inserted = 0
        with self._conn() as c:
            for t in transacoes:
                fitid = (
                    getattr(t, "id_transacao", None)
                    or getattr(t, "fitid", None)
                    or (t.get("id_transacao") or t.get("fitid") if isinstance(t, dict) else "")
                )
                data = getattr(t, "data", None) or (t.get("data") if isinstance(t, dict) else "")
                tipo = getattr(t, "tipo", None) or (t.get("tipo") if isinstance(t, dict) else "")
                valor = (
                    getattr(t, "valor", 0.0)
                    if hasattr(t, "valor")
                    else (t.get("valor", 0.0) if isinstance(t, dict) else 0.0)
                )
                descricao = getattr(t, "descricao", None) or (t.get("descricao") if isinstance(t, dict) else "")
                categoria = getattr(t, "categoria", None) or (
                    t.get("categoria", "Outros") if isinstance(t, dict) else "Outros"
                )
                ticker = getattr(t, "ticker_relacionado", None) or (
                    t.get("ticker_relacionado") if isinstance(t, dict) else None
                )
                origem = getattr(t, "origem", None) or (t.get("origem", "CONTA") if isinstance(t, dict) else "CONTA")

                cat_row = c.execute("SELECT id FROM expense_categories WHERE name = ?", (categoria,)).fetchone()
                cat_id = cat_row["id"] if cat_row else None

                cur = c.execute(
                    """
                    INSERT OR IGNORE INTO transacoes
                        (fitid, data, mes_ano, tipo, valor, descricao,
                         categoria, ticker, origem, categoria_id, user_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (fitid, data, data[:7] if data else "", tipo, valor, descricao, categoria, ticker, origem, cat_id, self.user_id),
                )
                inserted += cur.rowcount
        logger.info("transacoes_persisted", inserted=inserted)
        return inserted

    def record_budget_entry(self, mes_ano: str, category: str, amount: float, source: str = "ofx") -> None:
        """Registra snapshot mensal de orçamento."""
        with self._conn() as c:
            c.execute("""INSERT OR IGNORE INTO expense_categories (name, kind) VALUES (?, 'variavel')""", (category,))
            cat_row = c.execute("SELECT id FROM expense_categories WHERE name = ?", (category,)).fetchone()
            cat_id = cat_row["id"]

            c.execute(
                """
                INSERT INTO budget_entries (mes_ano, category_id, amount, source, updated_at)
                VALUES (?, ?, ?, ?, datetime('now'))
                ON CONFLICT(mes_ano, category_id) DO UPDATE SET
                    amount = excluded.amount,
                    source = excluded.source,
                    updated_at = datetime('now')
            """,
                (mes_ano, cat_id, amount, source),
            )

    # ------------------------------------------------------------------ #
    # Posições da Carteira (desacoplamento total do Google Sheets & Multi-tenancy)
    # ------------------------------------------------------------------ #
    def persist_positions(
        self, positions: List[Position], fonte: str = "registro_posicao",
    ) -> int:
        """Persiste posições com isolamento multi-tenancy.

        Mudanca de quantidade (ou primeiro registro do ticker) vira
        evento em posicao_eventos na data do registro, com a fonte de
        quem gravou; preco/teto sem mudanca de quantidade nao gera
        evento. A data e a do registro: compra antiga registrada hoje
        nao cobre data-com passada.
        """
        count = 0
        with self._conn() as c:
            for p in positions:
                anterior = c.execute(
                    "SELECT COALESCE(qtd_antes, 0) AS qtd FROM positions "
                    "WHERE UPPER(ticker) = UPPER(?) "
                    "AND (user_id = ? OR (user_id IS NULL AND ? = 1))",
                    (p.ticker.strip(), self.user_id, self.user_id),
                ).fetchone()
                c.execute(
                    "DELETE FROM positions WHERE UPPER(ticker) = UPPER(?) AND (user_id = ? OR (user_id IS NULL AND ? = 1))",
                    (p.ticker.strip(), self.user_id, self.user_id)
                )
                cur = c.execute(
                    """
                    INSERT INTO positions (
                        ticker, empresa, setor, qtd_antes, qtd_aporte,
                        preco_atual, div_proj, preco_teto, margem_seguranca,
                        feedback_usuario, insight_atual, teto_manual, custo_medio, user_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                """,
                    (
                        p.ticker.strip().upper(),
                        p.empresa,
                        p.setor,
                        p.qtd_antes,
                        p.qtd_aporte,
                        p.preco_atual,
                        p.div_proj,
                        p.preco_teto,
                        p.margem_seguranca,
                        p.feedback_usuario,
                        p.insight_atual,
                        1 if getattr(p, "teto_manual", False) else 0,
                        float(getattr(p, "custo_medio", 0.0) or 0.0),
                        self.user_id,
                    ),
                )
                count += cur.rowcount
                qtd_nova = int(p.qtd_antes or 0)
                if anterior is None:
                    self._registrar_evento_posicao_conn(
                        c, p.ticker, "quantidade", qtd_nova, fonte=fonte,
                        nota="primeiro registro da posicao")
                elif int(anterior["qtd"]) != qtd_nova:
                    self._registrar_evento_posicao_conn(
                        c, p.ticker,
                        "compra" if qtd_nova > int(anterior["qtd"]) else "venda",
                        qtd_nova, fonte=fonte)
        return count

    def save_positions(
        self, positions: List[Position], fonte: str = "registro_posicao",
    ) -> int:
        """Alias para persist_positions para compatibilidade de interface."""
        return self.persist_positions(positions, fonte=fonte)

    def delete_position(self, ticker: str) -> bool:
        """Exclui a posição do usuário atual e registra a saída no
        histórico (venda até zero na data do registro, fonte manual):
        sem isso, provento com data-com anterior à venda perderia a
        quantidade que tinha direito."""
        with self._conn() as c:
            anterior = c.execute(
                "SELECT COALESCE(qtd_antes, 0) AS qtd FROM positions "
                "WHERE UPPER(ticker) = UPPER(?) "
                "AND (user_id = ? OR (user_id IS NULL AND ? = 1))",
                (ticker.strip(), self.user_id, self.user_id),
            ).fetchone()
            cur = c.execute(
                "DELETE FROM positions WHERE UPPER(ticker) = UPPER(?) AND (user_id = ? OR (user_id IS NULL AND ? = 1))",
                (ticker.strip(), self.user_id, self.user_id)
            )
            c.execute("DELETE FROM sheets_positions_cache WHERE UPPER(ticker) = UPPER(?)", (ticker.strip(),))
            if cur.rowcount > 0 and anterior is not None:
                self._registrar_evento_posicao_conn(
                    c, ticker, "venda", 0, fonte="manual",
                    nota="posicao excluida da carteira")
            return cur.rowcount > 0

    def load_positions(self) -> List[Position]:
        """Carrega posições salvas no SQLite para restauração sem Google Sheets do usuário atual."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM positions WHERE (user_id = ? OR (user_id IS NULL AND ? = 1)) ORDER BY margem_seguranca DESC",
                (self.user_id, self.user_id)
            ).fetchall()
            positions = []
            for idx, r in enumerate(rows, start=10):
                teto_man = bool(r["teto_manual"]) if "teto_manual" in r.keys() else False
                c_medio = float(r["custo_medio"] or 0.0) if "custo_medio" in r.keys() else 0.0
                q_antes = r["qtd_antes"] or 0
                q_aporte = r["qtd_aporte"] or 0
                p_atual = float(r["preco_atual"] or 0.0)
                positions.append(
                    Position(
                        ticker=r["ticker"],
                        row_index=idx,
                        empresa=r["empresa"] or "",
                        setor=r["setor"] or "",
                        qtd_antes=q_antes,
                        qtd_aporte=q_aporte,
                        qtd_total=q_antes + q_aporte,
                        preco_atual=p_atual,
                        div_proj=float(r["div_proj"] or 0.0),
                        preco_teto=float(r["preco_teto"] or 0.0),
                        margem_seguranca=float(r["margem_seguranca"] or 0.0),
                        valor_total=round((q_antes + q_aporte) * p_atual, 2),
                        total_aporte=round(q_aporte * p_atual, 2),
                        feedback_usuario=r["feedback_usuario"] or "",
                        insight_atual=r["insight_atual"] or "",
                        teto_manual=teto_man,
                        custo_medio=c_medio,
                    )
                )
            return positions

    def reconcile_ofx_to_positions(self, resumos: Dict[str, Any], target_month: Optional[str] = None) -> int:
        """Concilia transações de aporte do OFX com as posições da carteira.

        Estratégia FITID-first:
        1. Persiste todas as transações dos resumos com `persist_transacoes` (INSERT OR IGNORE por FITID).
        2. Seleciona apenas transações pendentes (`categoria = 'Aporte Ações/FIIs' AND conciliado = 0`).
        3. Se `qtd_aporte > 0`: liquida a ordem em aberto (`qtd_antes += qtd_aporte`, `qtd_aporte = 0`).
        4. Se `qtd_aporte == 0` (compra direta):
           - Se todas as transações forem anteriores ao mês alvo `target_month` (ou mês mais recente
             do resumo), apenas marca os FITIDs como conciliados sem alterar `qtd_antes`.
           - Se for do mês alvo, estima `qtd_est = int(total_liquido // preco_atual)` e adiciona.
        5. Recalcula custo médio ponderado com valor líquido real (deduzindo refunds/CREDIT).
        6. Marca cada FITID processado individualmente como `conciliado = 1`.
        """
        target_month = validate_target_month(target_month)
        positions_list = self.load_positions()
        if not positions_list:
            return 0

        # 1. Garante que todas as transações dos resumos sejam persistidas no SQLite.
        todas_transacoes = []
        for mes, resumo in resumos.items():
            txs = getattr(resumo, "transacoes", None)
            if txs:
                todas_transacoes.extend(txs)
            else:
                # Suporte a resumos sintéticos ou mocks que fornecem apenas detalhes_ativos
                detalhes = getattr(resumo, "detalhes_ativos", None)
                if detalhes is None and isinstance(resumo, dict):
                    detalhes = resumo.get("detalhes_ativos", {})
                if isinstance(detalhes, dict):
                    for tk_synth, val_synth in detalhes.items():
                        v_flt = float(val_synth or 0.0)
                        if v_flt > 0:
                            todas_transacoes.append(
                                {
                                    "id_transacao": f"SYNTH_{tk_synth.upper()}_{mes}",
                                    "data": f"{mes}-01",
                                    "tipo": "DEBIT",
                                    "valor": -abs(v_flt),
                                    "descricao": f"Aporte {tk_synth.upper()}",
                                    "categoria": "Aporte Ações/FIIs",
                                    "ticker_relacionado": tk_synth.upper(),
                                    "origem": "OFX_SYNTH",
                                }
                            )

        if todas_transacoes:
            self.persist_transacoes(todas_transacoes)

        # 2. Busca todas as transações de aporte PENDENTES (conciliado = 0)
        with self._conn() as c:
            pendentes = c.execute(
                """
                SELECT fitid, ticker, mes_ano, tipo, valor
                  FROM transacoes
                 WHERE categoria = 'Aporte Ações/FIIs'
                   AND conciliado = 0
                   AND ticker IS NOT NULL
                   AND ticker != ''
                   AND (user_id = ? OR (user_id IS NULL AND ? = 1))
                """,
                (self.user_id, self.user_id),
            ).fetchall()

        if not pendentes:
            return 0

        # 3. Agrupa transações pendentes por ticker
        txs_por_ticker: Dict[str, List[Dict[str, Any]]] = {}
        for row in pendentes:
            tk = row["ticker"].upper().strip()
            txs_por_ticker.setdefault(tk, []).append(
                {
                    "fitid": row["fitid"],
                    "mes_ano": row["mes_ano"],
                    "tipo": row["tipo"],
                    "valor": float(row["valor"]),
                }
            )

        positions = {p.ticker.upper(): p for p in positions_list}
        updated_tickers = set()

        from datetime import datetime

        mes_atual = datetime.now().strftime("%Y-%m")
        meses_resumo = [k for k in resumos.keys() if k]
        # target_month explícito tem prioridade; senão, adota o mês mais recente do lote ou corrente
        mes_alvo = target_month or (max([mes_atual] + meses_resumo) if meses_resumo else mes_atual)

        fitids_to_mark_conciliated = []

        for tk, transacoes in txs_por_ticker.items():
            if tk not in positions:
                continue

            p = positions[tk]
            # Valor líquido real: compras (DEBIT) somam; estornos/ajustes (CREDIT) abatem
            total_valor = sum(
                abs(t["valor"]) if (t["tipo"] == "DEBIT" or t["valor"] < 0) else -abs(t["valor"]) for t in transacoes
            )
            total_valor = round(total_valor, 2)
            if total_valor <= 0:
                fitids_to_mark_conciliated.extend(t["fitid"] for t in transacoes)
                continue

            qtd_adicionada = 0
            if p.qtd_aporte > 0:
                # 1. Ordem programada liquidada
                qtd_adicionada = p.qtd_aporte
                p.qtd_antes += p.qtd_aporte
                p.qtd_aporte = 0
            else:
                # 2. Compra direta: se todas as transações forem de meses anteriores a mes_alvo,
                # são aportes históricos passados que já estão consolidados em qtd_antes!
                if all(t["mes_ano"] < mes_alvo for t in transacoes):
                    fitids_to_mark_conciliated.extend(t["fitid"] for t in transacoes)
                    continue

                if p.preco_atual > 0:
                    qtd_est = int(total_valor // p.preco_atual)
                    if qtd_est > 0:
                        p.qtd_antes += qtd_est
                        qtd_adicionada = qtd_est

            # Atualização de Custo Médio Ponderado:
            if qtd_adicionada > 0 and total_valor > 0 and p.qtd_antes > 0:
                qtd_anterior = p.qtd_antes - qtd_adicionada
                if qtd_anterior > 0:
                    if p.custo_medio and p.custo_medio > 0:
                        custo_antigo = p.custo_medio
                    else:
                        custo_antigo = p.preco_atual
                        logger.warning(
                            "reconcile_custo_medio_zero_fallback",
                            ticker=tk,
                            qtd_anterior=qtd_anterior,
                            preco_proxy=p.preco_atual,
                        )
                    novo_custo = (qtd_anterior * custo_antigo + total_valor) / p.qtd_antes
                    p.custo_medio = round(novo_custo, 2)
                else:
                    p.custo_medio = round(total_valor / qtd_adicionada, 2)

            p.qtd_total = p.qtd_antes + p.qtd_aporte
            p.valor_total = round(p.qtd_total * p.preco_atual, 2)
            p.total_aporte = round(p.qtd_aporte * p.preco_atual, 2)
            updated_tickers.add(tk)
            fitids_to_mark_conciliated.extend(t["fitid"] for t in transacoes)

        # 4. Marca cada FITID individualmente como conciliado no SQLite
        if fitids_to_mark_conciliated:
            with self._conn() as c:
                for fid in fitids_to_mark_conciliated:
                    c.execute(
                        "UPDATE transacoes SET conciliado = 1 "
                        "WHERE fitid = ? AND (user_id = ? OR "
                        "(user_id IS NULL AND ? = 1))",
                        (fid, self.user_id, self.user_id),
                    )

        if updated_tickers:
            self.save_positions(list(positions.values()), fonte="ofx")
            logger.info("ofx_positions_reconciled", count=len(updated_tickers), tickers=list(updated_tickers))

        return len(updated_tickers)

    # =========================================================================
    # Preferências de Notificação Proativa
    # =========================================================================

    def seed_default_notification_prefs(self) -> int:
        """Inicializa as preferências padrão de notificação de forma idempotente."""
        inserted = 0
        with self._conn() as c:
            for alert_type, enabled in DEFAULT_NOTIFICATION_PREFS:
                cur = c.execute(
                    "INSERT OR IGNORE INTO notification_preferences (alert_type, enabled) VALUES (?, ?)",
                    (alert_type, enabled),
                )
                inserted += cur.rowcount
        return inserted

    def is_notification_enabled(self, alert_type: str) -> bool:
        """Default = True se a preferência não existir (fail-open, para não quebrar quem nunca configurou)."""
        with self._conn() as c:
            row = c.execute(
                "SELECT enabled FROM notification_preferences WHERE alert_type = ?",
                (alert_type,),
            ).fetchone()
        return True if row is None else bool(row["enabled"])

    def set_notification_enabled(self, alert_type: str, enabled: bool, updated_by: Optional[str] = None) -> None:
        """Ativa ou desativa um tipo de notificação específico."""
        if alert_type not in VALID_ALERT_TYPES:
            raise ValueError(f"alert_type inválido: '{alert_type}'. Válidos: {sorted(VALID_ALERT_TYPES)}")
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO notification_preferences (alert_type, enabled, updated_at, updated_by)
                VALUES (?, ?, datetime('now'), ?)
                ON CONFLICT(alert_type) DO UPDATE SET
                    enabled    = excluded.enabled,
                    updated_at = datetime('now'),
                    updated_by = excluded.updated_by
            """,
                (alert_type, 1 if enabled else 0, updated_by),
            )

    def set_all_notifications_enabled(self, enabled: bool, updated_by: Optional[str] = None) -> int:
        """Ativa ou desativa globalmente todos os tipos de notificação."""
        with self._conn() as c:
            cur = c.execute(
                "UPDATE notification_preferences SET enabled = ?, updated_at = datetime('now'), updated_by = ?",
                (1 if enabled else 0, updated_by),
            )
            return cur.rowcount

    def list_notification_preferences(self) -> List[Dict[str, Any]]:
        """Lista todas as preferências de notificação cadastradas."""
        self.seed_default_notification_prefs()
        with self._conn() as c:
            rows = c.execute(
                "SELECT alert_type, enabled, updated_at, updated_by FROM notification_preferences ORDER BY alert_type"
            ).fetchall()
        return [dict(r) for r in rows]

    def should_notify(self, ticker: str, alert_type: str = "margem_20") -> bool:
        """Deduplica notificações: respeita preferências proativas e limita a 1 envio por ticker/tipo por dia."""
        # 1. Preferência primeiro (se desabilitado, NÃO registra no log — não polui o histórico)
        if not self.is_notification_enabled(alert_type):
            return False
        # 2. Dedup diário
        with self._conn() as c:
            row = c.execute(
                "SELECT 1 FROM notification_log WHERE ticker=? AND alert_type=? AND sent_date=date('now')",
                (ticker, alert_type),
            ).fetchone()
            if row:
                return False
            c.execute(
                "INSERT OR IGNORE INTO notification_log (ticker, alert_type, sent_date) VALUES (?, ?, date('now'))",
                (ticker, alert_type),
            )
            return True

    # =========================================================================
    # Scheduler de Execução Automática (Abordagem C - Híbrida)
    # =========================================================================

    def get_scheduler_config(self) -> Dict[str, Any]:
        """Obtém configuração singleton do scheduler (id=1). Cria com valores padrão se não existir."""
        with self._conn() as c:
            row = c.execute("SELECT * FROM scheduler_config WHERE id = 1").fetchone()
            if row is None:
                c.execute(
                    "INSERT INTO scheduler_config (id, days_of_week, hours, minute) VALUES (1, ?, ?, 0)",
                    (DEFAULT_SCHEDULER_DAYS, DEFAULT_SCHEDULER_HOURS),
                )
                row = c.execute("SELECT * FROM scheduler_config WHERE id = 1").fetchone()
        return dict(row)

    def update_scheduler_config(
        self,
        *,
        enabled: Optional[bool] = None,
        days_of_week: Optional[str] = None,
        hours: Optional[str] = None,
        minute: Optional[int] = None,
        updated_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Atualização parcial das configurações do scheduler com validações rigorosas."""
        if days_of_week is not None:
            try:
                parsed = sorted({int(x) for x in str(days_of_week).split(",") if x.strip()})
            except ValueError:
                raise ValueError("days_of_week deve ser CSV de inteiros 1-7")
            if not parsed or any(d < 1 or d > 7 for d in parsed):
                raise ValueError("days_of_week fora de 1..7")
            days_of_week = ",".join(str(d) for d in parsed)

        if hours is not None:
            try:
                parsed_h = sorted({int(x) for x in str(hours).split(",") if x.strip()})
            except ValueError:
                raise ValueError("hours deve ser CSV de inteiros 0-23")
            if not parsed_h or any(h < 0 or h > 23 for h in parsed_h):
                raise ValueError("hours fora de 0..23")
            hours = ",".join(str(h) for h in parsed_h)

        if minute is not None and (minute < 0 or minute > 59):
            raise ValueError("minute deve estar entre 0 e 59")

        self.get_scheduler_config()  # garante linha existente
        with self._conn() as c:
            c.execute(
                """
                UPDATE scheduler_config
                   SET enabled      = COALESCE(?, enabled),
                       days_of_week = COALESCE(?, days_of_week),
                       hours        = COALESCE(?, hours),
                       minute       = COALESCE(?, minute),
                       updated_at   = datetime('now'),
                       updated_by   = COALESCE(?, updated_by)
                 WHERE id = 1
            """,
                (
                    None if enabled is None else (1 if enabled else 0),
                    days_of_week,
                    hours,
                    minute,
                    updated_by,
                ),
            )
        return self.get_scheduler_config()

    def is_run_due(self, now: Optional[datetime] = None) -> Tuple[bool, str]:
        """Retorna (deve_rodar, razão). Sem side-effects de I/O de rede."""
        cfg = self.get_scheduler_config()
        if not cfg["enabled"]:
            return False, "disabled"

        now = now or datetime.now()
        iso_dow = now.isoweekday()  # 1=Seg..7=Dom
        days_set = {int(x) for x in str(cfg["days_of_week"]).split(",") if x.strip()}
        if iso_dow not in days_set:
            return False, "outside_days"

        hours_set = {int(x) for x in str(cfg["hours"]).split(",") if x.strip()}
        if now.hour not in hours_set:
            return False, "outside_hours"

        # Tolerância de 7 min (systemd dispara a cada 5 min, acomoda latência)
        if abs(now.minute - cfg["minute"]) > 7:
            return False, "outside_window"

        # Dedup: se rodou nos últimos 20 min, não roda de novo
        with self._conn() as c:
            if now is not None:
                cutoff = (now - timedelta(minutes=20)).isoformat(sep=" ")
                row = c.execute(
                    "SELECT 1 FROM runs WHERE datetime(timestamp) >= datetime(?) LIMIT 1",
                    (cutoff,),
                ).fetchone()
            else:
                row = c.execute(
                    "SELECT 1 FROM runs WHERE datetime(timestamp) >= datetime('now', '-20 minutes') LIMIT 1"
                ).fetchone()
            if row:
                return False, "already_ran_recently"

        return True, "due"

    def next_scheduled_run(self, now: Optional[datetime] = None) -> Optional[str]:
        """Retorna string ISO do próximo slot programado, ou None se desabilitado."""
        cfg = self.get_scheduler_config()
        if not cfg["enabled"]:
            return None
        now = now or datetime.now()
        hours = sorted({int(x) for x in str(cfg["hours"]).split(",") if x.strip()})
        days = sorted({int(x) for x in str(cfg["days_of_week"]).split(",") if x.strip()})
        if not hours or not days:
            return None

        minute = cfg.get("minute", 0) or 0
        for delta_days in range(8):
            d = now + timedelta(days=delta_days)
            if d.isoweekday() not in days:
                continue
            for h in hours:
                candidate = d.replace(hour=h, minute=minute, second=0, microsecond=0)
                if candidate > now:
                    return candidate.isoformat()
        return None

    def save_portfolio_snapshot(
        self,
        data_snapshot: str,
        patrimonio_total: float,
        cotas_totais: int,
        dividendos_mes: float = 0.0,
        aporte_planejado: float = 0.0,
        rentabilidade_mes: float = 0.0,
        setores_json: Optional[str] = None,
    ) -> None:
        """Salva ou atualiza o snapshot de patrimônio para uma data (YYYY-MM-DD)."""
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO portfolio_snapshots
                (data_snapshot, patrimonio_total, cotas_totais, dividendos_mes, aporte_planejado, rentabilidade_mes, setores_json, user_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(data_snapshot, user_id) DO UPDATE SET
                    patrimonio_total = excluded.patrimonio_total,
                    cotas_totais = excluded.cotas_totais,
                    dividendos_mes = excluded.dividendos_mes,
                    aporte_planejado = excluded.aporte_planejado,
                    rentabilidade_mes = excluded.rentabilidade_mes,
                    setores_json = COALESCE(excluded.setores_json, portfolio_snapshots.setores_json),
                    created_at = datetime('now')
            """,
                (
                    data_snapshot,
                    patrimonio_total,
                    cotas_totais,
                    dividendos_mes,
                    aporte_planejado,
                    rentabilidade_mes,
                    setores_json or "{}",
                    self.user_id,
                ),
            )

    def get_portfolio_snapshots(self, limit_months: int = 12) -> List[Dict[str, Any]]:
        """Retorna os snapshots mais recentes, ordenados por data crescente."""
        with self._conn() as c:
            rows = c.execute(
                """
                SELECT data_snapshot, patrimonio_total, cotas_totais, dividendos_mes, aporte_planejado, rentabilidade_mes, setores_json
                FROM (
                    SELECT data_snapshot, patrimonio_total, cotas_totais, dividendos_mes, aporte_planejado, rentabilidade_mes, setores_json
                    FROM portfolio_snapshots
                    WHERE (user_id = ? OR (user_id IS NULL AND ? = 1))
                    ORDER BY data_snapshot DESC
                    LIMIT ?
                )
                ORDER BY data_snapshot ASC
            """,
                (self.user_id, self.user_id, limit_months),
            ).fetchall()
            result = []
            for r in rows:
                item = dict(r)
                if item.get("setores_json"):
                    try:
                        item["setores"] = json.loads(item["setores_json"])
                    except Exception:
                        item["setores"] = {}
                else:
                    item["setores"] = {}
                result.append(item)
            return result

    def seed_initial_snapshots_if_empty(
        self, current_patrimonio: float, current_cotas: int, setores_dict: Optional[Dict[str, float]] = None
    ) -> None:
        """Gera histórico inicial coerente dos últimos 6 meses com datas dinâmicas se a tabela tiver poucos registros."""
        with self._conn() as c:
            count = c.execute(
                "SELECT COUNT(*) FROM portfolio_snapshots "
                "WHERE (user_id = ? OR (user_id IS NULL AND ? = 1))",
                (self.user_id, self.user_id)).fetchone()[0]
            if count >= 6 or current_patrimonio <= 0:
                return

            hoje = datetime.now()
            setores_base = setores_dict or {}
            factors = DEFAULT_SYNTHETIC_CURVE_FACTORS
            for i, factor in enumerate(factors):
                months_ago = 5 - i
                year = hoje.year
                month = hoje.month - months_ago
                while month <= 0:
                    month += 12
                    year -= 1

                if months_ago == 0:
                    dt_str = hoje.strftime("%Y-%m-%d")
                else:
                    last_day = calendar.monthrange(year, month)[1]
                    dt_str = f"{year:04d}-{month:02d}-{last_day:02d}"

                pat = round(current_patrimonio * factor, 2)
                cotas = int(current_cotas * factor)
                div = round(pat * 0.006, 2)
                ap = round(800.0 + (i * 40.0), 2)

                month_setores = {k: round(v * factor, 2) for k, v in setores_base.items()} if setores_base else {}
                sec_json = json.dumps(month_setores, ensure_ascii=False)

                c.execute(
                    """
                    INSERT INTO portfolio_snapshots
                    (data_snapshot, patrimonio_total, cotas_totais, dividendos_mes, aporte_planejado, rentabilidade_mes, setores_json, user_id)
                    VALUES (?, ?, ?, ?, ?, 0.0, ?, ?)
                    ON CONFLICT(data_snapshot, user_id) DO UPDATE SET
                        patrimonio_total = excluded.patrimonio_total,
                        cotas_totais = excluded.cotas_totais,
                        setores_json = COALESCE(excluded.setores_json, portfolio_snapshots.setores_json)
                """,
                    (dt_str, pat, cotas, div, ap, sec_json, self.user_id),
                )

    def update_insight_feedback(self, ticker: str, feedback: str) -> None:
        """Atualiza o feedback do usuário na tabela positions e no último registro de historico_analises."""
        with self._conn() as c:
            c.execute(
                "UPDATE positions SET feedback_usuario = ?, "
                "updated_at = datetime('now') WHERE ticker = ? "
                "AND (user_id = ? OR (user_id IS NULL AND ? = 1))",
                (feedback, ticker, self.user_id, self.user_id),
            )
            try:
                c.execute(
                    """
                    UPDATE historico_analises 
                    SET feedback_usuario = ? 
                    WHERE id = (
                        SELECT id FROM historico_analises WHERE ticker = ? ORDER BY id DESC LIMIT 1
                    )
                """,
                    (feedback, ticker),
                )
            except sqlite3.OperationalError:
                pass

    def save_price_history(self, ticker: str, data_pregao: str, preco_fechamento: float, volume: float = 0.0) -> None:
        """Salva a cotação histórica de fechamento de um pregão."""
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO price_history (ticker, data_pregao, preco_fechamento, volume)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(ticker, data_pregao) DO UPDATE SET
                    preco_fechamento = excluded.preco_fechamento,
                    volume = excluded.volume
            """,
                (ticker, data_pregao, preco_fechamento, volume),
            )

    def get_price_history(self, ticker: str, limit_days: int = 90) -> List[Dict[str, Any]]:
        """Retorna as cotações históricas dos últimos N pregões."""
        with self._conn() as c:
            rows = c.execute(
                """
                SELECT ticker, data_pregao, preco_fechamento, volume
                FROM (
                    SELECT ticker, data_pregao, preco_fechamento, volume
                    FROM price_history
                    WHERE ticker = ?
                    ORDER BY data_pregao DESC
                    LIMIT ?
                )
                ORDER BY data_pregao ASC
            """,
                (ticker, limit_days),
            ).fetchall()
            return [dict(r) for r in rows]

    def sync_yfinance_history(self, tickers: Optional[List[str]] = None) -> int:
        """Baixa o histórico diário real via yfinance e persiste no SQLite."""
        if not tickers:
            positions = self.load_positions()
            tickers = (
                [p.ticker for p in positions]
                if positions
                else ["BBAS3", "SAPR4", "BBSE3", "MXRF11", "PETR4", "KNCR11", "ITUB4", "HGCR11", "XPLG11", "CMIG4"]
            )

        import yfinance as yf

        total_records = 0
        with self._conn() as c:
            for t in tickers:
                symbol = f"{t}.SA" if not t.endswith(".SA") else t
                try:
                    stock = yf.Ticker(symbol)
                    hist = stock.history(period="1y", timeout=15)
                    if hist is None or hist.empty:
                        continue
                    clean_ticker = t.replace(".SA", "")
                    for dt, row in hist.iterrows():
                        dt_str = dt.strftime("%Y-%m-%d")
                        close_price = round(float(row["Close"]), 2)
                        vol = float(row.get("Volume", 0.0))
                        c.execute(
                            """
                            INSERT INTO price_history (ticker, data_pregao, preco_fechamento, volume)
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(ticker, data_pregao) DO UPDATE SET
                                preco_fechamento = excluded.preco_fechamento,
                                volume = excluded.volume
                        """,
                            (clean_ticker, dt_str, close_price, vol),
                        )
                        total_records += 1
                except Exception as e:
                    logger.warn("yfinance_history_sync_error", ticker=t, error=str(e))
        return total_records

    def build_real_portfolio_snapshots(self, limit_months: int = 12) -> List[Dict[str, Any]]:
        """Gera a curva patrimonial real dos últimos N meses combinando cotas e preços reais do pregão."""
        positions = self.load_positions()
        if not positions:
            return self.get_portfolio_snapshots(limit_months)

        soma_pat = sum((p.qtd_antes or 0) * (p.preco_atual or 0.0) for p in positions)
        soma_cotas = sum(p.qtd_antes or 0 for p in positions)
        setores_base = {}
        for p in positions:
            sec = p.setor or "B.E.S.T."
            setores_base[sec] = round(setores_base.get(sec, 0.0) + (p.qtd_antes or 0) * (p.preco_atual or 0.0), 2)

        with self._conn() as c:
            # Obtém as datas de fechamento dos meses mais recentes do price_history
            dates = c.execute(
                """
                SELECT DISTINCT strftime('%Y-%m', data_pregao) as ym, MAX(data_pregao) as end_date
                FROM price_history
                GROUP BY ym
                ORDER BY end_date DESC
                LIMIT ?
            """,
                (limit_months,),
            ).fetchall()
            dates = list(reversed(dates))

            if not dates or len(dates) < 3:
                if soma_pat > 0 and len(positions) > 0:
                    self.seed_initial_snapshots_if_empty(round(soma_pat, 2), soma_cotas, setores_base)
                    return self.get_portfolio_snapshots(limit_months)
                return []

            # Quando há histórico real suficiente (>= 3 meses), limpa snapshots anteriores para reconstrução canônica
            c.execute(
                "DELETE FROM portfolio_snapshots "
                "WHERE (user_id = ? OR (user_id IS NULL AND ? = 1))",
                (self.user_id, self.user_id))

            for d in dates:
                dt_str = d["end_date"]
                soma_pat_m = 0.0
                soma_cotas_m = 0
                month_setores = {}
                for p in positions:
                    row_p = c.execute(
                        "SELECT preco_fechamento FROM price_history WHERE ticker = ? AND data_pregao <= ? ORDER BY data_pregao DESC LIMIT 1",
                        (p.ticker, dt_str),
                    ).fetchone()
                    preco = float(row_p["preco_fechamento"]) if row_p else p.preco_atual
                    val = (p.qtd_antes or 0) * preco
                    soma_pat_m += val
                    soma_cotas_m += p.qtd_antes or 0
                    sec = p.setor or "B.E.S.T."
                    month_setores[sec] = round(month_setores.get(sec, 0.0) + val, 2)

                if soma_pat_m > 0:
                    c.execute(
                        """
                        INSERT INTO portfolio_snapshots
                        (data_snapshot, patrimonio_total, cotas_totais, dividendos_mes, aporte_planejado, rentabilidade_mes, setores_json, user_id)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(data_snapshot, user_id) DO UPDATE SET
                            patrimonio_total = excluded.patrimonio_total,
                            cotas_totais = excluded.cotas_totais,
                            dividendos_mes = excluded.dividendos_mes,
                            aporte_planejado = excluded.aporte_planejado,
                            rentabilidade_mes = excluded.rentabilidade_mes,
                            setores_json = COALESCE(excluded.setores_json, portfolio_snapshots.setores_json),
                            created_at = datetime('now')
                    """,
                        (
                            dt_str,
                            round(soma_pat_m, 2),
                            soma_cotas_m,
                            round(soma_pat_m * 0.009, 2),
                            1000.0,
                            0.0,
                            json.dumps(month_setores, ensure_ascii=False),
                            self.user_id,
                        ),
                    )

            rows = c.execute(
                """
                SELECT * FROM (
                    SELECT * FROM portfolio_snapshots
                    WHERE (user_id = ? OR (user_id IS NULL AND ? = 1))
                    ORDER BY data_snapshot DESC
                    LIMIT ?
                )
                ORDER BY data_snapshot ASC
            """,
                (self.user_id, self.user_id, limit_months),
            ).fetchall()

            snaps = []
            for r in rows:
                item = dict(r)
                if item.get("setores_json"):
                    try:
                        item["setores"] = json.loads(item["setores_json"])
                    except Exception:
                        item["setores"] = {}
                else:
                    item["setores"] = {}
                snaps.append(item)
            return snaps

    # ------------------------------------------------------------------ #
    # Outbox Pattern: Writes pendentes para o Google Sheets
    # ------------------------------------------------------------------ #
    def record_pending_sheets_write(self, ticker: str, payload: Dict[str, Any]) -> int:
        """Enfileira uma escrita para o Google Sheets quando a rede ou API estiver indisponível."""
        payload_str = json.dumps(payload, ensure_ascii=False)
        with self._conn() as c:
            cur = c.execute(
                """
                INSERT INTO pending_sheets_writes (ticker, payload_json)
                VALUES (?, ?)
            """,
                (ticker, payload_str),
            )
            logger.info("pending_sheets_write_recorded", ticker=ticker, write_id=cur.lastrowid)
            return cur.lastrowid

    def get_pending_sheets_writes(self) -> List[Dict[str, Any]]:
        """Retorna todas as escritas pendentes para o Google Sheets."""
        with self._conn() as c:
            rows = c.execute("""
                SELECT id, ticker, payload_json, created_at, retry_count
                  FROM pending_sheets_writes
                 ORDER BY id ASC
            """).fetchall()
            result = []
            for r in rows:
                item = dict(r)
                try:
                    item["payload"] = json.loads(item["payload_json"])
                except Exception:
                    item["payload"] = {}
                result.append(item)
            return result

    def clear_pending_sheets_write(self, write_id: int) -> None:
        """Remove escrita pendente após sucesso no espelhamento para o Sheets."""
        with self._conn() as c:
            c.execute("DELETE FROM pending_sheets_writes WHERE id = ?", (write_id,))

    def increment_pending_sheets_retry(self, write_id: int) -> None:
        """Incrementa contador de tentativas de escrita pendente."""
        with self._conn() as c:
            c.execute("UPDATE pending_sheets_writes SET retry_count = retry_count + 1 WHERE id = ?", (write_id,))

    # ------------------------------------------------------------------ #
    # Cache Persistente em SQLite das posições do Google Sheets
    # ------------------------------------------------------------------ #
    def save_sheets_positions_cache(self, positions: List[Position], ttl_seconds: int = 60) -> None:
        """Salva posições do Sheets em cache SQLite com validade definida."""
        expires_at = (datetime.now() + timedelta(seconds=ttl_seconds)).isoformat()
        with self._conn() as c:
            for p in positions:
                data = {
                    "ticker": p.ticker,
                    "row_index": p.row_index,
                    "empresa": p.empresa,
                    "setor": p.setor,
                    "qtd_antes": p.qtd_antes,
                    "qtd_aporte": p.qtd_aporte,
                    "preco_atual": p.preco_atual,
                    "div_proj": p.div_proj,
                    "preco_teto": p.preco_teto,
                    "margem_seguranca": p.margem_seguranca,
                    "feedback_usuario": p.feedback_usuario,
                    "insight_atual": p.insight_atual,
                }
                c.execute(
                    """
                    INSERT INTO sheets_positions_cache (ticker, payload_json, expires_at, updated_at)
                    VALUES (?, ?, ?, datetime('now'))
                    ON CONFLICT(ticker) DO UPDATE SET
                        payload_json = excluded.payload_json,
                        expires_at = excluded.expires_at,
                        updated_at = datetime('now')
                """,
                    (p.ticker, json.dumps(data, ensure_ascii=False), expires_at),
                )

    def get_sheets_positions_cache(self) -> Tuple[Optional[List[Position]], bool]:
        """
        Retorna posições salvas no cache do Sheets em SQLite.
        Retorno: (lista_posicoes, is_stale)
        """
        with self._conn() as c:
            rows = c.execute("SELECT ticker, payload_json, expires_at FROM sheets_positions_cache").fetchall()
            if not rows:
                return None, True

            now_iso = datetime.now().isoformat()
            is_stale = False
            positions = []
            for r in rows:
                if r["expires_at"] < now_iso:
                    is_stale = True
                try:
                    d = json.loads(r["payload_json"])
                    positions.append(
                        Position(
                            ticker=d["ticker"],
                            row_index=d.get("row_index", 10),
                            empresa=d.get("empresa", ""),
                            setor=d.get("setor", ""),
                            qtd_antes=d.get("qtd_antes", 0),
                            qtd_aporte=d.get("qtd_aporte", 0),
                            preco_atual=float(d.get("preco_atual", 0.0)),
                            div_proj=float(d.get("div_proj", 0.0)),
                            preco_teto=float(d.get("preco_teto", 0.0)),
                            margem_seguranca=float(d.get("margem_seguranca", 0.0)),
                            feedback_usuario=d.get("feedback_usuario", ""),
                            insight_atual=d.get("insight_atual", ""),
                        )
                    )
                except Exception:
                    pass
            return (positions if positions else None), is_stale

    # ------------------------------------------------------------------ #
    # Rastreamento de Dividendos Reais (P0: dividends_received)
    # ------------------------------------------------------------------ #
    def record_dividend_received(
        self,
        ticker: Any,
        data_pagamento: Optional[str] = None,
        valor_total: Optional[float] = None,
        valor_por_cota: float = 0.0,
        quantidade: int = 0,
        tipo: str = "DIVIDENDO",
        fonte: str = "manual",
    ) -> int:
        """Registra um dividendo real recebido no SQLite. Aceita argumentos posicionais ou instância de DividendReceived."""
        if hasattr(ticker, "ticker") and hasattr(ticker, "valor_total"):
            obj = ticker
            ticker = getattr(obj, "ticker", "")
            data_pagamento = getattr(obj, "data_pagamento", None) or getattr(obj, "mes_ano", "")
            valor_total = float(getattr(obj, "valor_total", 0.0))
            valor_por_cota = float(getattr(obj, "valor_por_cota", 0.0) or 0.0)
            quantidade = int(getattr(obj, "quantidade", 0) or 0)
            tipo = str(getattr(obj, "tipo", "DIVIDENDO"))
            fonte = str(getattr(obj, "fonte", "manual"))

        ticker = str(ticker).strip().upper()
        dp = str(data_pagamento or "")
        mes_ano = dp[:7] if len(dp) >= 7 else datetime.now().strftime("%Y-%m")
        val = float(valor_total if valor_total is not None else 0.0)

        with self._conn() as c:
            cur = c.execute(
                """
                INSERT INTO dividends_received (
                    ticker, data_pagamento, mes_ano, valor_total, valor_por_cota,
                    quantidade, tipo, fonte, user_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            """,
                (ticker, dp, mes_ano, val, valor_por_cota, quantidade,
                 tipo, fonte, self.user_id),
            )
            return cur.lastrowid

    def list_dividends_received(
        self, ticker: Optional[str] = None, mes_ano: Optional[str] = None, year: Optional[int] = None, limit: int = 100
    ) -> List[Dict[str, Any]]:
        """Lista proventos recebidos do usuário atual (isolamento por
        tenant, como transacoes: linha legada sem user_id so do dono 1)."""
        query = ("SELECT * FROM dividends_received "
                 "WHERE (user_id = ? OR (user_id IS NULL AND ? = 1))")
        params = [self.user_id, self.user_id]
        if ticker:
            query += " AND ticker = ?"
            params.append(ticker.strip().upper())
        if mes_ano:
            query += " AND mes_ano = ?"
            params.append(mes_ano)
        if year:
            query += " AND mes_ano LIKE ?"
            params.append(f"{year}-%")
        query += " ORDER BY data_pagamento DESC, id DESC LIMIT ?"
        params.append(limit)

        with self._conn() as c:
            rows = c.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def registrar_provento_anunciado(
        self, ticker: str, tipo: str, valor_por_acao: float,
        data_com: Optional[str] = None, data_pagamento: Optional[str] = None,
        fonte: str = "manual",
    ) -> bool:
        """Grava provento anunciado (idempotente pela UNIQUE da tabela).

        O mesmo provento pode chegar pelo anuncio oficial (sem data de
        pagamento definida) e depois pelo coletor da B3 (com pagamento):
        mesma chave natural sem pagamento conflitante funde no registro
        existente em vez de duplicar. Parcelas com pagamentos
        diferentes continuam registros separados.
        """
        with self._conn() as c:
            if data_com:
                existentes = c.execute(
                    """
                    SELECT id, data_pagamento FROM proventos_anunciados
                    WHERE ticker = ? AND tipo = ? AND data_com = ?
                      AND ABS(valor_por_acao - ?) < 0.000000001
                    """,
                    (ticker.strip().upper(), tipo.strip().lower(),
                     data_com, float(valor_por_acao)),
                ).fetchall()
                for existente in existentes:
                    pag_existente = existente["data_pagamento"]
                    if pag_existente is None or data_pagamento is None \
                            or pag_existente == data_pagamento:
                        if pag_existente is None and data_pagamento:
                            c.execute(
                                "UPDATE proventos_anunciados "
                                "SET data_pagamento = ? WHERE id = ?",
                                (data_pagamento, existente["id"]))
                        return False
            cur = c.execute(
                """
                INSERT OR IGNORE INTO proventos_anunciados
                    (ticker, tipo, valor_por_acao, data_com, data_pagamento, fonte)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (ticker.strip().upper(), tipo.strip().lower(),
                 float(valor_por_acao), data_com, data_pagamento, fonte),
            )
            return cur.rowcount > 0

    def registrar_provento_oficial(
        self, ticker: str, tipo: str, valor_por_acao: float,
        data_com: Optional[str] = None, data_pagamento: Optional[str] = None,
        fonte: str = "b3",
    ) -> bool:
        """Grava provento oficial por acao (dado de mercado, idempotente).

        Nao e dinheiro recebido pelo investidor: fica fora de
        dividends_received. Serve de base/desfecho comparavel do
        feedback do DSS quando nao ha recebimento local na janela.
        Sem pagamento definido nao entra: a janela do rotulo e por
        data de pagamento, igual ao treino.
        """
        if not data_pagamento or float(valor_por_acao or 0) <= 0:
            return False
        with self._conn() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO proventos_oficiais"
                " (ticker, tipo, valor_por_acao, data_com, data_pagamento,"
                "  fonte) VALUES (?, ?, ?, ?, ?, ?)",
                (ticker.strip().upper(), tipo.strip().lower(),
                 float(valor_por_acao), data_com, data_pagamento, fonte))
            return cur.rowcount > 0

    def anuncio_oficial_visto(self, protocolo: str) -> bool:
        with self._conn() as c:
            row = c.execute(
                "SELECT 1 FROM anuncios_oficiais_vistos WHERE protocolo = ?",
                (protocolo,)).fetchone()
            return row is not None

    def registrar_anuncio_oficial_visto(
            self, protocolo: str, ticker: Optional[str] = None) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT OR IGNORE INTO anuncios_oficiais_vistos "
                "(protocolo, ticker) VALUES (?, ?)", (protocolo, ticker))

    # ------------------------------------------------------------------ #
    # Cobertura dos coletores: visto / extraido / ignorado com motivo
    # ------------------------------------------------------------------ #
    def registrar_cobertura_coletor(
            self, coletor: str, emissor: str, chave: str, status: str,
            motivo: Optional[str] = None, detalhe: Optional[str] = None,
            registros: int = 0) -> None:
        """Upsert idempotente do desfecho de um documento/item coletado.

        A mesma identidade vista de novo nao duplica a contagem: atualiza
        desfecho/motivo, carimba ultima_vez e soma em vezes. Falha que
        depois da certo vira extraido/ignorado na mesma linha.
        """
        if status not in ("extraido", "ignorado", "falha"):
            raise ValueError(f"status de cobertura invalido: {status}")
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO cobertura_coletores
                    (coletor, emissor, chave, status, motivo, detalhe,
                     registros)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(coletor, chave) DO UPDATE SET
                    emissor = excluded.emissor,
                    status = excluded.status,
                    motivo = excluded.motivo,
                    detalhe = excluded.detalhe,
                    registros = excluded.registros,
                    vezes = cobertura_coletores.vezes + 1,
                    ultima_vez = datetime('now')
                """,
                (str(coletor)[:60], str(emissor)[:20], str(chave)[:300],
                 status, (str(motivo)[:80] if motivo else None),
                 (str(detalhe)[:200] if detalhe else None),
                 int(registros or 0)))

    def tocar_cobertura_coletor(self, coletor: str,
                                 prefixo_chave: str) -> None:
        """Documento ja processado visto de novo: so carimba a revisita.

        Nao sobrescreve o desfecho original (extraido continua extraido,
        ignorado continua com o motivo da primeira leitura).
        """
        with self._conn() as c:
            c.execute(
                "UPDATE cobertura_coletores"
                " SET vezes = vezes + 1, ultima_vez = datetime('now')"
                " WHERE coletor = ? AND chave LIKE ?",
                (coletor, prefixo_chave + "%"))

    def cobertura_coletores(self, limite_recentes: int = 20
                            ) -> Dict[str, Any]:
        """Relatorio de cobertura: totais, por coletor/emissor/motivo.

        Conta documentos/itens distintos (a chave idempotente), nao
        revisitas. Documentos processados antes do schema v11 nao tem
        motivo registrado: aparecem a parte, sem inventar desfecho.
        """
        limite = max(1, min(int(limite_recentes or 20), 100))
        with self._conn() as c:
            totais = c.execute(
                """
                SELECT COUNT(*) AS vistos,
                       COALESCE(SUM(status = 'extraido'), 0) AS extraidos,
                       COALESCE(SUM(status = 'ignorado'), 0) AS ignorados,
                       COALESCE(SUM(status = 'falha'), 0) AS falhas,
                       COALESCE(SUM(registros), 0) AS registros_extraidos,
                       MAX(ultima_vez) AS ultima_coleta
                FROM cobertura_coletores
                """).fetchone()
            por_coletor = [dict(r) for r in c.execute(
                """
                SELECT coletor, COUNT(*) AS vistos,
                       COALESCE(SUM(status = 'extraido'), 0) AS extraidos,
                       COALESCE(SUM(status = 'ignorado'), 0) AS ignorados,
                       COALESCE(SUM(status = 'falha'), 0) AS falhas,
                       COALESCE(SUM(registros), 0) AS registros_extraidos,
                       MAX(ultima_vez) AS ultima_coleta
                FROM cobertura_coletores
                GROUP BY coletor ORDER BY coletor
                """).fetchall()]
            por_emissor = [dict(r) for r in c.execute(
                """
                SELECT coletor, emissor, COUNT(*) AS vistos,
                       COALESCE(SUM(status = 'extraido'), 0) AS extraidos,
                       COALESCE(SUM(status = 'ignorado'), 0) AS ignorados,
                       COALESCE(SUM(status = 'falha'), 0) AS falhas,
                       COALESCE(SUM(registros), 0) AS registros_extraidos,
                       MAX(ultima_vez) AS ultima_coleta
                FROM cobertura_coletores
                GROUP BY coletor, emissor
                ORDER BY coletor, emissor
                """).fetchall()]
            motivos = [dict(r) for r in c.execute(
                """
                SELECT coletor, status, motivo, COUNT(*) AS total
                FROM cobertura_coletores
                WHERE motivo IS NOT NULL
                GROUP BY coletor, status, motivo
                ORDER BY total DESC, coletor, motivo
                """).fetchall()]
            recentes = [dict(r) for r in c.execute(
                """
                SELECT coletor, emissor, status, motivo, detalhe,
                       registros, vezes, primeira_vez, ultima_vez
                FROM cobertura_coletores
                WHERE status != 'extraido'
                ORDER BY ultima_vez DESC, id DESC
                LIMIT ?
                """, (limite,)).fetchall()]
            try:
                antes = c.execute(
                    """
                    SELECT COUNT(*) FROM anuncios_oficiais_vistos v
                    WHERE NOT EXISTS (
                        SELECT 1 FROM cobertura_coletores cc
                        WHERE cc.coletor = 'anuncios_oficiais'
                          AND cc.chave LIKE v.protocolo || ':%')
                    """).fetchone()[0]
            except Exception:
                antes = 0
        resultado = dict(totais)
        for campo in ("vistos", "extraidos", "ignorados", "falhas",
                      "registros_extraidos"):
            resultado[campo] = int(resultado.get(campo) or 0)
        resultado["documentos_antes_do_relatorio"] = int(antes or 0)
        return {
            "totais": resultado,
            "por_coletor": por_coletor,
            "por_emissor": por_emissor,
            "motivos": motivos,
            "ignorados_recentes": recentes,
            "nota": (
                "Conta documentos/itens distintos desde o schema v11; "
                "revisita nao duplica. Documento processado antes do "
                "relatorio nao tem motivo registrado e aparece a parte."),
        }

    def list_proventos_anunciados(self) -> List[Dict[str, Any]]:
        """Proventos anunciados com data-com ou pagamento de hoje em diante."""
        with self._conn() as c:
            rows = c.execute(
                """
                SELECT * FROM proventos_anunciados
                WHERE COALESCE(data_com, data_pagamento) >= date('now')
                   OR COALESCE(data_pagamento, data_com) >= date('now')
                ORDER BY COALESCE(data_com, data_pagamento)
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def get_dividends_summary_by_month(self, months: int = 12) -> List[Dict[str, Any]]:
        """Retorna proventos agrupados por mês para os últimos N meses."""
        with self._conn() as c:
            rows = c.execute(
                """
                SELECT mes_ano, SUM(valor_total) as total_mes, COUNT(*) as qtd_lancamentos
                FROM dividends_received
                WHERE (user_id = ? OR (user_id IS NULL AND ? = 1))
                GROUP BY mes_ano
                ORDER BY mes_ano DESC
                LIMIT ?
            """,
                (self.user_id, self.user_id, months),
            ).fetchall()
            results = [dict(r) for r in rows]
            results.reverse()
            return results

    def get_total_dividends_received(self, year: Optional[int] = None) -> float:
        """Retorna o valor total de dividendos recebidos no ano ou histórico."""
        query = ("SELECT COALESCE(SUM(valor_total), 0.0) "
                 "FROM dividends_received WHERE (user_id = ? OR (user_id IS NULL AND ? = 1))")
        params = [self.user_id, self.user_id]
        if year:
            query += " AND mes_ano LIKE ?"
            params.append(f"{year}-%")
        with self._conn() as c:
            val = c.execute(query, params).fetchone()[0]
            return round(float(val), 2)

    # ------------------------------------------------------------------ #
    # Caixa / RDB canonico: registro manual auditavel + movimentos OFX
    # ------------------------------------------------------------------ #
    def registrar_saldo_caixa(self, data: str, valor: float,
                              fonte: str = "manual",
                              nota: Optional[str] = None) -> Dict[str, Any]:
        """Registra o saldo de caixa/RDB numa data (ancora auditavel).

        O OFX da conta corrente so traz aplicacoes e resgates; o saldo
        inicial e o rendimento interno do RDB nao aparecem nele, entao o
        liquido OFX sozinho nao fecha o saldo. O registro manual e a
        ancora; movimentos RDB posteriores a ela ajustam o saldo.
        """
        if float(valor) < 0:
            raise ValueError("saldo de caixa nao pode ser negativo")
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO saldo_caixa_registros"
                " (user_id, data, valor, fonte, nota) VALUES (?,?,?,?,?)",
                (self.user_id, data, round(float(valor), 2),
                 (fonte or "manual")[:40], (nota or None)))
            row = c.execute(
                "SELECT * FROM saldo_caixa_registros WHERE id=?",
                (cur.lastrowid,)).fetchone()
            return dict(row)

    def saldo_caixa(self) -> Dict[str, Any]:
        """Saldo canonico de caixa/RDB com origem declarada.

        Com ancora manual: saldo = ancora + movimentos RDB do OFX
        posteriores a data da ancora (aplicacao DEBIT soma, resgate
        CREDIT subtrai). Sem ancora: caixa None declarado, com o
        liquido OFX exposto para reconciliacao, nunca como saldo.
        """
        with self._conn() as c:
            ancora = c.execute(
                "SELECT * FROM saldo_caixa_registros WHERE user_id=?"
                " ORDER BY data DESC, id DESC LIMIT 1",
                (self.user_id,)).fetchone()
            mov = c.execute(
                f"SELECT COUNT(*) AS n, COALESCE(SUM(-valor),0) AS liquido,"
                f" MIN(data) AS de, MAX(data) AS ate FROM transacoes"
                f" WHERE {self._TX_TENANT_SQL} AND categoria='Reserva / RDB'",
                (self.user_id, self.user_id)).fetchone()
            resultado: Dict[str, Any] = {
                "caixa": None,
                "origem": None,
                "data_base": None,
                "movimentos_apos_base": 0,
                "ajuste_apos_base": 0.0,
                "liquido_ofx_rdb": round(float(mov["liquido"] or 0.0), 2),
                "movimentos_ofx_rdb": int(mov["n"] or 0),
                "ofx_de": mov["de"],
                "ofx_ate": mov["ate"],
                "reconciliacao_diferenca": None,
            }
            if ancora is None:
                resultado["nota"] = (
                    "sem registro de saldo de caixa; liquido OFX de "
                    "aplicacoes/resgates nao fecha o saldo (falta saldo "
                    "inicial e rendimento do RDB) - registre o saldo")
                return resultado
            apos = c.execute(
                f"SELECT COUNT(*) AS n, COALESCE(SUM(-valor),0) AS ajuste"
                f" FROM transacoes WHERE {self._TX_TENANT_SQL}"
                f" AND categoria='Reserva / RDB' AND data > ?",
                (self.user_id, self.user_id, ancora["data"])).fetchone()
            ate_base = c.execute(
                f"SELECT COALESCE(SUM(-valor),0) AS liquido FROM transacoes"
                f" WHERE {self._TX_TENANT_SQL}"
                f" AND categoria='Reserva / RDB' AND data <= ?",
                (self.user_id, self.user_id, ancora["data"])).fetchone()
            ajuste = round(float(apos["ajuste"] or 0.0), 2)
            resultado.update({
                "caixa": round(float(ancora["valor"]) + ajuste, 2),
                "origem": f"registro {ancora['fonte']} de {ancora['data']}"
                          " + movimentos RDB do OFX posteriores",
                "data_base": ancora["data"],
                "valor_base": round(float(ancora["valor"]), 2),
                "movimentos_apos_base": int(apos["n"] or 0),
                "ajuste_apos_base": ajuste,
                # Quanto a ancora excede o liquido OFX ate a data dela:
                # saldo inicial + rendimento interno nao vistos no OFX.
                "reconciliacao_diferenca": round(
                    float(ancora["valor"]) - float(ate_base["liquido"] or 0.0), 2),
                "nota": ancora["nota"],
            })
            return resultado


    # ------------------------------------------------------------------ #
    # Aporte mensal configuravel (com vigencia/programacao futura)
    # ------------------------------------------------------------------ #
    APORTE_MENSAL_PADRAO = 750.0

    def definir_aporte_mensal(self, valor: float, vigencia_inicio: str,
                              nota: Optional[str] = None) -> Dict[str, Any]:
        """Define o aporte mensal a partir de uma data de vigencia.

        Trocar o valor e um registro novo; vigencia futura programa o
        reajuste sem afetar o valor vigente de hoje.
        """
        if float(valor) < 0:
            raise ValueError("aporte mensal nao pode ser negativo")
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO aporte_mensal_config"
                " (user_id, valor, vigencia_inicio, nota) VALUES (?,?,?,?)",
                (self.user_id, round(float(valor), 2), vigencia_inicio,
                 (nota or None)))
            row = c.execute(
                "SELECT * FROM aporte_mensal_config WHERE id=?",
                (cur.lastrowid,)).fetchone()
            return dict(row)

    def aporte_mensal(self, hoje: Optional[str] = None) -> Dict[str, Any]:
        """Aporte vigente hoje + proximo programado, com origem.

        Sem registro, vale o padrao historico do plano, declarado.
        """
        from datetime import date as _date
        hoje = hoje or _date.today().isoformat()
        with self._conn() as c:
            vigente = c.execute(
                "SELECT * FROM aporte_mensal_config WHERE user_id=?"
                " AND vigencia_inicio <= ?"
                " ORDER BY vigencia_inicio DESC, id DESC LIMIT 1",
                (self.user_id, hoje)).fetchone()
            futuro = c.execute(
                "SELECT * FROM aporte_mensal_config WHERE user_id=?"
                " AND vigencia_inicio > ?"
                " ORDER BY vigencia_inicio ASC, id DESC LIMIT 1",
                (self.user_id, hoje)).fetchone()
        return {
            "valor": (round(float(vigente["valor"]), 2) if vigente
                      else self.APORTE_MENSAL_PADRAO),
            "vigencia_inicio": vigente["vigencia_inicio"] if vigente else None,
            "origem": ("configurado pelo investidor" if vigente
                       else "padrao do plano (sem registro)"),
            "programado": ({"valor": round(float(futuro["valor"]), 2),
                            "vigencia_inicio": futuro["vigencia_inicio"]}
                           if futuro else None),
        }

    # ------------------------------------------------------------------ #
    # Feedback do DSS (previsao registrada x desfecho real)
    # ------------------------------------------------------------------ #
    def registrar_previsao_dss(self, data: str, ticker: str, score: float,
                               decisao: str, modelo_versao: str,
                               features: Optional[Dict[str, Any]] = None,
                               base_12m_por_cota: float = 0.0,
                               base_fonte: Optional[str] = None) -> bool:
        """Grava a previsao do dia; True se entrou, False se ja existia.

        Idempotente por (usuario, dia, ticker, modelo): rodar o scan
        duas vezes no mesmo dia nao duplica nem sobrescreve a primeira
        previsao, que e a que vale para o feedback.
        """
        with self._conn() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO dss_previsoes"
                " (user_id, data, ticker, score, decisao, modelo_versao,"
                "  features_json, base_12m_por_cota, base_fonte)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (self.user_id, data, ticker.upper(), round(float(score), 4),
                 decisao, modelo_versao,
                 json.dumps(features or {}, ensure_ascii=False),
                 round(float(base_12m_por_cota or 0.0), 6),
                 base_fonte if float(base_12m_por_cota or 0.0) > 0 else None))
            return cur.rowcount > 0

    def base_proventos_12m(self, ticker: str, data: str) -> float:
        """Soma dos proventos por cota nos 12 meses ate a data (base)."""
        return float(self.base_proventos_12m_detalhe(ticker, data)["valor"])

    def base_proventos_12m_detalhe(self, ticker: str,
                                   data: str) -> Dict[str, Any]:
        """Base de 12m com a fonte declarada.

        Recebimento local manda quando existe (comportamento de
        sempre, sem trocar a definicao das previsoes que ja tem
        base). Sem recebimento na janela -- posicao nova, como
        CMIG4/SAPR4 em 2026-12 -- a base vem dos proventos oficiais
        por acao que a B3 lista com pagamento na janela, e o
        desfecho depois e conferido na mesma fonte oficial (bruto
        contra bruto; misturar com recebido liquido enviesaria o
        rotulo). Sem nenhuma das duas, valor zero e fonte None:
        sem rotulo comparavel, declarado, nunca inventado.
        """
        from datetime import date as _date, timedelta as _td
        fim = _date.fromisoformat(data)
        inicio = fim - _td(days=365)
        with self._conn() as c:
            recebido = c.execute(
                "SELECT COALESCE(SUM(valor_por_cota),0) AS total,"
                " COUNT(*) AS n FROM dividends_received WHERE ticker=?"
                " AND (user_id = ? OR (user_id IS NULL AND ? = 1))"
                " AND valor_por_cota > 0"
                " AND data_pagamento > ? AND data_pagamento <= ?",
                (ticker.upper(), self.user_id, self.user_id,
                 inicio.isoformat(), fim.isoformat())
            ).fetchone()
            if float(recebido["total"] or 0.0) > 0:
                return {"valor": round(float(recebido["total"]), 6),
                        "fonte": "recebidos",
                        "registros": int(recebido["n"] or 0)}
            oficial = c.execute(
                "SELECT COALESCE(SUM(valor_por_acao),0) AS total,"
                " COUNT(*) AS n FROM proventos_oficiais WHERE ticker=?"
                " AND data_pagamento > ? AND data_pagamento <= ?",
                (ticker.upper(), inicio.isoformat(), fim.isoformat())
            ).fetchone()
            if float(oficial["total"] or 0.0) > 0:
                return {"valor": round(float(oficial["total"]), 6),
                        "fonte": "b3_oficial",
                        "registros": int(oficial["n"] or 0)}
            return {"valor": 0.0, "fonte": None, "registros": 0}

    def preencher_bases_dss_sem_base(self) -> int:
        """Fecha retroativamente a base de previsoes com base zero.

        So com provento oficial point-in-time: pagamento dentro dos
        12 meses anteriores a data da previsao (nada que so passou a
        existir depois dela). Score, decisao e desfecho nao sao
        tocados; a fonte fica gravada como 'b3_oficial_retroativa'
        para a tela declarar o preenchimento. Idempotente: previsao
        com base positiva nunca e reescrita. Retorna quantas fecharam.
        """
        from datetime import date as _date, timedelta as _td
        fechadas = 0
        with self._conn() as c:
            pendentes = c.execute(
                "SELECT id, data, ticker FROM dss_previsoes"
                " WHERE user_id=? AND desfecho IS NULL"
                " AND COALESCE(base_12m_por_cota, 0) <= 0"
                " ORDER BY data, ticker", (self.user_id,)).fetchall()
            for prev in pendentes:
                fim = _date.fromisoformat(prev["data"])
                inicio = fim - _td(days=365)
                row = c.execute(
                    "SELECT COALESCE(SUM(valor_por_acao),0) AS total"
                    " FROM proventos_oficiais WHERE ticker=?"
                    " AND data_pagamento > ? AND data_pagamento <= ?",
                    (prev["ticker"], inicio.isoformat(),
                     fim.isoformat())).fetchone()
                total = round(float(row["total"] or 0.0), 6)
                if total > 0:
                    c.execute(
                        "UPDATE dss_previsoes SET base_12m_por_cota=?,"
                        " base_fonte='b3_oficial_retroativa' WHERE id=?"
                        " AND user_id=?",
                        (total, prev["id"], self.user_id))
                    fechadas += 1
        return fechadas

    def conferir_desfechos_dss(self, hoje: Optional[str] = None) -> int:
        """Marca desfechos decidiveis contra os proventos reais.

        Retorna quantas previsoes foram conferidas nesta passada.
        """
        from datetime import date as _date
        from barsi.domain.dss_feedback import conferir_desfecho
        hoje_d = _date.fromisoformat(hoje) if hoje else _date.today()
        conferidas = 0
        with self._conn() as c:
            pendentes = c.execute(
                "SELECT * FROM dss_previsoes WHERE user_id=?"
                " AND desfecho IS NULL ORDER BY data, ticker",
                (self.user_id,)).fetchall()
            for prev in pendentes:
                # Desfecho na mesma fonte da base: oficial (bruto por
                # acao) contra oficial; recebido contra recebido.
                if str(prev["base_fonte"] or "").startswith("b3_oficial"):
                    consulta = (
                        "SELECT data_pagamento,"
                        " valor_por_acao AS valor_por_cota"
                        " FROM proventos_oficiais WHERE ticker=?"
                        " AND data_pagamento > ?")
                else:
                    consulta = (
                        "SELECT data_pagamento, valor_por_cota"
                        " FROM dividends_received WHERE ticker=?"
                        " AND (user_id = ? OR (user_id IS NULL AND ? = 1))"
                        " AND data_pagamento > ?")
                proventos = [
                    (_date.fromisoformat(r["data_pagamento"]),
                     float(r["valor_por_cota"] or 0.0))
                    for r in c.execute(
                        consulta,
                        (prev["ticker"], prev["data"])
                        if str(prev["base_fonte"] or "").startswith(
                            "b3_oficial")
                        else (prev["ticker"], self.user_id,
                              self.user_id, prev["data"])).fetchall()]
                desfecho = conferir_desfecho(
                    _date.fromisoformat(prev["data"]),
                    float(prev["base_12m_por_cota"] or 0.0),
                    proventos, hoje_d)
                if desfecho:
                    c.execute(
                        "UPDATE dss_previsoes SET desfecho=?,"
                        " conferido_em=? WHERE id=?",
                        (desfecho, hoje_d.isoformat(), prev["id"]))
                    conferidas += 1
        return conferidas

    def feedback_dss(self, limite: int = 50) -> Dict[str, Any]:
        """Metricas da tabela inteira (SQL) + pagina de recentes.

        As metricas agregam TODAS as previsoes do usuario no banco;
        ``limite`` corta so a lista exibida, nunca a contagem nem a
        acuracia fora da amostra contra o baseline trivial.
        """
        from barsi.domain.dss_feedback import JANELA_DIAS, LIMIAR_SUSTENTACAO
        from barsi.domain.dss_veto import VETO_THRESHOLD
        limite = max(1, min(int(limite), 200))
        with self._conn() as c:
            agg = c.execute(
                "SELECT COUNT(*) AS total,"
                " COALESCE(SUM(desfecho IS NOT NULL), 0) AS conferidas,"
                " COALESCE(SUM(desfecho = 'sustentou'), 0) AS sustentou,"
                " COALESCE(SUM(desfecho = 'cortou'), 0) AS cortou,"
                " COALESCE(SUM(desfecho IS NOT NULL AND"
                "   ((score >= ? AND desfecho = 'sustentou') OR"
                "    (score < ? AND desfecho = 'cortou'))), 0) AS acertos,"
                " COALESCE(SUM(desfecho IS NULL"
                "   AND COALESCE(base_12m_por_cota, 0) <= 0), 0)"
                "   AS sem_base,"
                " COALESCE(SUM(base_fonte = 'b3_oficial_retroativa'), 0)"
                "   AS bases_retroativas"
                " FROM dss_previsoes WHERE user_id=?",
                (VETO_THRESHOLD, VETO_THRESHOLD, self.user_id)).fetchone()
            previsoes = [dict(r) for r in c.execute(
                "SELECT data, ticker, score, decisao, modelo_versao,"
                " base_12m_por_cota, base_fonte, desfecho, conferido_em"
                " FROM dss_previsoes WHERE user_id=?"
                " ORDER BY data DESC, ticker LIMIT ?",
                (self.user_id, limite)).fetchall()]
        total = int(agg["total"] or 0)
        conferidas = int(agg["conferidas"] or 0)
        sustentou = int(agg["sustentou"] or 0)
        metricas: Dict[str, Any] = {
            "total": total,
            "conferidas": conferidas,
            "aguardando": total - conferidas,
            "acerto_dss": (round(int(agg["acertos"] or 0) / conferidas, 4)
                           if conferidas else None),
            "acerto_baseline": (round(sustentou / conferidas, 4)
                                if conferidas else None),
            "sustentou": sustentou,
            "cortou": int(agg["cortou"] or 0),
            "sem_base": int(agg["sem_base"] or 0),
            "bases_retroativas": int(agg["bases_retroativas"] or 0),
            "janela_dias": JANELA_DIAS,
            "limiar_sustentacao": LIMIAR_SUSTENTACAO,
        }
        return {"metricas": metricas, "previsoes": previsoes}

    # ------------------------------------------------------------------ #
    # Orçamento & Transações Conciliadas (Onda 2)
    # ------------------------------------------------------------------ #
    def list_transacoes(
        self,
        mes_ano: Optional[str] = None,
        categoria: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        offset: int = 0
    ) -> List[Dict[str, Any]]:
        """Retorna transações bancárias/cartão persistidas com filtros e busca."""
        query = f"SELECT * FROM transacoes WHERE {self._TX_TENANT_SQL}"
        params: List[Any] = [self.user_id, self.user_id]
        if mes_ano:
            query += " AND mes_ano = ?"
            params.append(mes_ano)
        if categoria:
            query += " AND categoria = ?"
            params.append(categoria)
        if search:
            query += " AND (descricao LIKE ? OR categoria LIKE ?)"
            term = f"%{search.strip()}%"
            params.extend([term, term])
        query += " ORDER BY data DESC, id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        with self._conn() as c:
            rows = c.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def count_transacoes(
        self,
        mes_ano: Optional[str] = None,
        categoria: Optional[str] = None,
        search: Optional[str] = None
    ) -> int:
        """Retorna a contagem total de transações de acordo com os filtros."""
        query = f"SELECT COUNT(*) FROM transacoes WHERE {self._TX_TENANT_SQL}"
        params: List[Any] = [self.user_id, self.user_id]
        if mes_ano:
            query += " AND mes_ano = ?"
            params.append(mes_ano)
        if categoria:
            query += " AND categoria = ?"
            params.append(categoria)
        if search:
            query += " AND (descricao LIKE ? OR categoria LIKE ?)"
            term = f"%{search.strip()}%"
            params.extend([term, term])

        with self._conn() as c:
            row = c.execute(query, params).fetchone()
            return row[0] if row else 0

    def delete_transacao(self, transacao_id: int) -> bool:
        """Exclui uma transação bancária persistida por ID."""
        with self._conn() as c:
            cur = c.execute(
                f"DELETE FROM transacoes WHERE id = ? AND {self._TX_TENANT_SQL}",
                (transacao_id, self.user_id, self.user_id),
            )
            return cur.rowcount > 0

    def update_transacao(
        self,
        transacao_id: int,
        descricao: str,
        categoria: str,
        valor: float,
        data: str,
        tipo: Optional[str] = None
    ) -> bool:
        """Atualiza campos de uma transação existente."""
        mes_ano = data[:7] if len(data) >= 7 else None
        with self._conn() as c:
            if tipo:
                cur = c.execute(
                    """
                    UPDATE transacoes
                       SET descricao = ?, categoria = ?, valor = ?, data = ?, tipo = ?, mes_ano = COALESCE(?, mes_ano)
                     WHERE id = ? AND (user_id = ? OR (user_id IS NULL AND ? = 1))
                """,
                    (descricao.strip(), categoria.strip(), float(valor), data.strip(), tipo.strip().upper(), mes_ano, transacao_id, self.user_id, self.user_id),
                )
            else:
                cur = c.execute(
                    """
                    UPDATE transacoes
                       SET descricao = ?, categoria = ?, valor = ?, data = ?, mes_ano = COALESCE(?, mes_ano)
                     WHERE id = ? AND (user_id = ? OR (user_id IS NULL AND ? = 1))
                """,
                    (descricao.strip(), categoria.strip(), float(valor), data.strip(), mes_ano, transacao_id, self.user_id, self.user_id),
                )
            return cur.rowcount > 0

    def get_transacao_by_id(self, transacao_id: int) -> Optional[Dict[str, Any]]:
        """Retorna uma transação persistida por ID (escopo do tenant atual)."""
        with self._conn() as c:
            row = c.execute(
                f"SELECT * FROM transacoes WHERE id = ? AND {self._TX_TENANT_SQL}",
                (transacao_id, self.user_id, self.user_id),
            ).fetchone()
            return dict(row) if row else None

    def get_transacao_by_fitid(self, fitid: str) -> Optional[Dict[str, Any]]:
        """Retorna a transação persistida mais recente com o FITID informado (escopo do tenant)."""
        with self._conn() as c:
            row = c.execute(
                f"SELECT * FROM transacoes WHERE fitid = ? AND {self._TX_TENANT_SQL} ORDER BY id DESC LIMIT 1",
                (fitid, self.user_id, self.user_id),
            ).fetchone()
            return dict(row) if row else None

    def set_transacao_feedback(self, transacao_id: int, feedback: str) -> bool:
        """Registra o feedback do usuário para uma transação (ex: 'OK_ANOMALIA', 'NORMAL')."""
        with self._conn() as c:
            cur = c.execute(
                f"UPDATE transacoes SET feedback_usuario = ? WHERE id = ? AND {self._TX_TENANT_SQL}",
                (feedback.strip(), transacao_id, self.user_id, self.user_id),
            )
            return cur.rowcount > 0

    def update_transacao_anomaly_score(self, transacao_id: int, score: float) -> bool:
        """Atualiza a pontuação de anomalia calculada para uma transação persistida."""
        with self._conn() as c:
            cur = c.execute(
                f"UPDATE transacoes SET anomaly_score = ? WHERE id = ? AND {self._TX_TENANT_SQL}",
                (float(score), transacao_id, self.user_id, self.user_id),
            )
            return cur.rowcount > 0

    def get_budget_overview(self, mes_ano: Optional[str] = None) -> Dict[str, Any]:
        """Calcula a visão consolidada de Orçamento (Previsto vs Realizado) do mês."""
        if not mes_ano:
            mes_ano = datetime.now().strftime("%Y-%m")

        recurring = self.get_all_expenses(mes_ano)
        with self._conn() as c:
            # Gastos reais por categoria no mês via tabela transacoes
            rows = c.execute(
                """
                SELECT categoria,
                       SUM(CASE WHEN tipo = 'DEBIT' THEN valor ELSE 0 END) as total_debito,
                       SUM(CASE WHEN tipo = 'CREDIT' THEN valor ELSE 0 END) as total_credito
                FROM transacoes
                WHERE mes_ano = ? AND (user_id = ? OR (user_id IS NULL AND ? = 1))
                GROUP BY categoria
            """,
                (mes_ano, self.user_id, self.user_id),
            ).fetchall()
            realizado_map = {r["categoria"]: float(r["total_debito"] or 0.0) for r in rows}
            creditos_map = {r["categoria"]: float(r["total_credito"] or 0.0) for r in rows}

        total_entradas_real = sum(
            c
            for cat, c in creditos_map.items()
            if "SALÁRIO" in cat.upper() or "RECEITA" in cat.upper() or "ENTRADA" in cat.upper()
        )
        total_saidas_real = sum(realizado_map.values())

        # Consolida itens comparativos
        all_cats = sorted(set(list(recurring.keys()) + list(realizado_map.keys())))
        items = []
        for cat in all_cats:
            previsto = recurring.get(cat, 0.0)
            realizado = realizado_map.get(cat, 0.0)
            delta = round(realizado - previsto, 2)
            items.append(
                {
                    "categoria": cat,
                    "previsto": previsto,
                    "realizado": realizado,
                    "delta": delta,
                    "status": "CONFORME" if abs(delta) < 1.0 else ("ECONOMIA" if delta < 0 else "ATENÇÃO"),
                }
            )

        salario_previsto = self.get_expense_amount(mes_ano, "Salário / Renda Principal")
        total_entradas = total_entradas_real if total_entradas_real > 0 else salario_previsto

        return {
            "mes_ano": mes_ano,
            "total_entradas": round(total_entradas, 2),
            "total_saidas": round(total_saidas_real, 2),
            "saldo_livre": round(total_entradas - total_saidas_real, 2),
            "items": items,
        }

    # -------------------------------------------------------------
    # GESTÃO DE ARTEFATOS PERSONALIZADOS (RELATÓRIOS DINÂMICOS)
    # -------------------------------------------------------------
    def get_available_data_sources(self) -> Dict[str, Any]:
        """Retorna fontes de dados e metadados de campos permitidos para construção de artefatos."""
        return {
            "positions": {
                "name": "Posições da Carteira",
                "fields": [
                    {"id": "ticker", "name": "Ticker (ex: BBAS3)", "type": "string"},
                    {"id": "empresa", "name": "Empresa", "type": "string"},
                    {"id": "setor", "name": "Setor (B.E.S.T.)", "type": "string"},
                    {"id": "preco_atual", "name": "Preço Atual (R$)", "type": "number"},
                    {"id": "preco_teto", "name": "Preço Teto Barsi (R$)", "type": "number"},
                    {"id": "margem_seguranca", "name": "Margem de Segurança (%)", "type": "number"},
                    {"id": "div_proj", "name": "Dividendo Projetado (R$)", "type": "number"},
                    {"id": "qtd_antes", "name": "Quantidade de Ações", "type": "number"},
                    {"id": "custo_medio", "name": "Custo Médio (R$)", "type": "number"},
                    {"id": "valor_mercado", "name": "Valor de Mercado (R$)", "type": "number"},
                ],
            },
            "portfolio_snapshots": {
                "name": "Evolução Histórica do Patrimônio",
                "fields": [
                    {"id": "data_snapshot", "name": "Data do Snapshot", "type": "string"},
                    {"id": "patrimonio_total", "name": "Patrimônio Total (R$)", "type": "number"},
                    {"id": "cotas_totais", "name": "Total de Cotas/Ações", "type": "number"},
                    {"id": "dividendos_mes", "name": "Dividendos no Mês (R$)", "type": "number"},
                    {"id": "aporte_planejado", "name": "Aporte Planejado (R$)", "type": "number"},
                    {"id": "rentabilidade_mes", "name": "Rentabilidade Mês (%)", "type": "number"},
                ],
            },
            "dividends_received": {
                "name": "Dividendos Recebidos",
                "fields": [
                    {"id": "ticker", "name": "Ticker", "type": "string"},
                    {"id": "mes_ano", "name": "Mês/Ano (YYYY-MM)", "type": "string"},
                    {"id": "data_pagamento", "name": "Data Pagamento", "type": "string"},
                    {"id": "valor_total", "name": "Valor Total Recebido (R$)", "type": "number"},
                    {"id": "valor_por_cota", "name": "Valor por Cota (R$)", "type": "number"},
                    {"id": "quantidade", "name": "Quantidade de Cotas", "type": "number"},
                    {"id": "tipo", "name": "Tipo (Dividendo/JCP)", "type": "string"},
                ],
            },
            "transacoes": {
                "name": "Transações / Fluxo Financeiro",
                "fields": [
                    {"id": "mes_ano", "name": "Mês/Ano", "type": "string"},
                    {"id": "categoria", "name": "Categoria", "type": "string"},
                    {"id": "data", "name": "Data", "type": "string"},
                    {"id": "tipo", "name": "Tipo (CREDIT/DEBIT)", "type": "string"},
                    {"id": "origem", "name": "Origem (CONTA/CARTAO)", "type": "string"},
                    {"id": "valor", "name": "Valor (R$)", "type": "number"},
                ],
            },
        }

    def create_custom_artifact(
        self,
        name: str,
        chart_type: str,
        data_source: str,
        fields: List[str],
        description: Optional[str] = None,
        filters: Optional[Dict[str, Any]] = None,
        visible_in: Optional[List[str]] = None,
    ) -> int:
        """Cria uma nova definição de artefato dinâmico com validação estrita de fontes e colunas."""
        name = (name or "").strip()
        if not name:
            raise ValueError("Nome do artefato é obrigatório")

        chart_type = (chart_type or "").lower().strip()
        if chart_type not in VALID_CHART_TYPES:
            raise ValueError(f"Tipo de gráfico inválido: {chart_type}. Permitidos: {sorted(list(VALID_CHART_TYPES))}")

        data_source = (data_source or "").lower().strip()
        if data_source not in VALID_DATA_SOURCES:
            raise ValueError(
                f"Fonte de dados inválida: {data_source}. Permitidas: {sorted(list(VALID_DATA_SOURCES.keys()))}"
            )

        if not fields or not isinstance(fields, list):
            raise ValueError("Lista de campos não pode ser vazia")

        allowed = VALID_DATA_SOURCES[data_source]["allowed_fields"]
        invalid_fields = [f for f in fields if f not in allowed]
        if invalid_fields:
            raise ValueError(
                f"Campos inválidos para '{data_source}': {invalid_fields}. Permitidos: {list(allowed.keys())}"
            )

        visible = (
            visible_in
            if (visible_in is not None and isinstance(visible_in, list) and len(visible_in) > 0)
            else ["analytics"]
        )
        fields_json = json.dumps(fields)
        filters_json = json.dumps(filters or {})
        visible_json = json.dumps(visible)

        with self._conn() as conn:
            cursor = conn.execute(
                """INSERT INTO custom_artifacts
                   (name, description, chart_type, data_source, fields, filters, visible_in, user_id, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))""",
                (name, description or "", chart_type, data_source, fields_json, filters_json, visible_json, self.user_id),
            )
            return cursor.lastrowid

    def list_custom_artifacts(self, visible_in: Optional[str] = None) -> List[Dict[str, Any]]:
        """Lista os artefatos cadastrados, com filtro opcional por página de exibição."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM custom_artifacts "
                "WHERE (user_id = ? OR (user_id IS NULL AND ? = 1)) "
                "ORDER BY id ASC",
                (self.user_id, self.user_id)).fetchall()
            result = []
            for r in rows:
                try:
                    vis = json.loads(r["visible_in"]) if r["visible_in"] else ["analytics"]
                except Exception:
                    vis = ["analytics"]
                if visible_in and visible_in not in vis:
                    continue
                try:
                    flds = json.loads(r["fields"]) if r["fields"] else []
                except Exception:
                    flds = []
                try:
                    flts = json.loads(r["filters"]) if r["filters"] else {}
                except Exception:
                    flts = {}
                result.append(
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "description": r["description"] or "",
                        "chart_type": r["chart_type"],
                        "data_source": r["data_source"],
                        "fields": flds,
                        "filters": flts,
                        "visible_in": vis,
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                    }
                )
            return result

    def get_custom_artifact(self, artifact_id: int) -> Optional[Dict[str, Any]]:
        """Busca definição de um artefato pelo ID."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM custom_artifacts WHERE id = ? "
                "AND (user_id = ? OR (user_id IS NULL AND ? = 1))",
                (artifact_id, self.user_id, self.user_id)).fetchone()
            if not row:
                return None
            try:
                vis = json.loads(row["visible_in"]) if row["visible_in"] else ["analytics"]
            except Exception:
                vis = ["analytics"]
            try:
                flds = json.loads(row["fields"]) if row["fields"] else []
            except Exception:
                flds = []
            try:
                flts = json.loads(row["filters"]) if row["filters"] else {}
            except Exception:
                flts = {}
            return {
                "id": row["id"],
                "name": row["name"],
                "description": row["description"] or "",
                "chart_type": row["chart_type"],
                "data_source": row["data_source"],
                "fields": flds,
                "filters": flts,
                "visible_in": vis,
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }

    def delete_custom_artifact(self, artifact_id: int) -> bool:
        """Exclui um artefato pelo ID."""
        with self._conn() as conn:
            cursor = conn.execute(
                "DELETE FROM custom_artifacts WHERE id = ? "
                "AND (user_id = ? OR (user_id IS NULL AND ? = 1))",
                (artifact_id, self.user_id, self.user_id))
            return cursor.rowcount > 0

    def get_custom_artifact_data(self, artifact_id: int) -> Dict[str, Any]:
        """Executa a consulta SQL parametrizada de forma segura e prepara dados para Chart.js e Excel."""
        art = self.get_custom_artifact(artifact_id)
        if not art:
            raise ValueError(f"Artefato {artifact_id} não encontrado")

        source_cfg = VALID_DATA_SOURCES.get(art["data_source"])
        if not source_cfg:
            raise ValueError(f"Fonte '{art['data_source']}' inválida")

        table = source_cfg["table"]
        allowed = source_cfg["allowed_fields"]
        chart_type = art["chart_type"]
        fields = art["fields"]

        label_field = fields[0]
        metric_fields = fields[1:] if len(fields) > 1 else []

        # Determina agrupamento se gráfico circular ou se label for categórico com métrica numérica
        should_group = chart_type in ("doughnut", "pie") or (
            label_field in ("setor", "categoria", "tipo", "origem", "mes_ano") and bool(metric_fields)
        )

        # Fonte com dono (posicoes/proventos/transacoes/snapshots):
        # artefato so le dado do proprio usuario.
        where_parts = ["(user_id = ? OR (user_id IS NULL AND ? = 1))"]
        params = [self.user_id, self.user_id]
        filters = art.get("filters") or {}
        for k, v in filters.items():
            if k in allowed and v is not None and str(v).strip() != "":
                where_parts.append(f"{k} = ?")
                params.append(v)

        if should_group:
            select_parts = [f"{allowed[label_field]} AS {label_field}"]
            for m in metric_fields:
                expr = allowed[m]
                select_parts.append(f"SUM({expr}) AS {m}")
            sql = f"SELECT {', '.join(select_parts)} FROM {table}"
            if where_parts:
                sql += " WHERE " + " AND ".join(where_parts)
            sql += f" GROUP BY {allowed[label_field]}"
            if metric_fields:
                sql += f" ORDER BY {metric_fields[0]} DESC"
        else:
            select_parts = []
            for f in fields:
                expr = allowed[f]
                select_parts.append(f"{expr} AS {f}" if expr != f else f)
            sql = f"SELECT {', '.join(select_parts)} FROM {table}"
            if where_parts:
                sql += " WHERE " + " AND ".join(where_parts)
            order = source_cfg.get("default_order")
            if order:
                sql += f" ORDER BY {order}"

        sql += " LIMIT 150"

        with self._conn() as conn:
            raw_rows = [dict(r) for r in conn.execute(sql, params).fetchall()]

        labels: List[str] = []
        values: List[float] = []
        datasets: List[Dict[str, Any]] = []

        if raw_rows:
            labels = [str(r.get(label_field, "")) for r in raw_rows]
            active_metrics = metric_fields if metric_fields else [label_field]
            for m in active_metrics:
                m_vals = []
                for r in raw_rows:
                    val = r.get(m)
                    try:
                        m_vals.append(round(float(val), 2) if val is not None else 0.0)
                    except (ValueError, TypeError):
                        m_vals.append(0.0)
                datasets.append(
                    {
                        "label": m.replace("_", " ").title(),
                        "data": m_vals,
                        "field": m,
                    }
                )
                if not values:
                    values = m_vals

        return {
            "id": art["id"],
            "name": art["name"],
            "description": art["description"],
            "chart_type": art["chart_type"],
            "data_source": art["data_source"],
            "fields": fields,
            "filters": art["filters"],
            "visible_in": art["visible_in"],
            "labels": labels,
            "values": values,
            "datasets": datasets,
            "rows": raw_rows,
        }

    # ---------------------------------------------------------
    # GESTÃO DE METAS FINANCEIRAS (ROADMAP V3.0)
    # ---------------------------------------------------------
    def seed_default_goals(self) -> None:
        """Inicializa metas padrão se a tabela estiver vazia."""
        with self._conn() as conn:
            count = conn.execute("SELECT COUNT(*) as c FROM financial_goals").fetchone()["c"]
            if count == 0:
                for g in DEFAULT_GOAL_SEEDS:
                    conn.execute(
                        """
                        INSERT INTO financial_goals (tipo, titulo, ticker, valor_alvo, prazo_meses, notas)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (g["tipo"], g["titulo"], g.get("ticker"), g["valor_alvo"], g.get("prazo_meses"), g.get("notas"))
                    )

    def list_goals(self) -> List[Dict[str, Any]]:
        """Lista todas as metas financeiras cadastradas para o usuário atual."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM financial_goals WHERE (user_id = ? OR (user_id IS NULL AND ? = 1)) ORDER BY id ASC",
                (self.user_id, self.user_id)
            ).fetchall()
            return [dict(r) for r in rows]

    def create_goal(
        self,
        tipo: str,
        titulo: str,
        valor_alvo: float,
        ticker: Optional[str] = None,
        prazo_meses: Optional[int] = None,
        notas: Optional[str] = None
    ) -> int:
        """Cria uma nova meta financeira vinculada ao usuário atual."""
        if tipo not in ("renda_passiva", "patrimonio", "acoes_ticker", "aporte_mensal", "custom"):
            raise ValueError(f"Tipo de meta inválido: {tipo}")
        if valor_alvo <= 0:
            raise ValueError("O valor alvo deve ser maior que zero.")

        ticker_clean = ticker.strip().upper() if ticker else None

        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO financial_goals (tipo, titulo, ticker, valor_alvo, prazo_meses, notas, user_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (tipo, titulo.strip(), ticker_clean, float(valor_alvo), prazo_meses, notas, self.user_id)
            )
            return cur.lastrowid

    def update_goal(
        self,
        goal_id: int,
        tipo: str,
        titulo: str,
        valor_alvo: float,
        ticker: Optional[str] = None,
        prazo_meses: Optional[int] = None,
        notas: Optional[str] = None
    ) -> bool:
        """Atualiza uma meta existente do usuário atual."""
        if tipo not in ("renda_passiva", "patrimonio", "acoes_ticker", "aporte_mensal", "custom"):
            raise ValueError(f"Tipo de meta inválido: {tipo}")
        if valor_alvo <= 0:
            raise ValueError("O valor alvo deve ser maior que zero.")

        ticker_clean = ticker.strip().upper() if ticker else None

        with self._conn() as conn:
            cur = conn.execute(
                """
                UPDATE financial_goals
                SET tipo = ?, titulo = ?, ticker = ?, valor_alvo = ?, prazo_meses = ?, notas = ?, updated_at = datetime('now')
                WHERE id = ? AND (user_id = ? OR (user_id IS NULL AND ? = 1))
                """,
                (tipo, titulo.strip(), ticker_clean, float(valor_alvo), prazo_meses, notas, goal_id, self.user_id, self.user_id)
            )
            return cur.rowcount > 0

    def delete_goal(self, goal_id: int) -> bool:
        """Exclui uma meta existente do usuário atual."""
        with self._conn() as conn:
            cur = conn.execute(
                "DELETE FROM financial_goals WHERE id = ? AND (user_id = ? OR (user_id IS NULL AND ? = 1))",
                (goal_id, self.user_id, self.user_id)
            )
            return cur.rowcount > 0

    def get_goals_with_progress(self) -> List[Dict[str, Any]]:
        """Recupera as metas calculando o progresso atual em tempo real contra o SQLite."""
        goals = self.list_goals()
        positions = self.load_positions()

        # Cache e agregações
        total_patrimonio = sum(p.valor_total or ((p.qtd_antes + p.qtd_aporte) * p.preco_atual) for p in positions)
        proj_anual_div = sum((p.div_proj or 0.0) * (p.qtd_antes + p.qtd_aporte) for p in positions)
        proj_mensal_div = round(proj_anual_div / 12.0, 2)

        # Histórico de dividendos reais recebidos nos últimos 12 meses
        with self._conn() as conn:
            div_row = conn.execute(
                """
                SELECT SUM(valor_total) as total_div
                FROM dividends_received
                WHERE data_pagamento >= date('now', '-365 days')
                  AND (user_id = ? OR (user_id IS NULL AND ? = 1))
                """,
                (self.user_id, self.user_id),
            ).fetchone()
            total_div_12m = float(div_row["total_div"] or 0.0)
            real_mensal_div = round(total_div_12m / 12.0, 2)

            # Aporte médio mensal realizado nos últimos 3 meses (transações de investimento)
            inv_row = conn.execute(
                """
                SELECT SUM(t.valor) as total_inv
                FROM transacoes t
                JOIN expense_categories c ON t.categoria_id = c.id
                WHERE c.kind = 'investimento' AND t.tipo = 'DEBIT' AND t.data >= date('now', '-90 days')
                  AND (t.user_id = ? OR (t.user_id IS NULL AND ? = 1))
                """,
                (self.user_id, self.user_id),
            ).fetchone()
            total_inv_90d = float(inv_row["total_inv"] or 0.0)
            media_aporte_mensal = round(total_inv_90d / 3.0, 2) if total_inv_90d > 0 else 0.0

        positions_by_ticker = {p.ticker.upper(): p for p in positions}

        results: List[Dict[str, Any]] = []
        for g in goals:
            tipo = g["tipo"]
            alvo = float(g["valor_alvo"])
            atual = 0.0
            unidade = "R$"

            if tipo == "renda_passiva":
                atual = max(proj_mensal_div, real_mensal_div)
                unidade = "R$/mês"
            elif tipo == "patrimonio":
                atual = total_patrimonio
                unidade = "R$"
            elif tipo == "acoes_ticker":
                unidade = "ações"
                t = (g["ticker"] or "").upper()
                pos = positions_by_ticker.get(t)
                if pos:
                    atual = float(pos.qtd_antes + pos.qtd_aporte)
                else:
                    atual = 0.0
            elif tipo == "aporte_mensal":
                atual = media_aporte_mensal
                unidade = "R$/mês"
            else:
                atual = 0.0
                unidade = "pts"

            pct = round(min(100.0, (atual / alvo) * 100), 1) if alvo > 0 else 0.0
            restante = max(0.0, round(alvo - atual, 2))
            concluida = (atual >= alvo)

            # Estimativa de tempo restante (em meses)
            meses_restantes: Optional[int] = None
            if not concluida and restante > 0:
                if tipo == "patrimonio" and media_aporte_mensal > 0:
                    meses_restantes = int(restante / media_aporte_mensal)
                elif g.get("prazo_meses"):
                    meses_restantes = g["prazo_meses"]

            results.append({
                "id": g["id"],
                "tipo": tipo,
                "titulo": g["titulo"],
                "ticker": g["ticker"],
                "valor_alvo": alvo,
                "valor_atual": round(atual, 2),
                "unidade": unidade,
                "progresso_pct": pct,
                "restante": restante,
                "concluida": concluida,
                "prazo_meses": g["prazo_meses"],
                "meses_restantes": meses_restantes,
                "notas": g["notas"],
                "created_at": g["created_at"]
            })

        return results

    # ---------------------------------------------------------
    # ALERTAS DE MUDANÇA DE TESE (EARLY WARNING NLP ROADMAP V3.0)
    # ---------------------------------------------------------
    def record_thesis_alert(
        self,
        ticker: str,
        risk_type: str,
        severity: str,
        headline: str,
        snippet: str,
        source: str = "google_rss"
    ) -> int:
        """Registra um alerta crítico de quebra ou mudança de tese Barsi."""
        ticker = ticker.strip().upper()
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO thesis_alerts (ticker, risk_type, severity, headline, snippet, source, user_id, active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, datetime('now'))
                """,
                (ticker, risk_type, severity, headline.strip(), snippet.strip(), source, self.user_id)
            )
            return cur.lastrowid

    def list_thesis_alerts(self, ticker: Optional[str] = None, active_only: bool = True) -> List[Dict[str, Any]]:
        """Lista alertas de mudança de tese com filtros opcionais."""
        query = ("SELECT * FROM thesis_alerts "
                 "WHERE (user_id = ? OR (user_id IS NULL AND ? = 1))")
        params: List[Any] = [self.user_id, self.user_id]
        if ticker:
            query += " AND ticker = ?"
            params.append(ticker.strip().upper())
        if active_only:
            query += " AND active = 1"
        query += " ORDER BY id DESC"

        with self._conn() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def dismiss_thesis_alert(self, alert_id: int) -> bool:
        """Marca um alerta como reconhecido/arquivado pelo investidor."""
        with self._conn() as conn:
            cur = conn.execute(
                """
                UPDATE thesis_alerts
                SET active = 0, dismissed_at = datetime('now')
                WHERE id = ?
                  AND (user_id = ? OR (user_id IS NULL AND ? = 1))
                """,
                (alert_id, self.user_id, self.user_id)
            )
            return cur.rowcount > 0

