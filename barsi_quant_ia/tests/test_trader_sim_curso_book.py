"""Curso no simulador e book simulado com estudo ML (treino rotulado)."""

from __future__ import annotations

import os

from barsi.domain.book_simulado import ROTULO_SIMULACAO, estudar_ml_book, gerar_passos_book
from barsi.domain.curso_trader import Licoes, conferir_resposta, licoes_publicas
from barsi.domain.trader_sim import gerar_candles_sinteticos
from barsi.services.trader_sim_service import TraderSimService


def _candles():
    return gerar_candles_sinteticos("BBAS3", "D1", qtd=200, seed=7)


def test_book_simulado_tem_cancelamento_e_rotulo():
    passos = gerar_passos_book(_candles(), seed=7, passos_por_candle=5)
    assert len(passos) == 1000
    assert all(p["rotulo"] == ROTULO_SIMULACAO for p in passos)
    assert all(p["cancelamentos"] >= 0 and p["entradas"] > 0 for p in passos)
    assert any(p["taxa_cancelamento"] > 0.3 for p in passos)


def test_book_simulado_noticia_alarga_spread_e_cancela():
    passos = gerar_passos_book(_candles(), seed=11, passos_por_candle=10, prob_noticia=0.2)
    noticias = [p for p in passos if p["noticia"]]
    normais = [p for p in passos if not p["noticia"]]
    assert noticias
    assert (sum(p["spread_ticks"] for p in noticias) / len(noticias)
            > sum(p["spread_ticks"] for p in normais) / len(normais))
    assert (sum(p["taxa_cancelamento"] for p in noticias) / len(noticias)
            > sum(p["taxa_cancelamento"] for p in normais) / len(normais))


def test_estudo_ml_fora_da_amostra_contra_baseline():
    resultado = estudar_ml_book(_candles(), seed=7)
    assert resultado["rotulo"] == ROTULO_SIMULACAO
    assert resultado["treino"] + resultado["teste"] == resultado["amostras"]
    assert "baseline" in resultado["criterio_declarado"]
    assert resultado["promissora"] == (resultado["retorno_medio_liquido_pct"] > 0)


def test_curso_licoes_sem_resposta_na_tela():
    publicas = licoes_publicas()
    assert len(publicas) == 8
    assert all("resposta" not in licao for licao in publicas)
    assert conferir_resposta(Licoes[0]["id"], Licoes[0]["resposta"]) is True
    assert conferir_resposta(Licoes[0]["id"], (Licoes[0]["resposta"] + 1) % 3) is False


def test_progresso_curso_salvo_por_usuario(tmp_path):
    canonico = str(tmp_path / "canon.db")
    svc = TraderSimService(canonico)
    assert os.path.exists(str(tmp_path / "trader_sim.db"))
    estado = svc.curso_estado(user_id=1)
    assert estado["concluidas"] == 0 and estado["total"] == 8
    errada = svc.concluir_licao(1, Licoes[0]["id"], (Licoes[0]["resposta"] + 1) % 3)
    assert errada["correta"] is False and errada["concluidas"] == 0
    certa = svc.concluir_licao(1, Licoes[0]["id"], Licoes[0]["resposta"])
    assert certa["correta"] is True and certa["concluidas"] == 1
    # Idempotente e isolado por usuario.
    assert svc.concluir_licao(1, Licoes[0]["id"], Licoes[0]["resposta"])["concluidas"] == 1
    assert svc.curso_estado(user_id=2)["concluidas"] == 0


def test_payload_traz_book_simulado_rotulado(tmp_path):
    svc = TraderSimService(str(tmp_path / "canon.db"))
    payload = svc.criar_sessao(user_id=1, ticker="BBAS3", modo_fonte="sintetico", seed=3)
    book = payload["book_simulado"]
    assert book["rotulo"] == ROTULO_SIMULACAO
    assert book["entradas"] > 0 and "cancelamentos" in book
