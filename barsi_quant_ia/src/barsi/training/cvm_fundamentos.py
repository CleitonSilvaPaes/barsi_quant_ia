"""Fundamentos point-in-time da CVM (dados abertos, DFP anual).

Fonte oficial e gratuita: dados.cvm.gov.br. A data de cada registro e
DT_RECEB (quando o documento chegou a CVM), nao o fim do exercicio --
e isso que torna a feature point-in-time de verdade: o modelo so usa
o fundamento depois que ele era publico.

Extrai por companhia/ano: lucro liquido consolidado (DRE 3.11),
patrimonio liquido (BPP, conta "Patrimonio Liquido Consolidado") e
acoes totais (composicao de capital) -> ROE e lucro por acao.
"""
import csv
import io
import sqlite3
import urllib.request
import zipfile
from typing import Any, Dict, List

# DENOM_CIA na CVM -> ticker (universo de acoes; FIIs nao tem DFP aqui).
DENOM_PARA_TICKER = {
    "BCO BRASIL S.A.": "BBAS3",
    "ITAU UNIBANCO HOLDING S.A.": "ITUB4",
    "BCO BRADESCO S.A.": "BBDC4",
    "BCO SANTANDER (BRASIL) S.A.": "SANB11",
    "BB SEGURIDADE PARTICIPAÇÕES S.A.": "BBSE3",
    "PORTO SEGURO S.A.": "PSSA3",
    "CIA ENERGETICA DE MINAS GERAIS - CEMIG": "CMIG4",
    "CIA PARANAENSE DE ENERGIA - COPEL": "CPLE6",
    "ENGIE BRASIL ENERGIA S.A.": "EGIE3",
    "CIA SANEAMENTO DO PARANA - SANEPAR": "SAPR4",
    "TIM S.A.": "TIMS3",
    "PETROLEO BRASILEIRO S.A. PETROBRAS": "PETR4",
    "VALE S.A.": "VALE3",
    "WEG S.A.": "WEGE3",
    "AMBEV S.A.": "ABEV3",
    "ITAUSA S.A.": "ITSA4",
    "ITAÚSA S.A.": "ITSA4",  # grafia real na CVM (com acento)
    "CAIXA SEGURIDADE PARTICIPAÇÕES S.A.": "CXSE3",
    "CENTRAIS ELETRICAS BRASILEIRAS S.A. - ELETROBRAS": "ELET3",
    "AXIA ENERGIA S.A.": "ELET3",  # ex-Eletrobras; ticker do universo segue ELET3
    "TRANSMISSORA ALIANCA DE ENERGIA ELETRICA S.A.": "TAEE11",
    "TRANSMISSORA ALIANÇA DE ENERGIA ELÉTRICA S.A.": "TAEE11",
    "ISA ENERGIA BRASIL S.A.": "TRPL4",
    "ISA ENERGIA BRASIL": "TRPL4",  # sem "S.A." na CVM
    "CPFL ENERGIA S.A.": "CPFE3",
    "NEOENERGIA S.A.": "NEOE3",
    "CIA SANEAMENTO DE MINAS GERAIS-COPASA MG": "CSMG3",
    "CIA SANEAMENTO BASICO EST SAO PAULO": "SBSP3",
    "TELEFONICA BRASIL S.A.": "VIVT3",
    "TELEFÔNICA BRASIL S.A": "VIVT3",  # grafia real na CVM
    "KLABIN S.A.": "KLBN11",
    "SUZANO S.A.": "SUZB3",
    "GERDAU S.A.": "GGBR4",
    "CIA SIDERURGICA NACIONAL": "CSNA3",
    "USINAS SID DE MINAS GERAIS S.A.-USIMINAS": "USIM5",
    "JBS S.A.": "JBSS3",
    "BRF S.A.": "BRFS3",
    "MARFRIG GLOBAL FOODS S.A.": "MRFG3",
    "RAIA DROGASIL S.A.": "RADL3",
    "HYPERA S.A.": "HYPE3",
    "FLEURY S.A.": "FLRY3",
    "ODONTOPREV S.A.": "ODPV3",
    "LOCALIZA RENT A CAR S.A.": "RENT3",
    "LOJAS RENNER S.A.": "LREN3",
    "MAGAZINE LUIZA S.A.": "MGLU3",
}

URL_DFP = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/DFP/DADOS/dfp_cia_aberta_{ano}.zip"
URL_ITR = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/ITR/DADOS/itr_cia_aberta_{ano}.zip"


def _linhas(z: zipfile.ZipFile, nome: str) -> List[Dict[str, str]]:
    with z.open(nome) as f:
        return list(csv.DictReader(io.TextIOWrapper(f, encoding="latin-1"),
                                    delimiter=";"))


def _linhas_opcional(z: zipfile.ZipFile, nome: str) -> List[Dict[str, str]]:
    return _linhas(z, nome) if nome in z.namelist() else []


def _valor(r: Dict[str, str]) -> float:
    escala = 1000.0 if r["ESCALA_MOEDA"] == "MIL" else 1.0
    return float(r["VL_CONTA"]) * escala


def _conta_lucro(r: Dict[str, str]) -> bool:
    """Lucro liquido: 3.11 na maioria; 3.09 no Itau (sem linha 3.11).

    A descricao desambigua: no DRE individual do Itau, 3.11 e reversao
    de JCP, nao lucro -- por isso 3.11 so vale se a descricao (quando
    presente) falar de lucro, e 3.09 so vale idem (nas demais, 3.09 e
    lucro antes das participacoes e o 3.11 tem prioridade).
    """
    ds = r.get("DS_CONTA") or ""
    if r["CD_CONTA"] == "3.11":
        # BB Seguridade chama o lucro liquido de "Resultado Liquido...".
        return (not ds or ds.startswith("Lucro")
                or ds.startswith("Resultado Líquido"))
    return r["CD_CONTA"] == "3.09" and ds.startswith("Lucro")


def _resolver_lucro(candidatos: Dict[str, float]) -> Any:
    if "3.11" in candidatos:
        return candidatos["3.11"]
    return candidatos.get("3.09")


def fundamentos_ano(ano: int) -> List[Dict[str, Any]]:
    req = urllib.request.Request(URL_DFP.format(ano=ano),
                                 headers={"User-Agent": "barsi-quant-ia"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        dados = resp.read()
    z = zipfile.ZipFile(io.BytesIO(dados))

    receb: Dict[str, str] = {}
    for r in _linhas(z, f"dfp_cia_aberta_{ano}.csv"):
        if r["DENOM_CIA"] in DENOM_PARA_TICKER:
            receb[r["DENOM_CIA"]] = r["DT_RECEB"]

    # Consolidado primeiro; individual so para quem nao publica
    # consolidado (ex.: Sanepar so tem _ind na CVM).
    lucro_cand: Dict[str, Dict[str, float]] = {}
    lucro_operacional: Dict[str, float] = {}
    for escopo in ("con", "ind"):
        for r in _linhas_opcional(z, f"dfp_cia_aberta_DRE_{escopo}_{ano}.csv"):
            if r["DENOM_CIA"] not in DENOM_PARA_TICKER or r["ORDEM_EXERC"] != "ÚLTIMO":
                continue
            if _conta_lucro(r) and (escopo == "con" or _resolver_lucro(
                    lucro_cand.get(r["DENOM_CIA"], {})) is None):
                lucro_cand.setdefault(r["DENOM_CIA"], {})[r["CD_CONTA"]] = _valor(r)
            if r["CD_CONTA"] == "3.05" and r["DENOM_CIA"] not in lucro_operacional:
                lucro_operacional[r["DENOM_CIA"]] = _valor(r)
    lucro = {d: v for d, c in lucro_cand.items()
             if (v := _resolver_lucro(c)) is not None}

    divida: Dict[str, float] = {}
    divida_con: Any = set()
    patrimonio: Dict[str, float] = {}
    for escopo in ("con", "ind"):
        for r in _linhas_opcional(z, f"dfp_cia_aberta_BPP_{escopo}_{ano}.csv"):
            if r["DENOM_CIA"] not in DENOM_PARA_TICKER or r["ORDEM_EXERC"] != "ÚLTIMO":
                continue
            if (r["DS_CONTA"] == ("Patrimônio Líquido Consolidado"
                                  if escopo == "con" else "Patrimônio Líquido")
                    and r["DENOM_CIA"] not in patrimonio):
                patrimonio[r["DENOM_CIA"]] = _valor(r)
            if ("Empréstimos e Financiamentos" in r["DS_CONTA"]
                    and r["CD_CONTA"].count(".") == 2
                    and (escopo == "con" or r["DENOM_CIA"] not in divida_con)):
                divida[r["DENOM_CIA"]] = divida.get(r["DENOM_CIA"], 0.0) + _valor(r)
        if escopo == "con":
            divida_con = set(divida)

    acoes: Dict[str, float] = {}
    for r in _linhas(z, f"dfp_cia_aberta_composicao_capital_{ano}.csv"):
        if r["DENOM_CIA"] in DENOM_PARA_TICKER:
            total = float(r["QT_ACAO_TOTAL_CAP_INTEGR"] or 0)
            tesouro = float(r["QT_ACAO_TOTAL_TESOURO"] or 0)
            if total > tesouro:
                acoes[r["DENOM_CIA"]] = total - tesouro

    registros = []
    for denom, ticker in DENOM_PARA_TICKER.items():
        if denom not in receb or denom not in lucro:
            continue
        pl = patrimonio.get(denom)
        n_acoes = acoes.get(denom)
        registros.append({
            "ticker": ticker,
            "data": receb[denom],  # publico a partir daqui (point-in-time)
            "roe": (lucro[denom] / pl) if pl and pl > 0 else None,
            "lucro_por_acao": (lucro[denom] / n_acoes) if n_acoes else None,
            # Proxy divida/EBITDA: emprestimos (CP+LP) / lucro operacional.
            "deb_ebitda": (divida[denom] / lucro_operacional[denom]
                           if denom in divida and lucro_operacional.get(denom, 0) > 0
                           else None),
            "fonte": "cvm_dfp",
        })
    return registros


def fundamentos_itr_ano(ano: int) -> List[Dict[str, Any]]:
    """ITR trimestral: mesmo ROE/LPA do DFP, mas 4x mais fresco.

    O lucro do ITR e acumulado no ano (DT_INI_EXERC = 01/01); anualizamos
    por 12/meses decorridos para ficar comparavel ao ROE anual do DFP.
    Reapresentacoes (VERSAO > 1) entram com o DT_RECEB da propria versao,
    nunca retroagindo a data em que o numero revisado ficou publico.
    """
    req = urllib.request.Request(URL_ITR.format(ano=ano),
                                 headers={"User-Agent": "barsi-quant-ia"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados = resp.read()
    z = zipfile.ZipFile(io.BytesIO(dados))

    # (denom, dt_refer) -> (versao, dt_receb); fica a maior versao.
    receb: Dict[Any, Any] = {}
    for r in _linhas(z, f"itr_cia_aberta_{ano}.csv"):
        if r["DENOM_CIA"] not in DENOM_PARA_TICKER:
            continue
        chave = (r["DENOM_CIA"], r["DT_REFER"])
        versao = int(r["VERSAO"] or 1)
        if chave not in receb or versao > receb[chave][0]:
            receb[chave] = (versao, r["DT_RECEB"])

    def _da_versao(r: Dict[str, str]) -> bool:
        chave = (r["DENOM_CIA"], r["DT_REFER"])
        return chave in receb and int(r["VERSAO"] or 1) == receb[chave][0]

    lucro_cand: Dict[Any, Dict[str, float]] = {}
    for escopo in ("con", "ind"):
        for r in _linhas_opcional(z, f"itr_cia_aberta_DRE_{escopo}_{ano}.csv"):
            if not (r["DENOM_CIA"] in DENOM_PARA_TICKER and _da_versao(r)
                    and r["ORDEM_EXERC"] == "ÚLTIMO" and _conta_lucro(r)
                    and r["DT_INI_EXERC"] == f"{ano}-01-01"):
                continue
            chave = (r["DENOM_CIA"], r["DT_REFER"])
            if escopo == "ind" and _resolver_lucro(
                    lucro_cand.get(chave, {})) is not None:
                continue
            meses = int(r["DT_REFER"][5:7])
            lucro_cand.setdefault(chave, {})[r["CD_CONTA"]] = (
                _valor(r) * 12.0 / meses)
    lucro = {k: v for k, c in lucro_cand.items()
             if (v := _resolver_lucro(c)) is not None}

    patrimonio: Dict[Any, float] = {}
    for escopo in ("con", "ind"):
        for r in _linhas_opcional(z, f"itr_cia_aberta_BPP_{escopo}_{ano}.csv"):
            if (r["DENOM_CIA"] in DENOM_PARA_TICKER and _da_versao(r)
                    and r["ORDEM_EXERC"] == "ÚLTIMO"
                    and r["DS_CONTA"] == ("Patrimônio Líquido Consolidado"
                                          if escopo == "con"
                                          else "Patrimônio Líquido")):
                patrimonio.setdefault((r["DENOM_CIA"], r["DT_REFER"]),
                                      _valor(r))

    acoes: Dict[Any, float] = {}
    for r in _linhas(z, f"itr_cia_aberta_composicao_capital_{ano}.csv"):
        if r["DENOM_CIA"] in DENOM_PARA_TICKER and _da_versao(r):
            total = float(r["QT_ACAO_TOTAL_CAP_INTEGR"] or 0)
            tesouro = float(r["QT_ACAO_TOTAL_TESOURO"] or 0)
            if total > tesouro:
                acoes[(r["DENOM_CIA"], r["DT_REFER"])] = total - tesouro

    registros = []
    for (denom, _refer), lucro_anualizado in sorted(lucro.items()):
        pl = patrimonio.get((denom, _refer))
        n_acoes = acoes.get((denom, _refer))
        registros.append({
            "ticker": DENOM_PARA_TICKER[denom],
            "data": receb[(denom, _refer)][1],
            "roe": (lucro_anualizado / pl) if pl and pl > 0 else None,
            "lucro_por_acao": (lucro_anualizado / n_acoes) if n_acoes else None,
            "fonte": "cvm_itr",
        })
    return registros


def coletar_fundamentos_cvm(anos: range = range(2015, 2025)) -> List[Dict[str, Any]]:
    registros: List[Dict[str, Any]] = []
    for ano in anos:
        for coletor in (fundamentos_ano, fundamentos_itr_ano):
            try:
                registros.extend(coletor(ano))
            except Exception:
                continue  # ano indisponivel nao derruba o treino
    return registros


DDL_FUNDAMENTOS = """
CREATE TABLE IF NOT EXISTS fundamentos_cvm (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker          TEXT NOT NULL,
    data_publicacao TEXT NOT NULL,
    roe             REAL,
    lucro_por_acao  REAL,
    deb_ebitda      REAL,
    fonte           TEXT NOT NULL DEFAULT 'cvm_dfp',
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(ticker, data_publicacao, fonte)
);
CREATE INDEX IF NOT EXISTS idx_fundamentos_cvm_lookup
    ON fundamentos_cvm(ticker, data_publicacao);
"""


def persistir_fundamentos(db_path: str,
                           registros: List[Dict[str, Any]]) -> int:
    """Grava fundamentos no SQLite local (upsert idempotente).

    Reapresentacao com DT_RECEB novo entra como registro novo; a mesma
    (ticker, data, fonte) atualiza os valores. Retorna quantos registros
    foram gravados.
    """
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(DDL_FUNDAMENTOS)
        gravados = 0
        for r in registros:
            if not r.get("ticker") or not r.get("data"):
                continue
            conn.execute(
                "INSERT INTO fundamentos_cvm"
                " (ticker, data_publicacao, roe, lucro_por_acao,"
                "  deb_ebitda, fonte) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(ticker, data_publicacao, fonte) DO UPDATE SET"
                "  roe = excluded.roe,"
                "  lucro_por_acao = excluded.lucro_por_acao,"
                "  deb_ebitda = excluded.deb_ebitda",
                (str(r["ticker"]).upper(), str(r["data"])[:10], r.get("roe"),
                 r.get("lucro_por_acao"), r.get("deb_ebitda"),
                 r.get("fonte", "cvm_dfp")),
            )
            gravados += 1
        conn.commit()
        return gravados
    finally:
        conn.close()


def atualizar_fundamentos_locais(db_path: str, anos: range) -> int:
    """Coleta DFP+ITR dos anos pedidos e persiste no banco local."""
    return persistir_fundamentos(db_path, coletar_fundamentos_cvm(anos))


if __name__ == "__main__":
    # Uso: python -m barsi.training.cvm_fundamentos <db> [ano_ini ano_fim]
    import sys
    from datetime import date as _date

    _db = sys.argv[1] if len(sys.argv) > 1 else "memory/barsi_memory.db"
    _fim = int(sys.argv[3]) if len(sys.argv) > 3 else _date.today().year
    _ini = int(sys.argv[2]) if len(sys.argv) > 2 else _fim - 2
    _n = atualizar_fundamentos_locais(_db, range(_ini, _fim + 1))
    print(f"fundamentos_cvm: {_n} registros gravados ({_ini}-{_fim})")
