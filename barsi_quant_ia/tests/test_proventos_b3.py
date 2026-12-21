"""Coletor de proventos anunciados da B3: filtro por classe/pagamento futuro."""
from datetime import date

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.services.proventos_b3 import coletar, extrair_anunciados

HOJE = date(2026, 12, 21)

PAYLOAD = [{
    "code": "CMIG",
    "cashDividends": [
        # PN (CMIG4), pagamento futuro: entra
        {"isinCode": "BRCMIGACNPR3", "label": "JRS CAP PROPRIO",
         "rate": "0,11840131614", "lastDatePrior": "23/12/2025",
         "paymentDate": "30/12/2026"},
        # ON (CMIG3) nao esta na carteira pedida: fora
        {"isinCode": "BRCMIGACNOR6", "label": "JRS CAP PROPRIO",
         "rate": "0,11840131614", "lastDatePrior": "23/12/2025",
         "paymentDate": "30/12/2026"},
        # pagamento passado: fora
        {"isinCode": "BRCMIGACNPR3", "label": "DIVIDENDO",
         "rate": "0,50000000000", "lastDatePrior": "30/04/2026",
         "paymentDate": "30/06/2026"},
        # duplicado exato: uma vez so
        {"isinCode": "BRCMIGACNPR3", "label": "JRS CAP PROPRIO",
         "rate": "0,11840131614", "lastDatePrior": "23/12/2025",
         "paymentDate": "30/12/2026"},
    ],
}]


def test_extrair_filtra_classe_e_pagamento_futuro():
    registros = extrair_anunciados(PAYLOAD, ["CMIG4"], hoje=HOJE)
    assert len(registros) == 1
    r = registros[0]
    assert r["ticker"] == "CMIG4"
    assert r["tipo"] == "jcp"
    assert abs(r["valor_por_acao"] - 0.11840131614) < 1e-12
    assert r["data_com"] == "2025-12-23"
    assert r["data_pagamento"] == "2026-12-30"
    assert r["fonte"] == "b3"


def test_coletar_grava_idempotente_e_isola_falha(tmp_path):
    repo = BudgetRepository(str(tmp_path / "teste.db"))

    def buscar(codigo):
        if codigo == "PETR":
            raise RuntimeError("rede fora")
        return PAYLOAD

    resultado = coletar(repo, ["CMIG4", "PETR4", "MXRF11"],
                        hoje=HOJE, buscar=buscar)
    assert resultado == {"encontrados": 1, "gravados": 1,
                         "falhas": ["PETR"]}
    de_novo = coletar(repo, ["CMIG4"], hoje=HOJE, buscar=buscar)
    assert de_novo["gravados"] == 0  # UNIQUE segura a duplicata
