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
