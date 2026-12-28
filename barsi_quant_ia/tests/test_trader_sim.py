"""Testes automatizados do Simulador de Treino de Trader (MT5 / Book & Replay)."""

from __future__ import annotations

import os
import sqlite3

from starlette.testclient import TestClient

from barsi.adapters.history.user_repository import UserRepository
from barsi.api.http import app
from barsi.config import settings
from barsi.domain.trader_sim import (
    TAXA_B3_PCT,
    RecusaRiscoCamada0,
    TraderSimEngine,
    avaliar_camada0,
    calcular_medicao_criterio,
    calcular_ema,
    gerar_book_ofertas,
    gerar_candles_sinteticos,
    novo_estado_inicial,
    obter_tick_size,
)
from barsi.infra.security import create_session_token, decode_session_token
from barsi.services.trader_sim_service import TraderSimService


def test_gerar_candles_deterministico_e_tick_size():
    assert obter_tick_size("BBAS3") == 0.01
    assert obter_tick_size("WINFUT") == 5.0
    assert obter_tick_size("WDOFUT") == 0.5

    c1 = gerar_candles_sinteticos("BBAS3", "M5", qtd=60, seed=12345)
    c2 = gerar_candles_sinteticos("BBAS3", "M5", qtd=60, seed=12345)
    assert c1 == c2
    assert len(c1) == 60
    for c in c1:
        assert c["low"] <= min(c["open"], c["close"])
        assert c["high"] >= max(c["open"], c["close"])
        assert c["volume"] >= 100

    w = gerar_candles_sinteticos("WINFUT", "M5", qtd=40, seed=7)
    for c in w:
        assert c["open"] % 5.0 == 0.0
        assert c["close"] % 5.0 == 0.0

    ema9 = calcular_ema([c["close"] for c in c1], 9)
    assert len(ema9) == 60
    assert all(v is None for v in ema9[:8])
    assert ema9[8] is not None


def test_book_ofertas_ordenacao_imbalance_e_minha_ordem():
    candle = {"ts": 1700000000, "label": "01/06 10:00", "open": 25.0, "high": 25.4, "low": 24.8, "close": 25.2, "volume": 10000}
    book_base = gerar_book_ofertas(candle, tick_size=0.01, niveis=8, seed=99)
    assert book_base["best_bid"] < book_base["best_ask"]
    assert book_base["spread"] > 0
    assert -1.0 <= book_base["imbalance"] <= 1.0
    assert len(book_base["bids"]) == 8
    assert len(book_base["asks"]) == 8
    assert len(book_base["negocios"]) == 12

    bids_p = [b["preco"] for b in book_base["bids"]]
    asks_p = [a["preco"] for a in book_base["asks"]]
    assert bids_p == sorted(bids_p, reverse=True)
    assert asks_p == sorted(asks_p)

    alvo = book_base["bids"][2]["preco"]
    book_ordem = gerar_book_ofertas(
        candle,
        tick_size=0.01,
        niveis=8,
        seed=99,
        ordens_pendentes=[{"preco_gatilho": alvo, "status": "pendente"}],
    )
    marcados = [b for b in book_ordem["bids"] if b["minha_ordem"]]
    assert len(marcados) == 1
    assert marcados[0]["preco"] == alvo


def test_engine_market_long_short_parcial_e_taxas():
    estado = novo_estado_inicial(100000.0)
    candle1 = {"ts": 1, "label": "10:00", "open": 20.0, "high": 20.2, "low": 19.9, "close": 20.0, "volume": 1000}
    book1 = {"best_bid": 19.99, "best_ask": 20.00}

    # Compra 200 @ best_ask (20.00)
    trades = TraderSimEngine.executar_ordem_mercado(estado, "BUY", 200, book1, candle1, ticker="BBAS3")
    assert trades == []
    assert estado["posicao"]["quantidade"] == 200
    assert estado["posicao"]["preco_medio"] == 20.00
    taxa_entrada = round(200 * 20.00 * TAXA_B3_PCT, 2)
    assert estado["saldo_atual"] == round(100000.0 - taxa_entrada, 2)

    # Redução parcial de 100 @ best_bid (21.00)
    candle2 = {"ts": 2, "label": "10:05", "open": 20.5, "high": 21.1, "low": 20.4, "close": 21.0, "volume": 1500}
    book2 = {"best_bid": 21.00, "best_ask": 21.01}
    trades_p = TraderSimEngine.executar_ordem_mercado(estado, "SELL", 100, book2, candle2, ticker="BBAS3")
    assert len(trades_p) == 1
    assert trades_p[0]["lado"] == "LONG"
    assert trades_p[0]["quantidade"] == 100
    assert trades_p[0]["pnl_bruto"] == 100.0
    assert trades_p[0]["pnl_liquido"] < 100.0  # descontou taxas B3
    assert estado["posicao"]["quantidade"] == 100

    # Venda de 200 reverte de +100 para -100 (SHORT)
    trades_rev = TraderSimEngine.executar_ordem_mercado(estado, "SELL", 200, book2, candle2, ticker="BBAS3")
    assert len(trades_rev) == 1
    assert estado["posicao"]["quantidade"] == -100
    assert estado["posicao"]["preco_medio"] == 21.00

    # Recomprar 100 com queda para 20.00 (lucro no SHORT)
    candle3 = {"ts": 3, "label": "10:10", "open": 20.5, "high": 20.6, "low": 19.9, "close": 20.0, "volume": 1200}
    book3 = {"best_bid": 19.99, "best_ask": 20.00}
    trades_s = TraderSimEngine.executar_ordem_mercado(estado, "BUY", 100, book3, candle3, ticker="BBAS3")
    assert len(trades_s) == 1
    assert trades_s[0]["lado"] == "SHORT"
    assert trades_s[0]["pnl_bruto"] == 100.0
    assert estado["posicao"]["quantidade"] == 0

    stats = TraderSimEngine.calcular_estatisticas(100000.0, estado["saldo_atual"], 0.0, estado["drawdown_max_pct"], trades_p + trades_rev + trades_s)
    assert stats["total_trades"] == 3
    assert stats["vencedores"] == 3
    assert stats["win_rate_pct"] == 100.0


def test_engine_limit_stop_e_sl_conservador_antes_de_tp():
    estado = novo_estado_inicial(50000.0)
    # Ordem BUY LIMIT em 25.00 com SL 24.50 e TP 26.00
    TraderSimEngine.registrar_ordem_pendente(
        estado, "BUY", "LIMIT", 100, preco_gatilho=25.00, stop_loss=24.50, take_profit=26.00, criado_em="10:00"
    )
    # Ordem BUY STOP em 27.00
    TraderSimEngine.registrar_ordem_pendente(
        estado, "BUY", "STOP", 100, preco_gatilho=27.00, criado_em="10:00"
    )

    # Candle não atinge gatilhos
    c_neutro = {"ts": 1, "label": "10:05", "open": 25.5, "high": 25.8, "low": 25.2, "close": 25.6, "volume": 500}
    assert TraderSimEngine.processar_candle(estado, c_neutro, ticker="BBAS3") == []
    assert estado["posicao"]["quantidade"] == 0
    assert len(estado["ordens_pendentes"]) == 2

    # Candle atinge BUY LIMIT (low=24.40) E ambos SL (24.50) e TP (26.00) -> conservador: SL executa primeiro!
    c_whipsaw = {"ts": 2, "label": "10:10", "open": 25.6, "high": 26.2, "low": 24.4, "close": 25.9, "volume": 3000}
    fechados = TraderSimEngine.processar_candle(estado, c_whipsaw, ticker="BBAS3")
    assert len(fechados) == 1
    assert fechados[0]["motivo_saida"] == "stop_loss"
    assert fechados[0]["preco_saida"] == 24.50
    assert fechados[0]["pnl_bruto"] == -50.0
    assert estado["posicao"]["quantidade"] == 0

    # Candle atinge BUY STOP em 27.00
    c_alta = {"ts": 3, "label": "10:15", "open": 26.0, "high": 27.3, "low": 25.9, "close": 27.2, "volume": 2000}
    TraderSimEngine.processar_candle(estado, c_alta, ticker="BBAS3")
    assert estado["posicao"]["quantidade"] == 100
    assert estado["posicao"]["preco_medio"] == 27.00
    assert estado["ordens_pendentes"] == []


def test_service_isolamento_db_e_multitenant(tmp_path):
    canonical_db = str(tmp_path / "barsi_memory.db")
    sqlite3.connect(canonical_db).close()

    svc = TraderSimService(canonical_db)
    assert svc.repo.db_path == os.path.join(str(tmp_path), "trader_sim.db")
    assert os.path.exists(svc.repo.db_path)

    # Histórico vazio -> fallback explícito para sintético
    s1 = svc.criar_sessao(user_id=1, ticker="BBAS3", timeframe="M5", modo_fonte="historico", seed=42)
    assert s1["modo_fonte"] == "sintetico_fallback"
    assert s1["progresso"]["atual"] == 40

    # Isolamento multi-tenant: usuário 2 não acessa sessão do usuário 1
    try:
        svc.obter_estado(s1["session_id"], user_id=2)
        assert False, "Usuário 2 não deveria acessar sessão do usuário 1"
    except KeyError:
        pass

    # Banco canônico permanece intacto (sem tabelas sim_*)
    conn = sqlite3.connect(canonical_db)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.close()
    assert "sim_sessions" not in tables
    assert "sim_trades" not in tables


def test_api_trader_sim_ciclo_completo_e_auth(tmp_path, monkeypatch):
    db_file = str(tmp_path / "api_canon.db")
    monkeypatch.setattr(settings, "sqlite_db_path", db_file)

    user_repo = UserRepository(db_file)
    user_repo.create_user("trader_um", "SenhaForte123!", role="investidor")
    user_repo.create_user("trader_dois", "SenhaForte456!", role="investidor")
    u1 = user_repo.get_by_username("trader_um")
    u2 = user_repo.get_by_username("trader_dois")

    client = TestClient(app)
    assert client.get("/api/trader-sim/sessions").status_code == 401

    # Login via token + CSRF de sessão para usuário 1
    t1 = create_session_token(u1["id"], u1["username"], u1["role"], settings.secret_key, jti="ts_u1_jti")
    d1 = decode_session_token(t1, settings.secret_key)
    csrf1 = user_repo.rotate_session_csrf(d1["jti"], user_id=d1["uid"])
    client.cookies.set("barsi_session", t1)
    client.cookies.set("barsi_csrf", csrf1)
    headers1 = {"X-CSRF-Token": csrf1}

    # Página HTML carrega script externo (CSP-safe)
    page = client.get("/trader-sim")
    assert page.status_code == 200
    assert '/static/js/trader_sim.js' in page.text
    assert 'ts-chart-canvas' in page.text

    # Criar sessão
    r_create = client.post(
        "/api/trader-sim/sessions",
        json={"ticker": "PETR4", "timeframe": "M5", "saldo_inicial": 100000, "qtd_candles": 80, "seed": 101},
        headers=headers1,
    )
    assert r_create.status_code == 200
    sess = r_create.json()
    sid = sess["session_id"]
    assert sess["ticker"] == "PETR4"
    assert sess["progresso"]["atual"] == 40
    assert sess["camada0"]["modo_risco"] == "avaliado"
    assert "stop obrigatório" in sess["camada0"]["regra"]
    assert "ts-camada0" in page.text and "ts-modo-risco" in page.text

    # Camada 0: abertura sem stop no modo avaliado e recusada com mensagem clara
    r_sem_stop = client.post(
        f"/api/trader-sim/sessions/{sid}/orders",
        json={"lado": "BUY", "tipo": "MARKET", "quantidade": 100},
        headers=headers1,
    )
    assert r_sem_stop.status_code == 400
    assert "sem stop" in r_sem_stop.json()["detail"]
    # Sem CSRF a escrita continua barrada (Camada 0 nao afrouxa a protecao)
    assert client.post(
        f"/api/trader-sim/sessions/{sid}/orders",
        json={"lado": "BUY", "tipo": "MARKET", "quantidade": 100},
    ).status_code in (400, 403)

    # Ordem MARKET BUY com stop declarado dentro do risco
    stop_buy = round(sess["book"]["best_ask"] * 0.98, 2)
    r_buy = client.post(
        f"/api/trader-sim/sessions/{sid}/orders",
        json={"lado": "BUY", "tipo": "MARKET", "quantidade": 100, "stop_loss": stop_buy},
        headers=headers1,
    )
    assert r_buy.status_code == 200
    assert r_buy.json()["posicao"]["quantidade"] == 100

    # Ordem LIMIT pendente + cancelamento via DELETE
    preco_lim = round(sess["book"]["best_bid"] - 0.50, 2)
    r_lim = client.post(
        f"/api/trader-sim/sessions/{sid}/orders",
        json={"lado": "BUY", "tipo": "LIMIT", "quantidade": 100,
              "preco_gatilho": preco_lim, "stop_loss": round(preco_lim * 0.98, 2)},
        headers=headers1,
    )
    assert r_lim.status_code == 200
    oid = r_lim.json()["ordens_pendentes"][0]["id"]

    r_del = client.delete(f"/api/trader-sim/sessions/{sid}/orders/{oid}", headers=headers1)
    assert r_del.status_code == 200
    assert r_del.json()["ordens_pendentes"] == []

    # Avançar 3 candles
    r_step = client.post(f"/api/trader-sim/sessions/{sid}/step", json={"passos": 3}, headers=headers1)
    assert r_step.status_code == 200
    assert r_step.json()["progresso"]["atual"] == 43

    # Flatten
    r_flat = client.post(f"/api/trader-sim/sessions/{sid}/flatten", headers=headers1)
    assert r_flat.status_code == 200
    flat_data = r_flat.json()
    assert flat_data["posicao"]["quantidade"] == 0
    assert flat_data["estatisticas"]["total_trades"] == 1

    # Multi-tenant: usuário 2 recebe 404 na sessão do usuário 1
    t2 = create_session_token(u2["id"], u2["username"], u2["role"], settings.secret_key, jti="ts_u2_jti")
    client.cookies.set("barsi_session", t2)
    assert client.get(f"/api/trader-sim/sessions/{sid}").status_code == 404


def test_margem_recusa_exposicao_maior_que_patrimonio():
    estado = novo_estado_inicial(10000.0)
    candle = {"ts": 1, "label": "10:00", "open": 20.0, "high": 20.2, "low": 19.9, "close": 20.0, "volume": 1000}
    book = {"best_bid": 19.99, "best_ask": 20.00}
    # 1.000.000 x R$ 20 = R$ 20 mi de exposição com R$ 10 mil: recusado
    try:
        TraderSimEngine.executar_ordem_mercado(estado, "BUY", 1_000_000, book, candle, ticker="BBAS3")
        assert False, "ordem sem margem deveria ser recusada"
    except ValueError as exc:
        assert "Margem insuficiente" in str(exc)
    assert estado["posicao"]["quantidade"] == 0
    # Ordem pendente também valida margem no registro
    try:
        TraderSimEngine.registrar_ordem_pendente(estado, "SELL", "LIMIT", 100_000, preco_gatilho=20.0)
        assert False, "pendente sem margem deveria ser recusada"
    except ValueError:
        pass
    # Dentro do patrimônio executa; fechar é sempre permitido
    TraderSimEngine.executar_ordem_mercado(estado, "BUY", 400, book, candle, ticker="BBAS3")
    assert estado["posicao"]["quantidade"] == 400
    TraderSimEngine.executar_ordem_mercado(estado, "SELL", 400, book, candle, ticker="BBAS3")
    assert estado["posicao"]["quantidade"] == 0


def test_liquidacao_por_margem_de_manutencao():
    # Short de 400 @ 20 com saldo 10.000: liquida quando o preço sobe ao
    # ponto em que o patrimônio cai a 20% da exposição.
    estado = novo_estado_inicial(10000.0)
    candle = {"ts": 1, "label": "10:00", "open": 20.0, "high": 20.2, "low": 19.9, "close": 20.0, "volume": 1000}
    book = {"best_bid": 20.00, "best_ask": 20.01}
    TraderSimEngine.executar_ordem_mercado(estado, "SELL", 400, book, candle, ticker="BBAS3")
    assert estado["posicao"]["quantidade"] == -400
    # Candle de alta forte cruza o preço de liquidação (~37,50)
    c_alta = {"ts": 2, "label": "10:05", "open": 30.0, "high": 40.0, "low": 29.0, "close": 39.0, "volume": 5000}
    fechados = TraderSimEngine.processar_candle(estado, c_alta, ticker="BBAS3")
    assert len(fechados) == 1
    assert fechados[0]["motivo_saida"] == "liquidacao_margem"
    assert estado["posicao"]["quantidade"] == 0
    # Patrimônio não fica profundamente negativo: liquidação preserva ~20%
    assert estado["saldo_atual"] > 0


def test_historico_forca_timeframe_d1(tmp_path):
    canonical_db = str(tmp_path / "barsi_memory.db")
    conn = sqlite3.connect(canonical_db)
    conn.execute(
        "CREATE TABLE precos_brutos_b3 (ticker TEXT, data_pregao TEXT, abertura REAL,"
        " maxima REAL, minima REAL, fechamento REAL, volume REAL)"
    )
    for i in range(80):
        conn.execute(
            "INSERT INTO precos_brutos_b3 VALUES ('BBAS3', ?, 20.0, 20.5, 19.5, 20.2, 100000)",
            (f"2026-01-{(i % 28) + 1:02d}",),
        )
    conn.commit()
    conn.close()
    svc = TraderSimService(canonical_db)
    s = svc.criar_sessao(user_id=1, ticker="BBAS3", timeframe="M5", modo_fonte="historico", seed=1)
    assert s["modo_fonte"] == "historico"
    assert s["timeframe"] == "D1"
    assert s["candle_diario"] is True
    assert "Sem alavancagem" in s["margem"]["regra"]


def test_replay_continuo_em_blocos_sem_teto_e_sem_futuro(tmp_path):
    canonical_db = str(tmp_path / "barsi_memory.db")
    sqlite3.connect(canonical_db).close()
    svc = TraderSimService(canonical_db)
    s = svc.criar_sessao(user_id=1, ticker="BBAS3", timeframe="M5", seed=7)
    assert s["progresso"]["atual"] == 40
    assert s["progresso"]["total"] is None  # sintético: contínuo, sem teto
    assert len(s["candles"]) == 40
    sid = s["session_id"]
    # Atravessa o teto antigo de 180 com folga: 40 + 20*20 = 440
    for _ in range(20):
        s = svc.avancar(sid, user_id=1, passos=20)
        # Janela da tela nunca cresce e nunca expõe candle além do cursor
        assert len(s["candles"]) <= TraderSimService.JANELA_TELA
        assert s["candles"][-1]["ts"] == s["candle_atual"]["ts"]
        assert all(c["ts"] <= s["candle_atual"]["ts"] for c in s["candles"])
        # Buffer guardado limitado a janela + bloco, memória estável
        assert s["replay"]["buffer"] <= (
            TraderSimService.JANELA_TELA + TraderSimService.TAMANHO_BLOCO
        )
    assert s["progresso"]["atual"] == 440
    assert s["progresso"]["concluida"] is False
    assert s["status"] == "ativa"
    # Continuidade de preço/tempo entre blocos gerados sob demanda
    ts = [c["ts"] for c in s["candles"]]
    assert ts == sorted(ts) and len(set(ts)) == len(ts)


def test_replay_historico_em_blocos_ate_o_fim_do_dado(tmp_path):
    canonical_db = str(tmp_path / "barsi_memory.db")
    conn = sqlite3.connect(canonical_db)
    conn.execute(
        "CREATE TABLE precos_brutos_b3 (ticker TEXT, data_pregao TEXT, abertura REAL,"
        " maxima REAL, minima REAL, fechamento REAL, volume REAL)"
    )
    from datetime import date, timedelta

    inicio = date(2024, 1, 2)
    for i in range(400):
        d = inicio + timedelta(days=i)
        conn.execute(
            "INSERT INTO precos_brutos_b3 VALUES ('BBAS3', ?, 20.0, 20.5, 19.5, ?, 100000)",
            (d.isoformat(), 20.0 + (i % 10) * 0.1),
        )
    conn.commit()
    conn.close()
    svc = TraderSimService(canonical_db)
    s = svc.criar_sessao(user_id=1, ticker="BBAS3", modo_fonte="historico", seed=1)
    assert s["modo_fonte"] == "historico"
    assert s["progresso"]["total"] == 400
    sid = s["session_id"]
    for _ in range(30):
        s = svc.avancar(sid, user_id=1, passos=20)
        assert len(s["candles"]) <= TraderSimService.JANELA_TELA
        assert all(c["ts"] <= s["candle_atual"]["ts"] for c in s["candles"])
        if s["progresso"]["concluida"]:
            break
    assert s["progresso"]["atual"] == 400
    assert s["progresso"]["concluida"] is True
    assert s["status"] == "concluida"


def test_registro_contexto_liquido_e_painel(tmp_path):
    """Etapa 1: operação fechada vira linha de dataset com a conta conferindo."""
    canonical_db = str(tmp_path / "barsi_memory.db")
    sqlite3.connect(canonical_db).close()
    svc = TraderSimService(canonical_db)
    s = svc.criar_sessao(
        user_id=1, ticker="PETR4", timeframe="M5", seed=101,
        saldo_inicial=100000.0, corretagem_por_ordem=5.0,
    )
    sid = s["session_id"]
    assert s["painel_registro"]["total_operacoes"] == 0
    assert s["painel_registro"]["volume"]["marco"] == "descritivo"

    book = s["book"]
    ask = float(book["best_ask"])
    s = svc.enviar_ordem(
        sid, user_id=1, lado="BUY", tipo="MARKET", quantidade=100,
        stop_loss=round(ask * 0.98, 2), take_profit=round(ask * 1.04, 2),
        motivo="leitura_book", motivo_texto="imbalance comprador",
    )
    assert s["posicao"]["quantidade"] == 100
    assert s["posicao"]["contexto_entrada"]["motivo_entrada"] == "leitura_book"
    assert s["posicao"]["contexto_entrada"]["spread"] == book["spread"]

    s = svc.avancar(sid, user_id=1, passos=3)
    s = svc.zerar_posicao(sid, user_id=1)
    assert s["posicao"]["quantidade"] == 0

    registros = svc.repo.list_registros(user_id=1)
    assert len(registros) == 1
    r = registros[0]
    assert r["ticker"] == "PETR4"
    assert r["modo_fonte"] == "sintetico"
    assert r["timeframe"] == "M5"
    assert r["motivo_entrada"] == "leitura_book"
    assert r["motivo_texto"] == "imbalance comprador"
    assert r["stop_planejado"] is not None and r["take_planejado"] is not None
    assert r["modo_risco"] == "avaliado"
    assert r["regra_risco"] == "dentro_do_risco"
    assert r["risco_planejado"] is not None and 0 < r["risco_planejado"] <= 1000.0
    assert r["risco_pct_capital"] is not None and r["risco_pct_capital"] <= 1.0
    assert r["aderencia"] in ("seguiu_plano", "desviou_plano")
    assert r["duracao_candles"] == 3
    assert r["spread_entrada"] == book["spread"]
    assert r["spread_pago"] >= 0
    # Conta conferindo à mão: líquido final = bruto - taxas - corretagem - imposto.
    # Corretagem: R$ 5 na entrada + R$ 5 na saída.
    assert r["corretagem"] == 10.0
    esperado = round(r["pnl_bruto"] - r["taxas"] - r["corretagem"] - r["imposto"], 2)
    assert r["pnl_liquido_final"] == esperado
    # Mesmo dia simulado (M5): day trade 20% sem isenção sobre lucro, zero no prejuízo.
    assert r["regime_imposto"] == "day_trade"
    assert r["aliquota_pct"] == 20.0
    if r["pnl_liquido"] > 0:
        assert r["imposto"] == round(r["pnl_liquido"] * 0.20, 2)
    else:
        assert r["imposto"] == 0.0
    import json as _json
    contexto = _json.loads(r["contexto_json"])
    assert contexto["entrada"]["camada0"]["regra_aplicada"] == "dentro_do_risco"
    assert contexto["entrada"]["imbalance"] == book["imbalance"]
    assert contexto["saida"]["candle_ts"] > contexto["entrada"]["candle_ts"]

    painel = s["painel_registro"]
    assert painel["total_operacoes"] == 1
    assert painel["pnl_liquido_final_total"] == r["pnl_liquido_final"]
    assert painel["expectativa_liquida"] == r["pnl_liquido_final"]
    assert painel["incerteza_pp"] == 98.0  # 1 operação: não afirma nada
    assert painel["volume"]["faltam"] == 50
    assert "nenhuma vantagem afirmada" in painel["afirmacao"]
    assert painel["recentes"][0]["motivo_entrada"] == "leitura_book"
    # Isolamento: outro usuário não vê o registro.
    assert svc.repo.list_registros(user_id=2) == []


def test_oportunidade_nao_operada_contrafactual(tmp_path):
    """Oportunidade não operada fecha pela regra fixa andando com o replay."""
    canonical_db = str(tmp_path / "barsi_memory.db")
    sqlite3.connect(canonical_db).close()
    svc = TraderSimService(canonical_db)
    s = svc.criar_sessao(user_id=1, ticker="BBAS3", timeframe="M5", seed=7)
    sid = s["session_id"]
    s = svc.registrar_oportunidade(
        sid, user_id=1, motivo="leitura_book", quantidade_ref=100
    )
    assert s["oportunidade_registrada"] >= 1
    assert s["painel_registro"]["oportunidades"]["pendentes"] == 1
    assert s["posicao"]["quantidade"] == 0  # nada foi operado
    for _ in range(5):
        s = svc.avancar(sid, user_id=1, passos=20)
        if s["painel_registro"]["oportunidades"]["concluidas"] == 1:
            break
    opp = s["painel_registro"]["oportunidades"]
    assert opp["concluidas"] == 1
    assert opp["pendentes"] == 0
    assert opp["expectativa_contrafactual"] is not None
    registros_opp = svc.repo.list_oportunidades(user_id=1)
    assert registros_opp[0]["motivo_saida"] in (
        "stop_contrafactual", "alvo_contrafactual", "horizonte_contrafactual",
    )
    assert svc.repo.list_oportunidades(user_id=2) == []


def test_medicao_criterio_etapa2_com_baselines_e_quebras():
    # Dados anonimizados: 4 operacoes em 2 sessoes, 2 motivos, 2 modos.
    registros = [
        {"session_id": "s1", "pnl_liquido_final": 100.0,
         "motivo_entrada": "leitura_book", "modo_fonte": "sintetico"},
        {"session_id": "s1", "pnl_liquido_final": -50.0,
         "motivo_entrada": "leitura_book", "modo_fonte": "sintetico"},
        {"session_id": "s2", "pnl_liquido_final": 80.0,
         "motivo_entrada": "rompimento", "modo_fonte": "historico_b3"},
        {"session_id": "s2", "pnl_liquido_final": -30.0,
         "motivo_entrada": "rompimento", "modo_fonte": "historico_b3"},
    ]
    oportunidades = [
        {"status": "concluida", "pnl_liquido_final": -20.0},
        {"status": "concluida", "pnl_liquido_final": 10.0},
        {"status": "pendente", "pnl_liquido_final": None},
    ]
    m = calcular_medicao_criterio(registros, oportunidades)
    assert m["total_operacoes"] == 4
    assert m["expectativa_liquida"] == 25.0
    assert m["metodo"] == "bootstrap_por_sessao" and m["sessoes"] == 2
    assert m["ic95_inferior"] <= 25.0 <= m["ic95_superior"]
    assert m["taxa_acerto_pct"] == 50.0
    assert m["ic95_inferior_pct"] < 50.0 < m["ic95_superior_pct"]
    assert m["baselines"]["nao_operar"]["expectativa_liquida"] == 0.0
    contra = m["baselines"]["contrafactual_regra_fixa"]
    assert contra["total"] == 2 and contra["expectativa_liquida"] == -5.0
    tudo = m["baselines"]["operar_tudo_avaliado"]
    assert tudo["total"] == 6 and tudo["pnl_total"] == 90.0
    assert m["por_motivo"]["leitura_book"]["expectativa_liquida"] == 25.0
    assert m["por_modo"]["historico_b3"]["total"] == 2
    assert m["volume"]["marco"] == "descritivo"
    assert "nenhuma vantagem afirmada" in m["afirmacao"]


def test_medicao_criterio_sem_operacoes_declara_vazio():
    m = calcular_medicao_criterio([], [])
    assert m["total_operacoes"] == 0
    assert m["expectativa_liquida"] is None
    assert m["ic95_inferior"] is None and m["taxa_acerto_pct"] is None
    assert m["baselines"]["contrafactual_regra_fixa"]["total"] == 0
    assert "nenhum numero inventado" in m["afirmacao"]


def test_camada0_avaliado_recusa_sem_stop_e_aceita_dentro_do_risco():
    estado = novo_estado_inicial(100000.0, modo_risco="avaliado")
    candle = {"ts": 1, "label": "10:00", "open": 20.0, "high": 20.2, "low": 19.9,
              "close": 20.0, "volume": 1000}
    book = {"best_bid": 19.99, "best_ask": 20.00}
    try:
        TraderSimEngine.executar_ordem_mercado(estado, "BUY", 100, book, candle)
        assert False, "sem stop no avaliado deveria recusar"
    except RecusaRiscoCamada0 as exc:
        assert exc.decisao["regra_aplicada"] == "stop_obrigatorio"
        assert "sem stop" in str(exc)
    assert estado["posicao"]["quantidade"] == 0
    # Stop 19,00: distancia 1,00; risco maximo 1% de 100 mil = R$ 1.000 -> ate 1000.
    decisao = avaliar_camada0(estado, "BUY", 1000, 20.0, stop_loss=19.0)
    assert decisao["permitido"] is True
    assert decisao["quantidade_maxima_por_risco"] == 1000
    assert decisao["risco_planejado"] == 1000.0
    TraderSimEngine.executar_ordem_mercado(
        estado, "BUY", 100, book, candle, stop_loss=19.0, ticker="BBAS3"
    )
    assert estado["posicao"]["quantidade"] == 100
    assert estado["posicao"]["contexto_entrada"]["camada0"]["risco_planejado"] == 100.0


def test_camada0_tamanho_por_risco_e_stop_lado_errado():
    estado = novo_estado_inicial(
        10000.0, modo_risco="avaliado", risco_por_operacao_pct=1.0
    )
    # Risco maximo R$ 100; distancia 0,50 -> quantidade maxima 200.
    decisao = avaliar_camada0(estado, "BUY", 201, 20.0, stop_loss=19.5)
    assert decisao["permitido"] is False
    assert decisao["regra_aplicada"] == "risco_por_operacao"
    assert decisao["quantidade_maxima_por_risco"] == 200
    assert "Quantidade máxima" in decisao["mensagem"]
    assert avaliar_camada0(estado, "BUY", 200, 20.0, stop_loss=19.5)["permitido"]
    errado = avaliar_camada0(estado, "BUY", 100, 20.0, stop_loss=20.5)
    assert errado["regra_aplicada"] == "stop_lado_errado"
    # Short: stop acima; distancia 1,00, risco R$ 100 -> maximo 100.
    assert avaliar_camada0(estado, "SELL", 100, 20.0, stop_loss=21.0)["permitido"]
    assert not avaliar_camada0(estado, "SELL", 101, 20.0, stop_loss=21.0)["permitido"]


def test_camada0_limite_perda_bloqueia_abertura_mas_fechar_sempre():
    estado = novo_estado_inicial(
        100000.0, modo_risco="avaliado", limite_perda_sessao_pct=3.0
    )
    candle = {"ts": 1, "label": "10:00", "open": 20.0, "high": 20.2, "low": 19.9,
              "close": 20.0, "volume": 1000}
    book = {"best_bid": 19.99, "best_ask": 20.00}
    TraderSimEngine.executar_ordem_mercado(
        estado, "BUY", 100, book, candle, stop_loss=19.0, ticker="BBAS3"
    )
    # Perda da sessao atinge o limite (3% de 100 mil = R$ 3.000).
    estado["saldo_atual"] = 97000.0
    decisao = avaliar_camada0(estado, "BUY", 100, 20.0, stop_loss=19.0)
    assert decisao["permitido"] is False
    assert decisao["regra_aplicada"] == "limite_perda_sessao"
    # Reversao tambem abre mao nova: bloqueada.
    assert not avaliar_camada0(estado, "SELL", 200, 20.0, stop_loss=21.0)["permitido"]
    # Fechar continua permitido mesmo sem stop na ordem de saida.
    fechamento = avaliar_camada0(estado, "SELL", 100, 20.0)
    assert fechamento["permitido"] is True
    assert fechamento["regra_aplicada"] == "fechamento_sempre_permitido"
    TraderSimEngine.executar_ordem_mercado(estado, "SELL", 100, book, candle, ticker="BBAS3")
    assert estado["posicao"]["quantidade"] == 0


def test_camada0_modo_livre_declarado_e_pendente_cancelada_no_limite():
    livre = novo_estado_inicial(100000.0, modo_risco="livre")
    decisao = avaliar_camada0(livre, "BUY", 100, 20.0)
    assert decisao["permitido"] is True
    assert decisao["regra_aplicada"] == "modo_livre_declarado"

    estado = novo_estado_inicial(100000.0, modo_risco="avaliado")
    TraderSimEngine.registrar_ordem_pendente(
        estado, "BUY", "LIMIT", 100, preco_gatilho=19.0, stop_loss=18.5,
        criado_em="10:00",
    )
    estado["saldo_atual"] = 96000.0  # perda acima do limite de 3%
    candle = {"ts": 2, "label": "10:05", "open": 19.2, "high": 19.4, "low": 18.9,
              "close": 19.1, "volume": 1000}
    TraderSimEngine.processar_candle(estado, candle, ticker="BBAS3")
    assert estado["posicao"]["quantidade"] == 0
    assert estado["ordens_pendentes"] == []
    assert estado["recusas_risco"][0]["regra_aplicada"] == "limite_perda_sessao"
    assert "Camada 0" in estado["ultimo_alerta"]


def test_camada0_service_registra_recusa_e_isola_usuario(tmp_path):
    canonical_db = str(tmp_path / "barsi_memory.db")
    sqlite3.connect(canonical_db).close()
    svc = TraderSimService(canonical_db)
    s = svc.criar_sessao(user_id=1, ticker="BBAS3", timeframe="M5", seed=7)
    assert s["camada0"]["modo_risco"] == "avaliado"
    sid = s["session_id"]
    try:
        svc.enviar_ordem(sid, user_id=1, lado="BUY", tipo="MARKET", quantidade=100)
        assert False, "sem stop deveria recusar"
    except RecusaRiscoCamada0:
        pass
    recusas = svc.repo.list_recusas_risco(user_id=1)
    assert len(recusas) == 1
    assert recusas[0]["regra_aplicada"] == "stop_obrigatorio"
    assert svc.repo.list_recusas_risco(user_id=2) == []
    painel = svc.obter_estado(sid, user_id=1)["painel_registro"]
    assert painel["recusas_risco"]["total"] == 1
    assert painel["recusas_risco"]["por_regra"] == {"stop_obrigatorio": 1}
    # Modo livre declarado aceita sem stop e declara na tela/payload.
    s2 = svc.criar_sessao(user_id=1, ticker="BBAS3", seed=7, modo_risco="livre")
    assert s2["camada0"]["modo_risco"] == "livre"
    assert "livre declarado" in s2["camada0"]["regra"]
    s2 = svc.enviar_ordem(
        s2["session_id"], user_id=1, lado="BUY", tipo="MARKET", quantidade=100
    )
    assert s2["posicao"]["quantidade"] == 100
