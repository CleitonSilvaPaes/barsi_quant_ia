"""Coletor de proventos anunciados da B3: filtro por classe/pagamento futuro."""
from datetime import date

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.services.proventos_b3 import (
    coletar, extrair_anunciados, extrair_historico)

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
                        hoje=HOJE, buscar=buscar,
                        buscar_fii=lambda codigo: {"cashDividends": []})
    # Anunciado: so o pagamento futuro. Oficial: futuro + o passado
    # que a fonte ainda lista (base de 12m do feedback do DSS).
    assert resultado == {"encontrados": 1, "gravados": 1,
                         "oficiais_encontrados": 2,
                         "oficiais_gravados": 2,
                         "falhas": ["PETR"]}
    de_novo = coletar(repo, ["CMIG4"], hoje=HOJE, buscar=buscar)
    assert de_novo["gravados"] == 0  # UNIQUE segura a duplicata
    assert de_novo["oficiais_gravados"] == 0


def test_extrair_historico_inclui_pagamento_passado_sem_duplicar():
    registros = extrair_historico(PAYLOAD, ["CMIG4"])
    assert [(r["tipo"], r["data_pagamento"]) for r in registros] == [
        ("jcp", "2026-12-30"), ("dividendo", "2026-06-30")]


# Fixture real capturada em 2026-12-26 do endpoint de fundos da B3
# (GetListedSupplementFunds), recortada aos itens que importam.
PAYLOAD_FII = {
    "code": "KNCR",
    "cashDividends": [
        # cota principal: entra
        {"isinCode": "BRKNCRCTF000", "label": "RENDIMENTO",
         "rate": "1,00000000000", "lastDatePrior": "30/11/2026",
         "paymentDate": "11/12/2026"},
        # recibos de subscricao repetem o mesmo rendimento: fora
        {"isinCode": "BRKNCRR37M18", "label": "RENDIMENTO",
         "rate": "1,00000000000", "lastDatePrior": "30/11/2026",
         "paymentDate": "11/12/2026"},
        {"isinCode": "BRKNCRR38M17", "label": "RENDIMENTO",
         "rate": "1,00000000000", "lastDatePrior": "30/11/2026",
         "paymentDate": "11/12/2026"},
        # mes anterior, pagamento passado: fora
        {"isinCode": "BRKNCRCTF000", "label": "RENDIMENTO",
         "rate": "1,00000000000", "lastDatePrior": "30/10/2026",
         "paymentDate": "13/11/2026"},
    ],
}


def test_extrair_fii_cota_principal_sem_recibos():
    registros = extrair_anunciados(
        PAYLOAD_FII, ["KNCR11"], hoje=date(2026, 12, 1))
    assert len(registros) == 1
    r = registros[0]
    assert r["ticker"] == "KNCR11"
    assert r["tipo"] == "rendimento"
    assert r["valor_por_acao"] == 1.0
    assert r["data_com"] == "2026-11-30"
    assert r["data_pagamento"] == "2026-12-11"


def test_coletar_fii_pelo_endpoint_de_fundos_idempotente(tmp_path):
    repo = BudgetRepository(str(tmp_path / "teste.db"))
    chamadas = []

    def buscar_fii(codigo):
        chamadas.append(codigo)
        return PAYLOAD_FII

    resultado = coletar(repo, ["KNCR11"], hoje=date(2026, 12, 1),
                        buscar_fii=buscar_fii)
    assert chamadas == ["KNCR"]
    assert resultado == {"encontrados": 1, "gravados": 1,
                         "oficiais_encontrados": 2,
                         "oficiais_gravados": 2, "falhas": []}
    de_novo = coletar(repo, ["KNCR11"], hoje=date(2026, 12, 1),
                      buscar_fii=buscar_fii)
    assert de_novo["gravados"] == 0  # UNIQUE segura a duplicata
    assert de_novo["oficiais_gravados"] == 0
