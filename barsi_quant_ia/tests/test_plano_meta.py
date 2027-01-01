"""Roadmap 3.3: alocacao ligada ao caixa real e a meta.

Conta conferida a mao sem rendimento/crescimento/reforco, ausencia de
caixa declarada sem inventar patrimonio, premissas editaveis validadas
e a tela de Aportes (mesma web/app) com o card da trajetoria.
"""
from datetime import date
from pathlib import Path

from starlette.testclient import TestClient

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.api.http import app
from barsi.config import settings
from barsi.domain.models import Position
from barsi.infra.security import create_session_token
from barsi.services.plano_meta import _aporte_no_mes, simular

SRC = Path(__file__).resolve().parents[1] / "src" / "barsi"


def _client(uid=1):
    client = TestClient(app)
    token = create_session_token(
        user_id=uid, username=f"plano{uid}", role="investidor",
        secret_key=settings.secret_key)
    client.cookies.set("barsi_session", token)
    return client


def _seed(uid=1, com_caixa=True):
    repo = BudgetRepository(settings.sqlite_db_path, user_id=uid)
    repo.save_positions([
        Position(ticker="MXRF11", row_index=1, empresa="Maxi Renda",
                 setor="FIIs", qtd_antes=100, preco_atual=10.0,
                 div_proj=0.96, preco_teto=11.0, margem_seguranca=10.0,
                 custo_medio=9.0),
    ])  # bolsa = 100 x R$ 10 = R$ 1.000; DY 9,6% passa no piso de 9%
    repo.definir_aporte_mensal(750.0, date.today().isoformat())
    if com_caixa:
        repo.registrar_saldo_caixa(date.today().isoformat(), 9000.0)
    return repo


def test_conta_a_mao_sem_rendimento():
    # 1.000 + 100 hoje + 100/mes: em 6 meses 1.700; meta 2.000 no
    # mes 9 com o aporte e no mes 10 sem; faltam 300 no prazo, ou
    # seja +50/mes por 6 meses ou 300 unicos hoje (sem rendimento).
    r = simular(1000.0, 100.0, date(2027, 1, 15),
                [(date(2027, 1, 1), 100.0)], meta=2000.0,
                rentabilidade_anual_pct=0.0, crescimento_aporte_pct=0.0,
                reforco_dezembro=0.0, prazo_meses=6)
    assert r["patrimonio_no_prazo_com_aporte"] == 1700.0
    assert r["patrimonio_no_prazo_sem_aporte"] == 1600.0
    assert r["chegada_com_aporte"] == {"meses": 9, "ano_mes": "2027-10"}
    assert r["chegada_sem_aporte"] == {"meses": 10, "ano_mes": "2027-11"}
    assert r["diferenca_meses"] == 1
    assert r["fecha_no_prazo"] is False
    assert r["aporte_extra_mensal_necessario"] == 50.0
    assert r["reforco_unico_hoje_necessario"] == 300.0


def test_agenda_programado_e_crescimento():
    agenda = [(date(2026, 12, 26), 750.0), (date(2027, 1, 1), 790.35)]
    assert _aporte_no_mes(agenda, 5.38, 2027, 1) == 790.35
    assert _aporte_no_mes(agenda, 5.38, 2027, 12) == 790.35
    # 12 meses depois da vigencia do programado: +5,38%
    assert round(_aporte_no_mes(agenda, 5.38, 2028, 1), 2) == 832.87


def test_endpoint_liga_caixa_aporte_e_meta():
    _seed()
    client = _client()
    resp = client.get(
        "/api/plano-meta?meta=20000&rentabilidade_anual_pct=0"
        "&crescimento_aporte_pct=0&reforco_dezembro=0&prazo_meses=10")
    assert resp.status_code == 200
    d = resp.json()
    assert d["disponivel"] is True
    assert d["bolsa"] == 1000.0 and d["caixa"] == 9000.0
    assert d["patrimonio_total"] == 10000.0
    assert d["aporte_mensal"] == 750.0
    # teto de 40% por ativo: aloca 300 (30 cotas), sobra 450 em caixa
    assert d["sugestao"]["total_alocado"] == 300.0
    assert d["sugestao"]["caixa_restante"] == 450.0
    assert d["bolsa_apos_aporte"] == 1300.0
    assert d["caixa_apos_aporte"] == 9450.0
    assert d["patrimonio_apos_aporte"] == 10750.0
    t = d["trajetoria"]
    # 10.750 + 750x10 = 18.250 com; 10.000 + 750x10 = 17.500 sem
    assert t["patrimonio_no_prazo_com_aporte"] == 18250.0
    assert t["patrimonio_no_prazo_sem_aporte"] == 17500.0
    assert t["fecha_no_prazo"] is False
    assert t["aporte_extra_mensal_necessario"] == 175.0
    assert t["reforco_unico_hoje_necessario"] == 1750.0
    assert t["chegada_com_aporte"]["meses"] == 13
    assert t["chegada_sem_aporte"]["meses"] == 14
    assert d["premissas"]["meta"] == 20000.0
    assert "sem ordem e sem promessa" in d["aviso"]


def test_sem_caixa_declara_ausencia_sem_inventar():
    _seed(com_caixa=False)
    d = _client().get("/api/plano-meta").json()
    assert d["disponivel"] is False
    assert d["caixa"] is None
    assert d["patrimonio_total"] is None
    assert d["trajetoria"] is None
    assert "Sem caixa confirmado" in d["motivo"]
    # a sugestao do motor continua existindo, sem fingir patrimonio
    assert d["sugestao"]["total_alocado"] == 300.0


def test_premissa_invalida_e_anonimo():
    _seed()
    client = _client()
    assert client.get("/api/plano-meta?meta=-1").status_code == 422
    assert client.get(
        "/api/plano-meta?rentabilidade_anual_pct=500").status_code == 422
    assert client.get("/api/plano-meta?prazo_meses=0").status_code == 422
    assert TestClient(app).get("/api/plano-meta").status_code == 401


def test_snapshot_carrega_plano_e_tela_mostra_card():
    _seed()
    client = _client()
    snap = client.get("/api/sync/snapshot").json()
    assert snap["plano_meta"]["disponivel"] is True
    assert snap["plano_meta"]["patrimonio_total"] == 10000.0
    assert snap["plano_meta"]["premissas"]["meta"] == 100000.0

    tela = (SRC / "api" / "templates" / "aportes.html").read_text(
        encoding="utf-8")
    assert 'id="plano-meta"' in tela
    assert "/api/plano-meta" in tela
    assert "sem ordem e sem promessa" in tela
    assert "Precisa de reforço" in tela
    sw = (SRC / "api" / "static" / "service-worker.js").read_text(
        encoding="utf-8")
    assert "barsi-pwa-v1.24" in sw


def test_acompanhamento_realizado_contra_plano(tmp_path):
    import sqlite3

    from barsi.services.plano_meta import montar_plano

    db = str(tmp_path / "plano.db")
    repo = BudgetRepository(db, user_id=1)
    repo.save_positions([
        Position(ticker="MXRF11", row_index=1, empresa="Maxi Renda",
                 setor="FIIs", qtd_antes=100, preco_atual=10.0,
                 div_proj=0.96, preco_teto=11.0, margem_seguranca=10.0,
                 custo_medio=9.0),
    ])  # bolsa 1.000, DY 9,6% contra meta de 10%
    repo.definir_aporte_mensal(750.0, "2026-10-01")
    repo.definir_aporte_mensal(790.35, "2027-01-01")
    repo.registrar_saldo_caixa("2027-01-01", 9000.0)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO saldo_caixa_registros (user_id, data, valor)"
            " VALUES (1, '2026-10-01', 9200.0)")
        conn.execute(
            "INSERT INTO portfolio_snapshots"
            " (data_snapshot, patrimonio_total, cotas_totais, user_id)"
            " VALUES ('2026-10-31', 800.0, 80, 1)")
        cat = conn.execute(
            "SELECT id FROM expense_categories"
            " WHERE kind = 'investimento' LIMIT 1").fetchone()
        if cat is None:
            cur = conn.execute(
                "INSERT INTO expense_categories (nome, kind)"
                " VALUES ('Investimentos', 'investimento')")
            cat_id = cur.lastrowid
        else:
            cat_id = cat[0]
        for fitid, data, valor in (
                ("a1", "2026-10-08", -700.0),
                ("a2", "2026-11-08", -800.0),
                ("a3", "2026-12-08", -750.0),
                ("a4", "2027-01-08", -100.0)):
            conn.execute(
                "INSERT INTO transacoes (fitid, data, mes_ano, tipo,"
                " valor, descricao, categoria, categoria_id, user_id)"
                " VALUES (?, ?, ?, 'DEBIT', ?, 'aporte',"
                " 'Aporte Ações/FIIs', ?, 1)",
                (fitid, data, data[:7], valor, cat_id))
        conn.commit()

    d = montar_plano(repo, meta=20000.0, rentabilidade_anual_pct=0.0,
                     crescimento_aporte_pct=0.0, reforco_dezembro=0.0,
                     prazo_meses=48, hoje=date(2027, 1, 10))
    ac = d["acompanhamento"]
    assert ac["dy"]["dy_carteira_pct"] == 9.6
    assert ac["dy"]["diferenca_pp"] == -0.4
    assert ac["dy"]["renda_anual_estimada"] == 96.0
    ar = ac["aporte_realizado"]
    assert [m["realizado"] for m in ar["meses_fechados"]] == [
        700.0, 800.0, 750.0]
    assert ar["total_realizado"] == 2250.0
    assert ar["total_planejado"] == 2250.0
    assert ar["diferenca"] == 0.0
    assert ar["mes_corrente"]["realizado"] == 100.0
    dv = ac["desvio"]
    # base 31/10: bolsa 800 + caixa 9.200 = 10.000; em 10/01 sao
    # 2 meses inteiros decorridos, esperado sem rendimento:
    # 10.000 + 2 x 790,35 = 11.580,70
    assert dv["patrimonio_base"] == 10000.0
    assert dv["meses_decorridos"] == 2
    assert dv["esperado_hoje_simulado"] == 11580.70
    assert dv["patrimonio_hoje"] == 10000.0
    assert dv["desvio_valor"] == -1580.70
    assert dv["desvio_meses"] == 3
    assert ac["pendencias"] == []


def test_acompanhamento_sem_base_declara_pendencia():
    _seed()
    d = _client().get("/api/plano-meta").json()
    ac = d["acompanhamento"]
    assert ac["dy"]["dy_carteira_pct"] == 9.6
    assert ac["desvio"] is None
    assert any("snapshot mensal anterior com ancora" in p
               for p in ac["pendencias"])
    tela = (SRC / "api" / "templates" / "aportes.html").read_text(
        encoding="utf-8")
    assert "DY da carteira (realizado, estimado)" in tela
    assert "Aporte realizado (OFX, 3 meses fechados)" in tela
    assert "Desvio contra a trajetória" in tela
