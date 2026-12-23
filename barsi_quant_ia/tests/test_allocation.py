"""Etapa 5: alocacao de aportes com restricoes e explicacao."""
from barsi.domain.allocation import sugerir_alocacao

CANDIDATOS = [
    {"ticker": "BBAS3", "setor": "Bancos", "preco": 25.0, "dy": 9.0,
     "margem_seguranca": 60.0, "dss_score": 0.85, "valor_atual": 1000.0},
    {"ticker": "ITUB4", "setor": "Bancos", "preco": 35.0, "dy": 7.0,
     "margem_seguranca": 30.0, "dss_score": 0.80, "valor_atual": 3000.0},
    {"ticker": "TAEE11", "setor": "Energia", "preco": 40.0, "dy": 8.0,
     "margem_seguranca": 45.0, "dss_score": 0.90, "valor_atual": 500.0},
    {"ticker": "CARO3", "setor": "Varejo", "preco": 50.0, "dy": 3.0,
     "margem_seguranca": -10.0, "dss_score": 0.90, "valor_atual": 0.0},
    {"ticker": "RISCO3", "setor": "Energia", "preco": 10.0, "dy": 12.0,
     "margem_seguranca": 80.0, "dss_score": 0.30, "dss_veto": True,
     "valor_atual": 0.0},
]


def test_respeita_regras_e_tetos():
    # Piso classico de 6% explicito: ITUB4 (7%) e TAEE11 (8%) entram.
    r = sugerir_alocacao(1000.0, CANDIDATOS, patrimonio_total=10000.0,
                         dy_minimo=6.0)
    tickers = {s["ticker"] for s in r["sugestoes"]}
    assert "CARO3" not in tickers and "RISCO3" not in tickers
    assert {e["ticker"] for e in r["excluidos"]} == {"CARO3", "RISCO3"}
    for s in r["sugestoes"]:
        assert s["valor"] <= 400.0 + 1e-9  # teto por ativo 40%
        assert s["cotas"] >= 1 and s["motivo"]
    bancos = sum(s["valor"] for s in r["sugestoes"] if s["setor"] == "Bancos")
    assert bancos <= 500.0 + 1e-9  # teto por setor 50%
    assert r["total_alocado"] + r["caixa_restante"] == 1000.0


def test_sem_candidato_elegivel_caixa_intacto():
    r = sugerir_alocacao(500.0, [CANDIDATOS[3]], patrimonio_total=10000.0)
    assert r["sugestoes"] == [] and r["caixa_restante"] == 500.0


def test_orcamento_pequeno_nao_forca_compra():
    r = sugerir_alocacao(20.0, CANDIDATOS, patrimonio_total=10000.0)
    # Menor preco elegivel e 25: nada cabe, caixa fica inteiro.
    assert r["sugestoes"] == [] and r["caixa_restante"] == 20.0


def test_piso_padrao_9_por_cento_puxa_dy_medio():
    # Padrao novo: aporte novo so em DY >= 9% (meta DY medio >= 10%).
    r = sugerir_alocacao(1000.0, CANDIDATOS, patrimonio_total=10000.0)
    assert {s["ticker"] for s in r["sugestoes"]} == {"BBAS3"}
    excluidos = {e["ticker"]: e["motivos"] for e in r["excluidos"]}
    assert any("piso do aporte" in m for m in excluidos["ITUB4"])
    assert r["dy_minimo"] == 9.0
    assert r["dy_medio_ponderado_aporte"] >= 9.0
    assert r["renda_anual_estimada_aporte"] == round(
        r["total_alocado"] * r["dy_medio_ponderado_aporte"] / 100.0, 2)


def test_sem_dy_9_caixa_intacto_nao_forca_compra():
    # So candidato de DY 7%: com o piso de 9% o aporte espera em caixa
    # em vez de diluir o DY medio da carteira.
    r = sugerir_alocacao(500.0, [CANDIDATOS[1]], patrimonio_total=10000.0)
    assert r["sugestoes"] == [] and r["caixa_restante"] == 500.0
