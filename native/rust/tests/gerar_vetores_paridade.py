"""Gera os vetores de paridade Python -> Rust do motor de alocacao.

Rode da raiz do repo:  python native/rust/tests/gerar_vetores_paridade.py
Escreve native/rust/tests/paridade_vetores.txt, lido pelo teste Rust
(native/rust/tests/paridade_alocacao.rs) e conferido pelo pytest
(barsi_quant_ia/tests/test_paridade_rust_vetores.py), que garante que
os vetores nao ficaram velhos em relacao ao Python.

Formato texto simples, sem dependencia: campos separados por |.
Floats em repr completo, para o Rust ler o mesmo f64 que o Python usou.
"""
import random
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(RAIZ / "barsi_quant_ia" / "src"))

from barsi.domain.allocation import sugerir_alocacao  # noqa: E402

# Carteira real do investidor (posicoes publicas, sem dado pessoal):
# ticker, setor, preco, dy, margem, valor_atual aproximados do snapshot.
CARTEIRA = [
    {"ticker": "BBAS3", "setor": "Bancos", "preco": 14.54, "dy": 3.0,
     "margem_seguranca": 15.4, "dss_score": 0.92, "valor_atual": 1017.8},
    {"ticker": "XPLG11", "setor": "FIIs", "preco": 82.65, "dy": 9.6,
     "margem_seguranca": 13.7, "dss_score": 0.95, "valor_atual": 165.3},
    {"ticker": "PETR4", "setor": "Energia", "preco": 40.64, "dy": 6.6,
     "margem_seguranca": 8.9, "dss_score": 0.92, "valor_atual": 1300.48},
    {"ticker": "ITUB4", "setor": "Bancos", "preco": 38.66, "dy": 6.5,
     "margem_seguranca": 7.1, "dss_score": 1.0, "valor_atual": 270.62},
    {"ticker": "BBSE3", "setor": "Seguros", "preco": 35.88, "dy": 6.3,
     "margem_seguranca": 4.7, "dss_score": 0.97, "valor_atual": 897.0},
    {"ticker": "SAPR4", "setor": "Saneamento", "preco": 6.62, "dy": 5.7,
     "margem_seguranca": -5.1, "dss_score": 0.84, "valor_atual": 781.16},
    {"ticker": "CMIG4", "setor": "Energia", "preco": 11.03, "dy": 5.8,
     "margem_seguranca": -4.2, "dss_score": 0.9, "valor_atual": 44.12},
    {"ticker": "HGCR11", "setor": "FIIs", "preco": 85.68, "dy": 9.1,
     "margem_seguranca": -23.0, "dss_score": 0.93, "valor_atual": 171.36},
    {"ticker": "MXRF11", "setor": "FIIs", "preco": 8.62, "dy": 9.0,
     "margem_seguranca": -26.6, "dss_score": 0.94, "valor_atual": 3163.54},
    {"ticker": "KNCR11", "setor": "FIIs", "preco": 102.64, "dy": 9.1,
     "margem_seguranca": -28.1, "dss_score": 0.96, "valor_atual": 1744.88},
]
PATRIMONIO = 9556.26


def casos_fixos():
    yield ("carteira-real-750-piso9", 750.0, CARTEIRA,
           {"patrimonio_total": PATRIMONIO})
    yield ("carteira-real-750-piso6", 750.0, CARTEIRA,
           {"patrimonio_total": PATRIMONIO, "dy_minimo": 6.0})
    yield ("carteira-real-790-piso9", 790.35, CARTEIRA,
           {"patrimonio_total": PATRIMONIO})
    yield ("carteira-real-5000-piso6", 5000.0, CARTEIRA,
           {"patrimonio_total": PATRIMONIO, "dy_minimo": 6.0})
    yield ("nada-passa-no-piso", 750.0,
           [c for c in CARTEIRA if c["dy"] < 9.0],
           {"patrimonio_total": PATRIMONIO})
    yield ("orcamento-zero", 0.0, CARTEIRA, {"patrimonio_total": PATRIMONIO})
    yield ("orcamento-pequeno", 20.0, CARTEIRA,
           {"patrimonio_total": PATRIMONIO})
    yield ("vetado-e-sem-preco", 1000.0, [
        {"ticker": "RISCO3", "setor": "Energia", "preco": 10.0, "dy": 12.0,
         "margem_seguranca": 80.0, "dss_score": 0.3, "dss_veto": True},
        {"ticker": "SEMPR3", "setor": "Bancos", "preco": 0.0, "dy": 11.0,
         "margem_seguranca": 50.0, "dss_score": 0.9},
        {"ticker": "BOMF11", "setor": "FIIs", "preco": 10.0, "dy": 9.5,
         "margem_seguranca": 20.0, "dss_score": 0.9},
    ], {"patrimonio_total": 10000.0})
    # Teto de setor estoura: tres FIIs elegiveis, setor trava em 50%.
    yield ("teto-setor", 1000.0, [
        {"ticker": "FIIA11", "setor": "FIIs", "preco": 10.0, "dy": 10.0,
         "margem_seguranca": 30.0, "dss_score": 0.9},
        {"ticker": "FIIB11", "setor": "FIIs", "preco": 10.0, "dy": 9.8,
         "margem_seguranca": 25.0, "dss_score": 0.9},
        {"ticker": "FIIC11", "setor": "FIIs", "preco": 10.0, "dy": 9.6,
         "margem_seguranca": 20.0, "dss_score": 0.9},
    ], {"patrimonio_total": 0.0})
    # Empate de score e margem .5: ordem estavel e arredondamento do motivo.
    yield ("empate-e-meio", 333.33, [
        {"ticker": "AAAA3", "setor": "Bancos", "preco": 7.77, "dy": 9.25,
         "margem_seguranca": 12.5, "dss_score": 0.875},
        {"ticker": "BBBB3", "setor": "Energia", "preco": 7.77, "dy": 9.25,
         "margem_seguranca": 12.5, "dss_score": 0.875},
    ], {"patrimonio_total": 1000.0, "dy_minimo": 9.25})
    yield ("peso-alvo-explicito", 1000.0, [
        {"ticker": "PESA3", "setor": "Bancos", "preco": 20.0, "dy": 10.0,
         "margem_seguranca": 40.0, "dss_score": 0.9, "valor_atual": 100.0,
         "peso_alvo": 0.30},
        {"ticker": "PESB3", "setor": "Energia", "preco": 20.0, "dy": 10.0,
         "margem_seguranca": 40.0, "dss_score": 0.9, "valor_atual": 2900.0,
         "peso_alvo": 0.30},
    ], {"patrimonio_total": 10000.0})
    yield ("sem-setor", 500.0, [
        {"ticker": "ORFA3", "preco": 10.0, "dy": 10.0,
         "margem_seguranca": 30.0, "dss_score": 0.9},
    ], {})
    # Limite de 4 ativos: seis elegiveis, os dois de menor score ficam
    # fora com motivo declarado.
    yield ("limite-4-ativos", 1000.0, [
        {"ticker": f"FOCO{i}3", "setor": f"Setor{i}", "preco": 10.0,
         "dy": 10.0 + i, "margem_seguranca": 50.0 - 5 * i,
         "dss_score": 0.9}
        for i in range(6)
    ], {})
    # Empate de score no corte: ordem de entrada decide quem entra.
    yield ("limite-4-empate", 1000.0, [
        {"ticker": f"EMP{i}3", "setor": f"Setor{i}", "preco": 10.0,
         "dy": 10.0, "margem_seguranca": 30.0, "dss_score": 0.9}
        for i in range(6)
    ], {})
    # Menos de 4 elegiveis: limite nao exclui ninguem.
    yield ("limite-menos-de-4", 1000.0, [
        {"ticker": f"POUC{i}3", "setor": f"Setor{i}", "preco": 10.0,
         "dy": 10.0, "margem_seguranca": 30.0 - i, "dss_score": 0.9}
        for i in range(3)
    ], {})
    # Escolhido caro demais para uma cota: a vaga passa ao proximo.
    yield ("limite-vaga-preenchida", 1000.0, [
        {"ticker": "CARO3", "setor": "Setor0", "preco": 900.0, "dy": 14.0,
         "margem_seguranca": 90.0, "dss_score": 1.0},
    ] + [
        {"ticker": f"BAR{i}3", "setor": f"Setor{i + 1}", "preco": 10.0,
         "dy": 10.0, "margem_seguranca": 30.0 - i, "dss_score": 0.9}
        for i in range(5)
    ], {})
    # Teto de setor interagindo com o limite: topo e todo de FIIs, o
    # setor trava em 50%, vagas sem cota passam adiante ate o banco.
    yield ("limite-teto-setor", 1000.0, [
        {"ticker": f"FII{i}11", "setor": "FIIs", "preco": 10.0,
         "dy": 12.0 - 0.5 * i, "margem_seguranca": 60.0 - 5 * i,
         "dss_score": 0.95}
        for i in range(5)
    ] + [
        {"ticker": "BANC3", "setor": "Bancos", "preco": 10.0, "dy": 9.5,
         "margem_seguranca": 10.0, "dss_score": 0.8},
    ], {})
    # Limite configuravel menor e limite desligado.
    yield ("limite-2-ativos", 1000.0, [
        {"ticker": f"DUO{i}3", "setor": f"Setor{i}", "preco": 10.0,
         "dy": 10.0 + i, "margem_seguranca": 50.0 - 5 * i,
         "dss_score": 0.9}
        for i in range(5)
    ], {"max_ativos": 2})
    yield ("limite-desligado", 1000.0, [
        {"ticker": f"LIV{i}3", "setor": f"Setor{i}", "preco": 10.0,
         "dy": 10.0 + i, "margem_seguranca": 50.0 - 5 * i,
         "dss_score": 0.9}
        for i in range(6)
    ], {"max_ativos": None})


def casos_gerados(n=200, semente=20261225):
    rng = random.Random(semente)
    setores = ["Bancos", "Energia", "FIIs", "Seguros", "Saneamento"]
    for i in range(n):
        k = rng.randint(1, 12)
        candidatos = []
        for j in range(k):
            c = {
                "ticker": f"GEN{j:02d}{rng.choice('345')}",
                "setor": rng.choice(setores),
                "preco": round(rng.uniform(3.0, 120.0), 2),
                "dy": round(rng.uniform(0.0, 14.0), 2),
                "margem_seguranca": round(rng.uniform(-40.0, 90.0), 2),
                "dss_score": round(rng.uniform(0.2, 1.0), 3),
                "valor_atual": round(rng.uniform(0.0, 4000.0), 2),
            }
            if rng.random() < 0.1:
                c["dss_veto"] = True
            if rng.random() < 0.2:
                c["peso_alvo"] = round(rng.uniform(0.05, 0.4), 3)
            candidatos.append(c)
        params = {
            "patrimonio_total": round(rng.uniform(0.0, 30000.0), 2),
            "dy_minimo": rng.choice([6.0, 7.5, 9.0, 9.0, 10.0]),
        }
        if rng.random() < 0.2:
            params["max_por_ativo"] = rng.choice([0.25, 0.4, 0.6])
            params["max_por_setor"] = rng.choice([0.4, 0.5, 0.8])
        if rng.random() < 0.4:
            params["max_ativos"] = rng.choice([1, 2, 3, 4, 6, None])
        orcamento = round(rng.uniform(10.0, 6000.0), 2)
        yield (f"gerado-{i:03d}", orcamento, candidatos, params)


def f(x):
    return repr(float(x))


def serializar(casos):
    linhas = ["# vetores de paridade alocacao Python->Rust; "
              "gerado por gerar_vetores_paridade.py"]
    for nome, orcamento, candidatos, params in casos:
        r = sugerir_alocacao(orcamento, candidatos, **params)
        linhas.append("|".join([
            "CASO", nome, f(orcamento),
            f(params.get("patrimonio_total", 0.0)),
            f(params.get("max_por_ativo", 0.40)),
            f(params.get("max_por_setor", 0.50)),
            f(params.get("dy_minimo", 9.0)),
            str(params.get("max_ativos", 4) or 0),
        ]))
        for c in candidatos:
            linhas.append("|".join([
                "CAND", c["ticker"], c.get("setor") or "-",
                f(c.get("preco", 0.0)), f(c.get("dy", 0.0)),
                f(c.get("margem_seguranca", 0.0)),
                f(c.get("dss_score", 0.5)),
                "1" if c.get("dss_veto") else "0",
                f(c.get("valor_atual", 0.0)),
                f(c["peso_alvo"]) if "peso_alvo" in c else "-",
            ]))
        linhas.append("|".join([
            "ESP", f(r.get("total_alocado", 0.0)), f(r["caixa_restante"]),
            f(r.get("dy_medio_ponderado_aporte", 0.0)),
            f(r.get("renda_anual_estimada_aporte", 0.0)),
            r.get("motivo") or "-",
        ]))
        for s in r["sugestoes"]:
            linhas.append("|".join([
                "SUG", s["ticker"], s["setor"], str(s["cotas"]),
                f(s["preco"]), f(s["valor"]), f(s["score"]), f(s["dy"]),
                s["motivo"],
            ]))
        for e in r.get("excluidos", []):
            linhas.append("|".join(
                ["EXC", e["ticker"], ";".join(e["motivos"])]))
        linhas.append("FIM")
    return "\n".join(linhas) + "\n"


def main():
    casos = list(casos_fixos()) + list(casos_gerados())
    destino = Path(__file__).with_name("paridade_vetores.txt")
    destino.write_text(serializar(casos), encoding="utf-8")
    print(f"{len(casos)} casos -> {destino}")


if __name__ == "__main__":
    main()
