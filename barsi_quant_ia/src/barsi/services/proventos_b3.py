"""Coleta automatica de proventos anunciados na B3 (acoes).

Fonte oficial e gratuita: o endpoint publico de empresas listadas da B3
(sistemaswebb3-listados), o mesmo que alimenta a pagina de proventos de
cada companhia. Sem isso, a tabela proventos_anunciados so tinha o que
fosse semeado a mao e envelhecia em silencio.

Limite conhecido da fonte, medido em 2026-12-21: o endpoint so lista o
provento depois que a data-com passa. Ele nao avisa a data-com futura
(isso continua vindo de anuncio/manual), mas garante o alerta de
pagamento de tudo que ja foi deliberado -- inclusive parcelas que a
semeadura manual nao conhecia. FIIs e units (sufixo 11) ficam fora:
o endpoint de fundos nao respondeu de forma utilizavel.
"""
import base64
import json
import urllib.request
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional

URL = ("https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/"
       "CompanyCall/GetListedSupplementCompany/{payload}")

# Classe no ISIN (BR + codigo + classe) -> sufixo do ticker.
CLASSE_PARA_SUFIXO = {"ACNOR": "3", "ACNPR": "4", "ACNPA": "5", "ACNPB": "6"}
LABEL_PARA_TIPO = {
    "DIVIDENDO": "dividendo",
    "JRS CAP PROPRIO": "jcp",
    "RENDIMENTO": "rendimento",
}


def _data(texto: Optional[str]) -> Optional[date]:
    try:
        return datetime.strptime(texto or "", "%d/%m/%Y").date()
    except ValueError:
        return None


def _valor(texto: Optional[str]) -> Optional[float]:
    try:
        return float((texto or "").replace(".", "").replace(",", "."))
    except ValueError:
        return None


def extrair_anunciados(payload: Any, tickers: List[str],
                       hoje: Optional[date] = None) -> List[Dict[str, Any]]:
    """Filtra cashDividends da B3 para os tickers pedidos, pagamento futuro."""
    hoje = hoje or date.today()
    desejados = {t.strip().upper() for t in tickers}
    registros: List[Dict[str, Any]] = []
    vistos = set()
    empresas = payload if isinstance(payload, list) else [payload]
    for empresa in empresas:
        if not isinstance(empresa, dict):
            continue
        for item in empresa.get("cashDividends") or []:
            isin = (item.get("isinCode") or "").upper()
            if len(isin) < 12:
                continue
            codigo, classe = isin[2:6], isin[6:11]
            sufixo = CLASSE_PARA_SUFIXO.get(classe)
            if sufixo is None:
                continue
            ticker = codigo + sufixo
            if ticker not in desejados:
                continue
            pagamento = _data(item.get("paymentDate"))
            valor = _valor(item.get("rate"))
            tipo = LABEL_PARA_TIPO.get((item.get("label") or "").upper())
            if pagamento is None or valor is None or valor <= 0 or tipo is None:
                continue
            if pagamento < hoje:
                continue
            data_com = _data(item.get("lastDatePrior"))
            chave = (ticker, tipo, valor,
                     data_com.isoformat() if data_com else None,
                     pagamento.isoformat())
            if chave in vistos:
                continue
            vistos.add(chave)
            registros.append({
                "ticker": ticker, "tipo": tipo, "valor_por_acao": valor,
                "data_com": data_com.isoformat() if data_com else None,
                "data_pagamento": pagamento.isoformat(), "fonte": "b3",
            })
    return registros


def buscar_empresa(codigo: str, timeout: int = 20) -> Any:
    payload = base64.b64encode(json.dumps(
        {"issuingCompany": codigo, "language": "pt-br"}).encode()).decode()
    req = urllib.request.Request(
        URL.format(payload=payload), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def coletar(repo: Any, tickers: List[str], hoje: Optional[date] = None,
            buscar: Callable[[str], Any] = buscar_empresa) -> Dict[str, Any]:
    """Coleta e grava (idempotente) os anunciados dos tickers de acoes.

    Falha de um emissor nao derruba os outros nem o scan que chama isto.
    """
    acoes = [t.strip().upper() for t in tickers
             if not t.strip().upper().endswith("11")]
    gravados = 0
    encontrados = 0
    falhas: List[str] = []
    for codigo in sorted({t[:4] for t in acoes}):
        try:
            payload = buscar(codigo)
        except Exception:
            falhas.append(codigo)
            continue
        registros = extrair_anunciados(
            payload, [t for t in acoes if t.startswith(codigo)], hoje=hoje)
        encontrados += len(registros)
        for r in registros:
            if repo.registrar_provento_anunciado(**r):
                gravados += 1
    return {"encontrados": encontrados, "gravados": gravados,
            "falhas": falhas}


if __name__ == "__main__":
    from barsi.adapters.history.budget_repository import BudgetRepository
    from barsi.config import settings

    repositorio = BudgetRepository(settings.sqlite_db_path)
    tickers_carteira = [p.ticker for p in repositorio.load_positions()]
    print(coletar(repositorio, tickers_carteira))
