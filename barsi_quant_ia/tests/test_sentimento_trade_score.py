"""Roadmap 3.4: sentimento real no Trade Score, sem neutro disfarcado."""
import sqlite3
from datetime import datetime, timedelta, timezone

from barsi.domain.trade_score import trade_score
from barsi.services.sentimento_noticias import (
    avaliar_manchetes, coletar_carteira, obter_sentimento)

AGORA = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
PRECOS = [100.0 * (1.002 ** i) for i in range(60)]


def _itens(titulos, dias=1):
    return [{"titulo": t,
             "publicado_em": AGORA - timedelta(days=dias, hours=i)}
            for i, t in enumerate(titulos)]


def test_manchetes_recentes_pontuam_com_fonte_e_idade():
    r = avaliar_manchetes("PETR4", _itens([
        "Petrobras (PETR4) aprova dividendo e recompra",
        "PETR4 tem lucro recorde no trimestre",
        "PETR4 anuncia expansao e crescimento",
    ]), agora=AGORA)
    assert r["incluido"] is True
    assert r["componente"] > 50
    assert r["peso_pct"] == 5.0
    assert "Google News RSS" in r["fonte"]
    assert r["manchetes"] == 3 and r["termos"] >= 3
    assert r["idade_noticia_dias"] == 1.0


def test_poucas_manchetes_exclui_sem_neutro():
    r = avaliar_manchetes("PETR4", _itens([
        "PETR4 aprova dividendo"]), agora=AGORA)
    assert r["incluido"] is False
    assert r["componente"] is None
    assert "minimo" in r["motivo_exclusao"]


def test_manchete_velha_ou_sem_ticker_nao_conta():
    itens = _itens([
        "PETR4 aprova dividendo", "PETR4 lucro recorde",
        "PETR4 recompra aprovada"], dias=30)
    itens += _itens(["Vale aprova dividendo", "Itau lucro recorde",
                     "Banco anuncia recompra"])
    r = avaliar_manchetes("PETR4", itens, agora=AGORA)
    assert r["incluido"] is False
    assert r["manchetes"] == 0


def test_sem_termo_do_lexico_exclui():
    r = avaliar_manchetes("PETR4", _itens([
        "PETR4 divulga agenda da semana",
        "PETR4 participa de evento do setor",
        "PETR4 publica comunicado ao mercado",
    ]), agora=AGORA)
    assert r["incluido"] is False
    assert "lexico" in r["motivo_exclusao"]


def test_trade_score_sem_sentimento_reescala_e_declara():
    sem = trade_score(PRECOS, dy=0.09, margem=10.0)
    assert sem["componentes"]["sentimento"] is None
    assert sem["pesos_pct"]["sentimento"] == 0.0
    assert abs(sum(sem["pesos_pct"].values()) - 100.0) < 0.01
    assert "fora da conta" in sem["sentimento_info"]["motivo_exclusao"]


def test_trade_score_sentimento_peso_pequeno():
    sem = trade_score(PRECOS, dy=0.09, margem=10.0)
    com = trade_score(PRECOS, dy=0.09, margem=10.0, sentimento=100.0)
    assert com["pesos_pct"]["sentimento"] == 5.0
    # Componente maximo move o score no maximo 5 pontos.
    assert 0 <= com["score"] - sem["score"] <= 5.0


def _buscar_ok(ticker):
    return _itens([
        f"{ticker} aprova dividendo e recompra",
        f"{ticker} tem lucro recorde",
        f"{ticker} anuncia crescimento",
    ])


def test_coleta_registra_historico_e_cache_fresco(tmp_path):
    db = str(tmp_path / "teste.db")
    r1 = obter_sentimento(db, "PETR4", agora=AGORA, buscar=_buscar_ok)
    assert r1["incluido"] is True

    def _explode(ticker):
        raise AssertionError("cache fresco nao deve buscar de novo")

    r2 = obter_sentimento(db, "PETR4", agora=AGORA + timedelta(hours=2),
                          buscar=_explode)
    assert r2["incluido"] is True
    assert r2["idade_coleta_horas"] == 2.0
    with sqlite3.connect(db) as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM sentimento_trade").fetchone()[0]
    assert total == 1


def test_cache_velho_com_fonte_fora_exclui(tmp_path):
    db = str(tmp_path / "teste.db")
    obter_sentimento(db, "PETR4", agora=AGORA, buscar=_buscar_ok)

    def _fora(ticker):
        raise RuntimeError("rede fora")

    r = obter_sentimento(db, "PETR4", agora=AGORA + timedelta(days=2),
                         buscar=_fora)
    assert r["incluido"] is False
    assert r["componente"] is None
    assert "indisponivel" in r["motivo_exclusao"]


def test_coletar_carteira_isola_falha(tmp_path, monkeypatch):
    import barsi.services.sentimento_noticias as svc

    def _buscar(ticker):
        if ticker == "RUIM3":
            raise RuntimeError("fora")
        return _buscar_ok(ticker)

    monkeypatch.setattr(svc, "_buscar_rss", _buscar)
    r = coletar_carteira(str(tmp_path / "teste.db"),
                         ["PETR4", "RUIM3"], agora=AGORA, pausa_seg=0)
    assert r == {"coletados": 1, "excluidos": 1}
