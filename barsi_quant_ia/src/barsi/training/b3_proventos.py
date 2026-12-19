"""Importador do extrato de proventos recebidos da B3 (Area do Investidor).

Converte o .xlsx exportado em registros de dividendos no formato que
`point_in_time.build_samples` consome:
  {"ticker", "data" (YYYY-MM-DD), "valor_por_cota", "valor_liquido",
   "quantidade", "tipo"}

E o rotulo real do dataset: provento que efetivamente caiu, nao estimativa.
"""
from datetime import datetime
from typing import Any, Dict, List, Sequence


def parse_proventos_rows(rows: Sequence[Sequence[Any]]) -> List[Dict[str, Any]]:
    """rows: linhas da planilha, primeira = cabecalho da B3."""
    registros: List[Dict[str, Any]] = []
    for r in rows[1:]:
        if not r or not r[0]:
            continue
        produto, pagamento, tipo, _inst, qtd, preco_unit, valor_liq = r[:7]
        ticker = str(produto).split(" - ")[0].strip().upper()
        data = datetime.strptime(str(pagamento).strip(), "%d/%m/%Y").date().isoformat()
        registros.append({
            "ticker": ticker,
            "data": data,
            "valor_por_cota": float(preco_unit or 0.0),
            "valor_liquido": float(valor_liq or 0.0),
            "quantidade": float(qtd or 0),
            "tipo": str(tipo or ""),
        })
    return sorted(registros, key=lambda d: (d["data"], d["ticker"]))


def load_proventos_xlsx(path: str) -> List[Dict[str, Any]]:
    from openpyxl import load_workbook

    ws = load_workbook(path, data_only=True).active
    return parse_proventos_rows(list(ws.iter_rows(values_only=True)))


def resumo_proventos(registros: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    por_ano: Dict[str, float] = {}
    por_ticker: Dict[str, float] = {}
    for d in registros:
        por_ano[d["data"][:4]] = round(por_ano.get(d["data"][:4], 0.0) + d["valor_liquido"], 2)
        por_ticker[d["ticker"]] = round(por_ticker.get(d["ticker"], 0.0) + d["valor_liquido"], 2)
    return {
        "lancamentos": len(registros),
        "total": round(sum(d["valor_liquido"] for d in registros), 2),
        "por_ano": dict(sorted(por_ano.items())),
        "por_ticker": dict(sorted(por_ticker.items(), key=lambda kv: -kv[1])),
    }
