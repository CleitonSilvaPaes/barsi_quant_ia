"""ETL do COTAHIST (serie historica oficial da B3), cache-first.

O COTAHIST e o arquivo oficial de cotacoes historicas da B3: linhas de
largura fixa (245 posicoes), um ZIP por ano, precos BRUTOS do pregao
(nao ajustados por proventos/desdobramentos). Preco bruto nao se mistura
com o price_history ajustado existente: ele mora em tabela propria
(precos_brutos_b3) e serve de base oficial auditavel para treino e
conferencia. Quem for usar em ML precisa tratar eventos corporativos
antes; retorno bruto entre datas com desdobramento nao e retorno real.

Cache-first, como o investidor desenhou: a consulta le do SQLite; ano
que falta dispara o download uma unica vez, filtra so os tickers da
carteira e do universo de treino do DSS em fluxo (o ZIP anual passa de
90 MB nos anos recentes e o TXT descompactado e muito maior, entao nada
de carregar o arquivo inteiro na memoria nem guardar o fonte), grava
idempotente por ticker/data e apaga o ZIP temporario ao final.

Uso: python -m barsi.services.cotahist --anos 2011-2026 [--db caminho]
"""
import argparse
import json
import os
import sqlite3
import tempfile
import urllib.request
import zipfile
from datetime import date
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

URL_COTAHIST = ("https://bvmf.bmfbovespa.com.br/InstDados/SerHist/"
                "COTAHIST_A{ano}.ZIP")
FONTE = "cotahist_b3"
# Mercado a vista (acoes e cotas de FII). Fracionario (020) e opcoes
# ficam fora: o ticker fracionario repetiria o preco do lote padrao.
TPMERC_VISTA = "010"

DDL = """
CREATE TABLE IF NOT EXISTS precos_brutos_b3 (
    ticker          TEXT NOT NULL,
    data_pregao     TEXT NOT NULL, -- 'YYYY-MM-DD'
    abertura        REAL,
    maxima          REAL,
    minima          REAL,
    fechamento      REAL NOT NULL,
    negocios        INTEGER,
    quantidade      INTEGER,
    volume          REAL,
    fator_cotacao   INTEGER NOT NULL DEFAULT 1,
    fonte           TEXT NOT NULL DEFAULT 'cotahist_b3',
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (ticker, data_pregao)
);
CREATE INDEX IF NOT EXISTS idx_precos_brutos_lookup
    ON precos_brutos_b3(ticker, data_pregao);
CREATE TABLE IF NOT EXISTS cotahist_importacoes (
    ano             INTEGER PRIMARY KEY,
    linhas_lidas    INTEGER NOT NULL,
    linhas_gravadas INTEGER NOT NULL,
    tickers_json    TEXT NOT NULL,
    data_min        TEXT,
    data_max        TEXT,
    bytes_zip       INTEGER,
    importado_em    TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def garantir_tabelas(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)


def tickers_universo(conn: Optional[sqlite3.Connection] = None) -> List[str]:
    """Carteira + universo BR de treino do DSS (americanos ficam fora)."""
    from barsi.training.treino_dss import SEM_SUFIXO_SA, UNIVERSO

    tickers = {t for t in UNIVERSO if t not in SEM_SUFIXO_SA}
    if conn is not None:
        try:
            tickers.update(
                str(linha[0]).strip().upper()
                for linha in conn.execute("SELECT ticker FROM positions")
                if linha[0])
        except sqlite3.Error:
            pass
    return sorted(tickers)


def _preco(campo: str) -> Optional[float]:
    campo = campo.strip()
    if not campo or not campo.isdigit():
        return None
    return int(campo) / 100.0


def _inteiro(campo: str) -> Optional[int]:
    campo = campo.strip()
    return int(campo) if campo.isdigit() else None


def parse_linha(linha: str) -> Optional[Dict[str, Any]]:
    """Uma linha do COTAHIST -> registro, ou None se nao for pregao a vista.

    Layout oficial (posicoes 1-based): TIPREG 1-2, DATA 3-10, CODBDI
    11-12, CODNEG 13-24, TPMERC 25-27, PREABE 57-69, PREMAX 70-82,
    PREMIN 83-95, PREULT 109-121, TOTNEG 148-152, QUATOT 153-170,
    VOLTOT 171-188, FATCOT 211-217. Precos com 2 casas implicitas.
    """
    if len(linha) < 245 or linha[0:2] != "01":
        return None
    if linha[24:27] != TPMERC_VISTA:
        return None
    ticker = linha[12:24].strip().upper()
    data_bruta = linha[2:10]
    fechamento = _preco(linha[108:121])
    if not ticker or fechamento is None or fechamento <= 0:
        return None
    try:
        data = date(int(data_bruta[0:4]), int(data_bruta[4:6]),
                    int(data_bruta[6:8])).isoformat()
    except ValueError:
        return None
    volume = _preco(linha[170:188])
    return {
        "ticker": ticker,
        "data_pregao": data,
        "abertura": _preco(linha[56:69]),
        "maxima": _preco(linha[69:82]),
        "minima": _preco(linha[82:95]),
        "fechamento": fechamento,
        "negocios": _inteiro(linha[147:152]),
        "quantidade": _inteiro(linha[152:170]),
        "volume": volume,
        "fator_cotacao": _inteiro(linha[210:217]) or 1,
    }


def _baixar_zip(ano: int, destino: str, tentativas: int = 3) -> int:
    """Download em fluxo do ZIP anual oficial; retorna bytes gravados.

    A B3 as vezes responde pagina de erro no lugar do ZIP (medido na
    importacao real de 2023): valida a assinatura PK e tenta de novo
    em vez de gravar lixo ou quebrar a importacao inteira.
    """
    import time

    url = URL_COTAHIST.format(ano=ano)
    ultimo_erro: Optional[Exception] = None
    for tentativa in range(tentativas):
        if tentativa:
            time.sleep(5 * tentativa)
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0"})
        total = 0
        try:
            with urllib.request.urlopen(req, timeout=300) as resp, \
                    open(destino, "wb") as arquivo:
                while True:
                    bloco = resp.read(1024 * 256)
                    if not bloco:
                        break
                    arquivo.write(bloco)
                    total += len(bloco)
            with open(destino, "rb") as arquivo:
                assinatura = arquivo.read(2)
            if assinatura != b"PK":
                raise ValueError(
                    f"COTAHIST {ano}: resposta nao e ZIP "
                    f"({total} bytes)")
            return total
        except Exception as erro:  # rede ou pagina de erro: tenta de novo
            ultimo_erro = erro
    raise RuntimeError(
        f"COTAHIST {ano}: download falhou apos {tentativas} tentativas"
    ) from ultimo_erro


def _gravar_lote(conn: sqlite3.Connection,
                 lote: List[Dict[str, Any]]) -> None:
    conn.executemany(
        "INSERT INTO precos_brutos_b3 (ticker, data_pregao, abertura,"
        " maxima, minima, fechamento, negocios, quantidade, volume,"
        " fator_cotacao, fonte) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(ticker, data_pregao) DO UPDATE SET"
        " abertura=excluded.abertura, maxima=excluded.maxima,"
        " minima=excluded.minima, fechamento=excluded.fechamento,"
        " negocios=excluded.negocios, quantidade=excluded.quantidade,"
        " volume=excluded.volume, fator_cotacao=excluded.fator_cotacao",
        [(r["ticker"], r["data_pregao"], r["abertura"], r["maxima"],
          r["minima"], r["fechamento"], r["negocios"], r["quantidade"],
          r["volume"], r["fator_cotacao"], FONTE) for r in lote])


def importar_ano(
        db_path: str, ano: int,
        tickers: Optional[Sequence[str]] = None,
        baixar: Optional[Callable[[int, str], int]] = None,
        diretorio_tmp: Optional[str] = None) -> Dict[str, Any]:
    """Importa um ano do COTAHIST filtrado; cache-first por ano/tickers.

    Se o ano ja foi importado cobrindo todos os tickers pedidos, nao
    baixa nada de novo. O ZIP temporario e apagado sempre, sucesso ou
    falha: o fonte nao fica guardado, so o filtrado no banco.
    """
    conn = sqlite3.connect(db_path)
    try:
        garantir_tabelas(conn)
        pedidos = sorted({t.strip().upper() for t in tickers}
                         ) if tickers else tickers_universo(conn)
        linha = conn.execute(
            "SELECT linhas_lidas, linhas_gravadas, tickers_json,"
            " data_min, data_max, bytes_zip FROM cotahist_importacoes"
            " WHERE ano = ?", (ano,)).fetchone()
        if linha is not None:
            cobertos = set(json.loads(linha[2] or "[]"))
            if set(pedidos) <= cobertos:
                return {"ano": ano, "fonte": "cache",
                        "linhas_lidas": linha[0],
                        "linhas_gravadas": linha[1],
                        "tickers": sorted(cobertos),
                        "data_min": linha[3], "data_max": linha[4],
                        "bytes_zip": linha[5]}
            pedidos = sorted(set(pedidos) | cobertos)
        desejados = set(pedidos)
        baixar = baixar or _baixar_zip
        fd, caminho_zip = tempfile.mkstemp(
            prefix=f"COTAHIST_A{ano}_", suffix=".ZIP", dir=diretorio_tmp)
        os.close(fd)
        try:
            bytes_zip = baixar(ano, caminho_zip)
            lidas = gravadas = 0
            data_min = data_max = None
            lote: List[Dict[str, Any]] = []
            with zipfile.ZipFile(caminho_zip) as zf:
                membros = [n for n in zf.namelist()
                           if n.upper().endswith(".TXT")]
                if not membros:
                    raise ValueError(
                        f"COTAHIST {ano}: nenhum TXT dentro do ZIP")
                for membro in membros:
                    with zf.open(membro) as fluxo:
                        for bruta in fluxo:
                            lidas += 1
                            registro = parse_linha(
                                bruta.decode("latin-1").rstrip("\r\n"))
                            if registro is None or \
                                    registro["ticker"] not in desejados:
                                continue
                            lote.append(registro)
                            gravadas += 1
                            d = registro["data_pregao"]
                            data_min = d if data_min is None \
                                else min(data_min, d)
                            data_max = d if data_max is None \
                                else max(data_max, d)
                            if len(lote) >= 5000:
                                _gravar_lote(conn, lote)
                                lote = []
            if lote:
                _gravar_lote(conn, lote)
            conn.execute(
                "INSERT INTO cotahist_importacoes (ano, linhas_lidas,"
                " linhas_gravadas, tickers_json, data_min, data_max,"
                " bytes_zip, importado_em) VALUES (?,?,?,?,?,?,?,"
                " datetime('now')) ON CONFLICT(ano) DO UPDATE SET"
                " linhas_lidas=excluded.linhas_lidas,"
                " linhas_gravadas=excluded.linhas_gravadas,"
                " tickers_json=excluded.tickers_json,"
                " data_min=excluded.data_min, data_max=excluded.data_max,"
                " bytes_zip=excluded.bytes_zip,"
                " importado_em=excluded.importado_em",
                (ano, lidas, gravadas, json.dumps(pedidos),
                 data_min, data_max, bytes_zip))
            conn.commit()
            return {"ano": ano, "fonte": "download",
                    "linhas_lidas": lidas, "linhas_gravadas": gravadas,
                    "tickers": pedidos, "data_min": data_min,
                    "data_max": data_max, "bytes_zip": bytes_zip}
        finally:
            if os.path.exists(caminho_zip):
                os.remove(caminho_zip)
    finally:
        conn.close()


def historico_bruto(
        db_path: str, ticker: str, inicio: str, fim: str,
        garantir: bool = True,
        baixar: Optional[Callable[[int, str], int]] = None
        ) -> Dict[str, Any]:
    """Serie bruta oficial do ticker no periodo, cache-first.

    Le do banco; com garantir=True, ano faltante no periodo e importado
    uma vez (filtrado pelo universo) e a leitura seguinte vem do cache.
    """
    ticker = ticker.strip().upper()
    ano_ini, ano_fim = int(inicio[:4]), int(fim[:4])
    importados: List[Dict[str, Any]] = []
    if garantir:
        for ano in range(ano_ini, ano_fim + 1):
            importados.append(importar_ano(db_path, ano, baixar=baixar))
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        garantir_tabelas(conn)
        linhas = [dict(r) for r in conn.execute(
            "SELECT ticker, data_pregao, abertura, maxima, minima,"
            " fechamento, negocios, quantidade, volume, fator_cotacao,"
            " fonte FROM precos_brutos_b3 WHERE ticker = ?"
            " AND data_pregao BETWEEN ? AND ? ORDER BY data_pregao",
            (ticker, inicio, fim))]
        anos_presentes = {int(r["data_pregao"][:4]) for r in linhas}
    finally:
        conn.close()
    return {
        "ticker": ticker, "inicio": inicio, "fim": fim,
        "preco": "bruto oficial B3 (nao ajustado)",
        "total": len(linhas), "linhas": linhas,
        "anos_sem_dado": [a for a in range(ano_ini, ano_fim + 1)
                          if a not in anos_presentes],
        "importacoes": importados,
    }


_resumo_cache: Dict[str, Any] = {}


def resumo(db_path: str) -> Dict[str, Any]:
    """O que ja foi importado: anos, tickers, linhas e periodo.

    Uma varredura so (totais derivados do por_ticker) e cache
    invalidado por (inode, mtime, tamanho) do banco: a varredura
    das 192 mil linhas custava ~680 ms na TV Box e o dado so muda
    em importacao, que muda o stat.
    """
    caminho = os.path.abspath(db_path)
    def _stat():
        try:
            st = os.stat(caminho)
            base = (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            base = (0, 0, 0)
        try:
            wal = os.stat(caminho + "-wal")
            return base + (wal.st_mtime_ns, wal.st_size)
        except OSError:
            return base + (0, 0)

    stat = _stat()
    guardado = _resumo_cache.get(caminho)
    if guardado and guardado[0] == stat:
        return guardado[1]
    from barsi.adapters.history.conexao import conexao
    with conexao(caminho) as conn:
        garantir_tabelas(conn)
        anos = [dict(r) for r in conn.execute(
            "SELECT ano, linhas_lidas, linhas_gravadas, data_min,"
            " data_max, bytes_zip, importado_em"
            " FROM cotahist_importacoes ORDER BY ano")]
        por_ticker = [dict(r) for r in conn.execute(
            "SELECT ticker, COUNT(*) AS pregoes, MIN(data_pregao) AS de,"
            " MAX(data_pregao) AS ate FROM precos_brutos_b3"
            " GROUP BY ticker ORDER BY ticker")]
    resultado = {
        "fonte": "COTAHIST B3 (precos brutos oficiais, nao ajustados)",
        "linhas": sum(t["pregoes"] for t in por_ticker),
        "tickers": len(por_ticker),
        "data_min": min((t["de"] for t in por_ticker), default=None),
        "data_max": max((t["ate"] for t in por_ticker), default=None),
        "anos": anos, "por_ticker": por_ticker,
    }
    _resumo_cache[caminho] = (_stat(), resultado)
    return resultado


def _anos_do_texto(texto: str) -> List[int]:
    anos: List[int] = []
    for parte in texto.split(","):
        parte = parte.strip()
        if "-" in parte:
            ini, fim = parte.split("-", 1)
            anos.extend(range(int(ini), int(fim) + 1))
        elif parte:
            anos.append(int(parte))
    return anos


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Importa COTAHIST filtrado (cache-first)")
    parser.add_argument("--anos", default=str(date.today().year),
                        help="ex.: 2011-2026 ou 2024,2025")
    parser.add_argument("--db", default=None,
                        help="SQLite canonico (padrao: settings)")
    parser.add_argument("--tickers", default=None,
                        help="lista separada por virgula (padrao: universo)")
    args = parser.parse_args(list(argv) if argv is not None else None)
    db_path = args.db
    if not db_path:
        from barsi.config import settings
        db_path = settings.sqlite_db_path
    tickers = args.tickers.split(",") if args.tickers else None
    for ano in _anos_do_texto(args.anos):
        resultado = importar_ano(db_path, ano, tickers=tickers)
        print(f"{ano}: fonte={resultado['fonte']} "
              f"lidas={resultado['linhas_lidas']} "
              f"gravadas={resultado['linhas_gravadas']} "
              f"periodo={resultado['data_min']}..{resultado['data_max']} "
              f"zip={resultado['bytes_zip']} bytes")
    total = resumo(db_path)
    print(f"total: {total['linhas']} linhas, {total['tickers']} tickers, "
          f"{total['data_min']}..{total['data_max']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
