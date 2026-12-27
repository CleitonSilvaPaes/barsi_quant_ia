"""COTAHIST ETL: parse de largura fixa, filtro, cache-first, idempotencia.

Arquivo de exemplo anonimizado (tickers ficticios) montado no layout
oficial de 245 posicoes; nenhum download real nos testes.
"""
import os
import sqlite3
import zipfile

from starlette.testclient import TestClient

from barsi.api.http import app
from barsi.config import settings
from barsi.infra.security import create_session_token
from barsi.services.cotahist import (
    historico_bruto, importar_ano, parse_linha, resumo)


def _linha(data="20250102", ticker="EXEM3", tpmerc="010",
           abertura=1000, maxima=1100, minima=900, fechamento=1050,
           negocios=123, quantidade=45600, volume=4788000, fator=1):
    """Monta uma linha COTAHIST de 245 posicoes (precos x100)."""
    campos = [" "] * 245

    def por(inicio, texto):
        for i, ch in enumerate(str(texto)):
            campos[inicio + i] = ch

    por(0, "01")
    por(2, data)
    por(10, "02")
    por(12, ticker.ljust(12))
    por(24, tpmerc)
    por(56, f"{abertura:013d}")
    por(69, f"{maxima:013d}")
    por(82, f"{minima:013d}")
    por(108, f"{fechamento:013d}")
    por(147, f"{negocios:05d}")
    por(152, f"{quantidade:018d}")
    por(170, f"{volume:018d}")
    por(210, f"{fator:07d}")
    return "".join(campos)


def _zip_exemplo(caminho):
    linhas = [
        "00COTAHIST.2025" + " " * 230,
        _linha(),
        _linha(data="20250103", fechamento=1075),
        _linha(ticker="EXEM11", fechamento=10000),
        _linha(ticker="FORA3", fechamento=500),          # fora do filtro
        _linha(ticker="EXEM3F", tpmerc="020"),           # fracionario
        "99COTAHIST.2025" + " " * 230,
    ]
    with zipfile.ZipFile(caminho, "w") as zf:
        zf.writestr("COTAHIST_A2025.TXT", "\r\n".join(linhas) + "\r\n")
    return os.path.getsize(caminho)


def test_parse_linha_layout_oficial():
    registro = parse_linha(_linha(fator=1000))
    assert registro["ticker"] == "EXEM3"
    assert registro["data_pregao"] == "2025-01-02"
    assert registro["abertura"] == 10.00
    assert registro["fechamento"] == 10.50
    assert registro["negocios"] == 123
    assert registro["quantidade"] == 45600
    assert registro["volume"] == 47880.00
    assert registro["fator_cotacao"] == 1000
    assert parse_linha(_linha(tpmerc="020")) is None
    assert parse_linha("00cabecalho") is None
    assert parse_linha(_linha(fechamento=0)) is None


def test_importar_filtra_apaga_fonte_e_cache_first(tmp_path):
    db = str(tmp_path / "teste.db")
    chamadas = []

    def baixar_falso(ano, destino):
        chamadas.append((ano, destino))
        return _zip_exemplo(destino)

    resultado = importar_ano(db, 2025, tickers=["EXEM3", "EXEM11"],
                              baixar=baixar_falso,
                              diretorio_tmp=str(tmp_path))
    assert resultado["fonte"] == "download"
    assert resultado["linhas_gravadas"] == 3
    assert resultado["data_min"] == "2025-01-02"
    assert resultado["data_max"] == "2025-01-03"
    # O ZIP fonte foi apagado: so o filtrado fica no banco.
    assert not os.path.exists(chamadas[0][1])
    assert list(tmp_path.glob("*.ZIP")) == []

    conn = sqlite3.connect(db)
    linhas = conn.execute(
        "SELECT ticker, data_pregao, fechamento FROM precos_brutos_b3"
        " ORDER BY ticker, data_pregao").fetchall()
    conn.close()
    assert linhas == [("EXEM11", "2025-01-02", 100.0),
                      ("EXEM3", "2025-01-02", 10.5),
                      ("EXEM3", "2025-01-03", 10.75)]

    # Cache-first: segunda importacao do mesmo ano nao baixa de novo.
    de_novo = importar_ano(db, 2025, tickers=["EXEM3"],
                           baixar=baixar_falso,
                           diretorio_tmp=str(tmp_path))
    assert de_novo["fonte"] == "cache"
    assert len(chamadas) == 1

    dados = resumo(db)
    assert dados["linhas"] == 3
    assert dados["tickers"] == 2
    assert [a["ano"] for a in dados["anos"]] == [2025]


def test_historico_bruto_le_do_banco_e_declara_falta(tmp_path):
    db = str(tmp_path / "teste.db")
    importar_ano(db, 2025, tickers=["EXEM3"],
                 baixar=lambda ano, destino: _zip_exemplo(destino),
                 diretorio_tmp=str(tmp_path))
    serie = historico_bruto(db, "EXEM3", "2024-01-01", "2025-12-31",
                            garantir=False)
    assert serie["total"] == 2
    assert serie["anos_sem_dado"] == [2024]
    assert "bruto" in serie["preco"]


def test_endpoints_cotahist_autenticados():
    client = TestClient(app)
    assert client.get("/api/cotahist/resumo").status_code == 401
    assert client.get("/api/cotahist/EXEM3").status_code == 401
    token = create_session_token(
        user_id=1, username="cotahist1", role="investidor",
        secret_key=settings.secret_key)
    client.cookies.set("barsi_session", token)
    resp = client.get("/api/cotahist/resumo")
    assert resp.status_code == 200
    assert resp.json()["linhas"] == 0
    resp = client.get("/api/cotahist/EXEM3?inicio=2025-01-01&fim=2025-12-31")
    assert resp.status_code == 200
    assert resp.json()["total"] == 0
    assert resp.json()["anos_sem_dado"] == [2025]
