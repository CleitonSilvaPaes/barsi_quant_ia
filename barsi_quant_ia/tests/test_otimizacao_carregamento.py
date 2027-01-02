"""Otimizacao de carregamento e treinamento (2027-01-01).

Conexao reutilizada por thread, init uma vez por arquivo, cache de
series/resumo invalidado por stat e build_samples identico ao
sequencial. Medicoes na TV Box em docs/estudo-otimizacao-carregamento.md.
"""
import os
import sqlite3
import threading
from datetime import date, timedelta

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.adapters.history.conexao import conexao, fechar_conexoes, obter_conexao
from barsi.services.cotahist import resumo as resumo_cotahist
from barsi.services.series_precos import series_precos
from barsi.training.point_in_time import build_samples


def test_conexao_reutilizada_na_thread_e_rollback(tmp_path):
    db = str(tmp_path / "x.db")
    with conexao(db) as conn:
        conn.execute("CREATE TABLE t (v INTEGER)")
        conn.execute("INSERT INTO t VALUES (1)")
    assert obter_conexao(db) is obter_conexao(db)
    try:
        with conexao(db) as conn:
            conn.execute("INSERT INTO t VALUES (2)")
            raise RuntimeError("falha")
    except RuntimeError:
        pass
    with conexao(db, commit=False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1
    fechar_conexoes(db)


def test_conexao_troca_de_arquivo_nao_le_inode_velho(tmp_path):
    db = tmp_path / "x.db"
    with conexao(str(db)) as conn:
        conn.execute("CREATE TABLE t (v INTEGER)")
        conn.execute("INSERT INTO t VALUES (1)")
    novo = tmp_path / "novo.db"
    c = sqlite3.connect(novo)
    c.execute("CREATE TABLE t (v INTEGER)")
    c.execute("INSERT INTO t VALUES (99)")
    c.commit()
    c.close()
    os.replace(novo, db)
    with conexao(str(db), commit=False) as conn:
        assert conn.execute("SELECT v FROM t").fetchone()[0] == 99
    fechar_conexoes(str(db))


def test_repo_init_uma_vez_e_dado_persiste(tmp_path):
    db = str(tmp_path / "repo.db")
    repo = BudgetRepository(db, user_id=1)
    assert repo.list_categories()
    # Segunda instancia nao repete schema/seeds, mas le o mesmo dado.
    repo2 = BudgetRepository(db, user_id=1)
    assert repo2.list_categories() == repo.list_categories()
    assert repo2.get_schema_version() == repo.get_schema_version()


def test_repo_concorrente_threads(tmp_path):
    db = str(tmp_path / "repo.db")
    BudgetRepository(db, user_id=1)
    erros = []

    def ler():
        try:
            for _ in range(5):
                BudgetRepository(db, user_id=1).load_positions()
        except Exception as exc:  # pragma: no cover
            erros.append(exc)

    threads = [threading.Thread(target=ler) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert erros == []


def _db_precos(tmp_path):
    db = str(tmp_path / "precos.db")
    repo = BudgetRepository(db, user_id=1)
    with repo._conn() as conn:
        conn.executemany(
            "INSERT INTO price_history (ticker, data_pregao,"
            " preco_fechamento) VALUES (?, ?, ?)",
            [("AAA3", "2026-01-02", 10.0), ("AAA3", "2026-01-05", 11.0),
             ("BBB4", "2026-01-02", 20.0)])
    return db, repo


def test_series_precos_cache_e_invalidacao(tmp_path):
    db, repo = _db_precos(tmp_path)
    listas, por_data = series_precos(db)
    assert listas == {"AAA3": [10.0, 11.0], "BBB4": [20.0]}
    assert por_data["AAA3"]["2026-01-05"] == 11.0
    listas2, _ = series_precos(db)
    assert listas2 is listas  # cache quente
    with repo._conn() as conn:
        conn.execute(
            "INSERT INTO price_history (ticker, data_pregao,"
            " preco_fechamento) VALUES ('AAA3', '2026-01-06', 12.0)")
    listas3, _ = series_precos(db)
    assert listas3["AAA3"] == [10.0, 11.0, 12.0]  # escrita invalida


def test_resumo_cotahist_totais_e_invalidacao(tmp_path):
    db, repo = _db_precos(tmp_path)
    with repo._conn() as conn:
        conn.executemany(
            "INSERT INTO precos_brutos_b3 (ticker, data_pregao, fechamento)"
            " VALUES (?, ?, ?)",
            [("AAA3", "2020-01-02", 10.0), ("AAA3", "2020-01-03", 11.0),
             ("BBB4", "2019-06-03", 20.0)])
    r = resumo_cotahist(db)
    assert r["linhas"] == 3 and r["tickers"] == 2
    assert r["data_min"] == "2019-06-03" and r["data_max"] == "2020-01-03"
    assert resumo_cotahist(db) is r
    with repo._conn() as conn:
        conn.execute(
            "INSERT INTO precos_brutos_b3 (ticker, data_pregao, fechamento)"
            " VALUES ('BBB4', '2021-01-04', 21.0)")
    assert resumo_cotahist(db)["linhas"] == 4


def test_build_samples_ordem_e_janelas():
    divs, funds = [], []
    d = date(2020, 1, 15)
    while d < date(2025, 1, 1):
        divs.append({"ticker": "AAA3", "data": d.isoformat(),
                     "valor_por_cota": 0.10})
        d += timedelta(days=30)
    d = date(2020, 1, 31)
    while d < date(2025, 1, 1):
        funds.append({"ticker": "AAA3", "data": d.isoformat(),
                      "preco": 10.0, "perenidade": 0.9, "roe": 0.15,
                      "deb_ebitda": 1.0, "lucro_por_acao": 2.0})
        d += timedelta(days=30)
    amostras = build_samples(divs, funds,
                             [date(2022, 1, 1), date(2023, 1, 1)])
    assert len(amostras) == 2
    assert all(a.label == 1 for a in amostras)
    assert all(len(a.features) == 11 for a in amostras)
    # Sem janela futura completa, nenhuma amostra inventada.
    assert build_samples(divs, funds, [date(2024, 12, 1)]) == []
