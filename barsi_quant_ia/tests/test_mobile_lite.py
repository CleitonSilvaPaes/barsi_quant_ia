"""Perfil lite do celular: snapshot materializado e fila pendente."""
import sqlite3

from barsi.mobile_lite import (
    confirmar_fila,
    listar_fila_pendente,
    materializar_snapshot,
    registrar_fila_pendente,
)

SNAPSHOT = {
    "gerado_em": "2026-12-27T12:00:00+00:00",
    "resumo": {
        "caixa": 1000.0, "caixa_data_base": "2026-12-23",
        "aporte_mensal": 750.0, "aporte_vigencia_inicio": "2026-12-26",
        "aporte_programado": {"valor": 790.35,
                              "vigencia_inicio": "2027-01-01"},
    },
    "posicoes": [{
        "ticker": "EXEMPLO3", "empresa": "Exemplo", "setor": "Energia",
        "qtd": 10, "preco": 20.0, "div_proj": 2.0, "preco_teto": 33.0,
        "margem_seguranca": 39.0, "custo_medio": 18.0,
    }],
    "proventos_anunciados": [{
        "ticker": "EXEMPLO3", "tipo": "jcp", "valor_por_acao": 0.1,
        "data_com": "2026-12-30", "data_pagamento": "2027-01-15",
        "fonte": "oficial",
    }],
    "proventos_recebidos": [{
        "ticker": "EXEMPLO3", "data_pagamento": "2026-12-10",
        "valor_total": 25.0, "valor_por_cota": 2.5, "quantidade": 10,
        "tipo": "DIVIDENDO", "fonte": "b3",
    }],
    "alertas_ativos": [{
        "ticker": "EXEMPLO3", "tipo": "preco_teto", "severidade": "alta",
        "titulo": "Acima do teto", "detalhe": "detalhe",
        "criado_em": "2026-12-27 09:00:00",
    }],
}


def test_materializar_snapshot_no_banco_local(tmp_path):
    db = str(tmp_path / "local.db")
    resultado = materializar_snapshot(db, SNAPSHOT)
    assert resultado == {"posicoes": 1,
                         "gerado_em": "2026-12-27T12:00:00+00:00"}
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT qtd_antes, preco_atual FROM positions"
            " WHERE ticker='EXEMPLO3'").fetchone() == (10, 20.0)
        assert conn.execute(
            "SELECT COUNT(*) FROM proventos_anunciados").fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM dividends_received").fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM thesis_alerts").fetchone()[0] == 1
        assert conn.execute(
            "SELECT valor FROM saldo_caixa_registros"
            " WHERE user_id=1").fetchone()[0] == 1000.0
        assert conn.execute(
            "SELECT COUNT(*) FROM aporte_mensal_config"
            " WHERE user_id=1").fetchone()[0] == 2
        assert conn.execute(
            "SELECT gerado_em FROM mobile_snapshot_meta"
            " WHERE id=1").fetchone()[0] == "2026-12-27T12:00:00+00:00"
    # Rematerializar substitui, nao duplica.
    materializar_snapshot(db, SNAPSHOT)
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM positions").fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM dividends_received").fetchone()[0] == 1


def test_fila_pendente_idempotente_e_ack(tmp_path):
    db = str(tmp_path / "local.db")
    evento = {"uuid": "11111111-1111-4111-8111-111111111111",
              "tipo": "aporte_registrado",
              "payload": {"valor": 750.0, "data": "2026-12-27"}}
    assert registrar_fila_pendente(db, [evento]) == 1
    assert registrar_fila_pendente(db, [evento]) == 0  # reenvio nao duplica
    assert listar_fila_pendente(db) == [evento]
    assert confirmar_fila(db, [evento["uuid"]]) == 1
    assert listar_fila_pendente(db) == []


def test_lite_sobe_sem_snapshot_e_health_responde(tmp_path):
    """Regressao da tela branca: /health no lite respondia 500.

    O detector de anomalia usa numpy, fora do APK; o health caia e
    o app, esperando resposta 2xx-4xx, nunca carregava a interface.
    Roda em subprocesso porque criar_app_local instala stubs e
    middleware no app global, o que nao pode vazar para a suite.
    """
    import os
    import subprocess
    import sys

    import barsi

    db = str(tmp_path / "local.db")
    codigo = (
        "from fastapi.testclient import TestClient\n"
        "from barsi.mobile_lite import criar_app_local\n"
        f"c = TestClient(criar_app_local({db!r}, 'token-teste'),"
        " raise_server_exceptions=False)\n"
        "assert c.get('/health').status_code == 200, c.get('/health').text\n"
        "origem = c.get('/api/mobile/origem')\n"
        "assert origem.status_code == 200\n"
        "assert origem.json()['snapshot_gerado_em'] is None\n"
        "r = c.get('/__mobile_auth?token=token-teste',"
        " follow_redirects=False)\n"
        "assert r.status_code == 303\n"
        "home = c.get('/', follow_redirects=False)\n"
        "assert home.status_code == 200, home.text[:200]\n"
        "print('lite ok')\n"
    )
    src = os.path.dirname(os.path.dirname(os.path.abspath(barsi.__file__)))
    env = {**os.environ, "PYTHONPATH": src}
    resultado = subprocess.run(
        [sys.executable, "-c", codigo], env=env,
        capture_output=True, text=True, timeout=120)
    assert resultado.returncode == 0, resultado.stderr[-2000:]
    assert "lite ok" in resultado.stdout


def test_paridade_snapshot_origem_local_e_aporte(tmp_path, monkeypatch):
    """Snapshot de banco conhecido materializa e o local le igual.

    Inclui aporte configurado: cockpit local nao pode zerar
    patrimonio, cotas, radar, proventos nem a sugestao de aporte.
    """
    from barsi.adapters.history.budget_repository import BudgetRepository
    from barsi.domain.models import Position
    from barsi.services.sync_offline import montar_snapshot

    origem_db = str(tmp_path / "origem.db")
    local_db = str(tmp_path / "local.db")
    repo = BudgetRepository(origem_db, user_id=1)
    repo.save_positions([
        Position(row_index=10, ticker="EXEMPLO3", empresa="Exemplo",
                 setor="Energia", qtd_antes=100, qtd_aporte=0,
                 preco_atual=20.0, div_proj=2.4, preco_teto=40.0,
                 margem_seguranca=50.0, custo_medio=18.0),
        Position(row_index=11, ticker="EXEMPLO11", empresa="Exemplo FII",
                 setor="FII", qtd_antes=50, qtd_aporte=0,
                 preco_atual=100.0, div_proj=12.0, preco_teto=133.0,
                 margem_seguranca=25.0, custo_medio=90.0),
    ])
    repo.definir_aporte_mensal(750.0, "2026-12-26")
    repo.registrar_saldo_caixa("2026-12-23", 1000.0)

    snapshot = montar_snapshot(repo)
    assert snapshot["origem"] == "primario"
    materializar_snapshot(local_db, snapshot)

    monkeypatch.setenv("BARSI_ENV", "mobile-lite")
    local = montar_snapshot(BudgetRepository(local_db, user_id=1))
    # Origem honesta e idade do snapshot original, nao "agora".
    assert local["origem"] == "servidor_local"
    assert local["gerado_em"] == snapshot["gerado_em"]
    for chave in ("patrimonio_bolsa", "caixa", "patrimonio_total",
                  "aporte_mensal", "total_ativos", "cotas_totais",
                  "renda_estimada_ano", "dy_medio_pct"):
        assert local["resumo"][chave] == snapshot["resumo"][chave], chave
    assert [p["ticker"] for p in local["posicoes"]] == \
        [p["ticker"] for p in snapshot["posicoes"]]
    assert local["alocacao_sugerida"]["total_alocado"] == \
        snapshot["alocacao_sugerida"]["total_alocado"] > 0
    assert local["alocacao_sugerida"]["orcamento"] == 750.0


def test_snapshot_inconsistente_nao_apaga_local(tmp_path):
    import pytest

    db = str(tmp_path / "local.db")
    materializar_snapshot(db, SNAPSHOT)
    quebrado = {"gerado_em": "2026-12-27T13:00:00+00:00",
                "resumo": {"patrimonio_bolsa": 9999.0}, "posicoes": []}
    with pytest.raises(ValueError):
        materializar_snapshot(db, quebrado)
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM positions").fetchone()[0] == 1


def test_cockpit_local_com_snapshot_e_aporte(tmp_path):
    """Cockpit local igual ao primario, aporte sugerido nao zerado."""
    import os
    import subprocess
    import sys

    import barsi

    db = str(tmp_path / "local.db")
    materializar_snapshot(db, SNAPSHOT)
    codigo = (
        "from fastapi.testclient import TestClient\n"
        "from barsi.mobile_lite import criar_app_local\n"
        f"c = TestClient(criar_app_local({db!r}, 'token-teste'),"
        " raise_server_exceptions=False)\n"
        "c.get('/__mobile_auth?token=token-teste',"
        " follow_redirects=False)\n"
        "s = c.get('/api/home/summary').json()\n"
        "assert s['patrimonio_total'] == 200.0, s\n"
        "assert s['cotas_totais'] == 10, s\n"
        "assert s['aporte_mensal_configurado'] == 750.0, s\n"
        "assert s['aporte_programado'] > 0, s\n"
        "assert s['novas_cotas'] > 0, s\n"
        "snap = c.get('/api/sync/snapshot').json()\n"
        "assert snap['origem'] == 'servidor_local', snap\n"
        "assert snap['gerado_em'] == '2026-12-27T12:00:00+00:00', snap\n"
        "print('cockpit local ok')\n"
    )
    src = os.path.dirname(os.path.dirname(os.path.abspath(barsi.__file__)))
    env = {**os.environ, "PYTHONPATH": src}
    resultado = subprocess.run(
        [sys.executable, "-c", codigo], env=env,
        capture_output=True, text=True, timeout=120)
    assert resultado.returncode == 0, resultado.stderr[-2000:]
    assert "cockpit local ok" in resultado.stdout
