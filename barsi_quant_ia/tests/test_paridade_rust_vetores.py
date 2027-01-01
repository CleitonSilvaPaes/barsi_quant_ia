"""Os vetores de paridade Rust nao podem ficar velhos em relacao ao Python.

O teste Rust (native/rust/tests/paridade_alocacao.rs) compara o motor
em Rust com paridade_vetores.txt. Este teste roda no CI Python e
garante que o arquivo continua sendo exatamente a saida atual de
sugerir_alocacao: se a regra mudar no Python, ele quebra e pede para
regenerar com native/rust/tests/gerar_vetores_paridade.py.
"""
from pathlib import Path

from barsi.domain.allocation import sugerir_alocacao

VETORES = (Path(__file__).resolve().parents[2]
           / "native" / "rust" / "tests" / "paridade_vetores.txt")


def _casos():
    linhas = [l for l in VETORES.read_text(encoding="utf-8").splitlines()
              if not l.startswith("#")]
    i = 0
    while i < len(linhas):
        cab = linhas[i].split("|")
        assert cab[0] == "CASO"
        nome, orcamento = cab[1], float(cab[2])
        params = {
            "patrimonio_total": float(cab[3]),
            "max_por_ativo": float(cab[4]),
            "max_por_setor": float(cab[5]),
            "dy_minimo": float(cab[6]),
            "max_ativos": int(cab[7]) or None,
        }
        candidatos, esperado, sugestoes, excluidos = [], None, [], []
        i += 1
        while linhas[i] != "FIM":
            c = linhas[i].split("|")
            if c[0] == "CAND":
                cand = {
                    "ticker": c[1], "preco": float(c[3]), "dy": float(c[4]),
                    "margem_seguranca": float(c[5]),
                    "dss_score": float(c[6]), "valor_atual": float(c[8]),
                }
                if c[2] != "-":
                    cand["setor"] = c[2]
                if c[7] == "1":
                    cand["dss_veto"] = True
                if c[9] != "-":
                    cand["peso_alvo"] = float(c[9])
                candidatos.append(cand)
            elif c[0] == "ESP":
                esperado = c
            elif c[0] == "SUG":
                sugestoes.append(c)
            elif c[0] == "EXC":
                excluidos.append(c)
            i += 1
        i += 1
        yield nome, orcamento, candidatos, params, esperado, sugestoes, excluidos


def test_vetores_batem_com_python_atual():
    casos = list(_casos())
    assert len(casos) >= 200
    for nome, orcamento, candidatos, params, esp, sug_esp, exc_esp in casos:
        r = sugerir_alocacao(orcamento, candidatos, **params)
        assert r.get("total_alocado", 0.0) == float(esp[1]), nome
        assert r["caixa_restante"] == float(esp[2]), nome
        assert r.get("dy_medio_ponderado_aporte", 0.0) == float(esp[3]), nome
        assert r.get("renda_anual_estimada_aporte", 0.0) == float(esp[4]), nome
        assert (r.get("motivo") or "-") == esp[5], nome
        assert len(r["sugestoes"]) == len(sug_esp), nome
        for s, e in zip(r["sugestoes"], sug_esp):
            assert s["ticker"] == e[1] and s["setor"] == e[2], nome
            assert s["cotas"] == int(e[3]) and s["valor"] == float(e[5]), nome
            assert s["score"] == float(e[6]) and s["motivo"] == e[8], nome
        assert len(r.get("excluidos", [])) == len(exc_esp), nome
        for x, e in zip(r.get("excluidos", []), exc_esp):
            assert x["ticker"] == e[1], nome
            assert ";".join(x["motivos"]) == e[2], nome
