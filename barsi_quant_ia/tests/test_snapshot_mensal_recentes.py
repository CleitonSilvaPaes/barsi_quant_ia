"""Regressao: snapshot mensal usa os meses recentes, nao os mais antigos.

Com mais de 12 meses de price_history, a reconstrucao pegava os 12
primeiros meses (ORDER BY ASC LIMIT) e dezembro nunca entrava na tabela.
"""
from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.domain.models import AcaoBarsi, Position

MESES = [
    "2025-11-28", "2025-12-30", "2026-01-30", "2026-02-27",
    "2026-03-31", "2026-04-30", "2026-05-29", "2026-06-30",
    "2026-07-31", "2026-08-31", "2026-09-30", "2026-10-30",
    "2026-11-30", "2026-12-30",
]


def _repo_com_historico(tmp_path):
    repo = BudgetRepository(str(tmp_path / "snap.db"))
    repo.persist_positions([
        Position(ticker="BBAS3", row_index=10, qtd_antes=100,
                 preco_atual=20.0, div_proj=2.0,
                 status_barsi=AcaoBarsi.ACUMULAR, setor="Bancos"),
    ])
    for i, dt in enumerate(MESES):
        repo.save_price_history("BBAS3", dt, 10.0 + i)
    return repo


def test_reconstrucao_grava_dezembro_sem_duplicar(tmp_path):
    repo = _repo_com_historico(tmp_path)

    snapshots = repo.build_real_portfolio_snapshots(limit_months=12)
    datas = [s["data_snapshot"] for s in snapshots]

    assert len(datas) == 12
    assert datas == sorted(datas)
    assert datas[-1] == "2026-12-30"
    assert "2025-11-28" not in datas
    assert "2025-12-30" not in datas
    # Dezembro/2026: 100 cotas x preco do fechamento do mes (10 + 13).
    assert snapshots[-1]["patrimonio_total"] == 2300.0

    # Reconstruir de novo nao duplica meses nem muda o fechamento.
    de_novo = repo.build_real_portfolio_snapshots(limit_months=12)
    assert [s["data_snapshot"] for s in de_novo] == datas
    assert len(repo.get_portfolio_snapshots(60)) == 12


def test_leitura_retorna_meses_recentes(tmp_path):
    repo = _repo_com_historico(tmp_path)
    repo.build_real_portfolio_snapshots(limit_months=12)

    ultimos = repo.get_portfolio_snapshots(3)
    assert [s["data_snapshot"] for s in ultimos] == [
        "2026-10-30", "2026-11-30", "2026-12-30",
    ]
    assert repo.get_portfolio_snapshots(1)[-1]["data_snapshot"] == "2026-12-30"


def test_price_history_retorna_pregoes_recentes(tmp_path):
    repo = _repo_com_historico(tmp_path)

    historico = repo.get_price_history("BBAS3", limit_days=2)
    assert [h["data_pregao"] for h in historico] == ["2026-11-30", "2026-12-30"]
