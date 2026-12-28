"""Criterio de promocao do retreino com data corrigida e avaliacao de limiares de veto."""
from datetime import date

from barsi.training.point_in_time import (
    Sample,
    _tabela_limiares,
    avaliar_limiares_veto,
    estudo_limiar_veto_aninhado,
)
from barsi.training.treino_dss import _variante_vazada, criterio_promocao


def _res(acc, base, auc):
    return {"gbm_accuracy": acc, "baseline_accuracy": base, "gbm_auc": auc}


def test_promove_no_empate_honesto():
    c = criterio_promocao(_res(0.848, 0.850, 0.81), _res(0.850, 0.850, 0.81))
    assert c["promover"] is True


def test_nao_promove_longe_do_baseline():
    # Caso real 2026-12-27: 84,31% contra baseline 84,89% (0,58 p.p.).
    c = criterio_promocao(_res(0.8431, 0.8489, 0.8085),
                          _res(0.8439, 0.8489, 0.8099))
    assert c["promover"] is False
    assert c["checagens"]["perto_do_baseline"] is False
    assert c["checagens"]["nao_pior_que_vazado"] is True
    assert c["checagens"]["auc_minimo"] is True


def test_nao_promove_muito_pior_que_vazado_ou_auc_baixo():
    assert criterio_promocao(_res(0.840, 0.841, 0.81),
                             _res(0.855, 0.841, 0.82))["promover"] is False
    assert criterio_promocao(_res(0.850, 0.851, 0.65),
                             _res(0.850, 0.851, 0.66))["promover"] is False


def test_variante_vazada_data_no_dia_1_sem_mutar_original():
    snaps = [{"ticker": "EXEMPLO3", "data": "2024-03-31", "preco": 10.0}]
    vaz = _variante_vazada(snaps)
    assert vaz[0]["data"] == "2024-03-01"
    assert snaps[0]["data"] == "2024-03-31"


def test_avaliar_limiares_veto_calcula_vetos_falsos_e_cortes_evitados():
    # Gera 40 amostras sinteticas com separacao clara na feature 0
    amostras = []
    for i in range(40):
        mes = (i % 12) + 1
        ano = 2020 + (i // 12)
        corte = i % 3 == 0
        feats = [0.1 if corte else 0.9, 0.5, 0.5, 0.5, 0.8, 0.5, 0.5, 0.5, 0.5, 0.5, 1.0]
        amostras.append(Sample(
            ticker=f"T{i % 4}3",
            as_of=date(ano, mes, 1),
            features=feats,
            label=0 if corte else 1,
            missing=[],
        ))
    res = avaliar_limiares_veto(amostras, limiares=(0.30, 0.40, 0.50), n_janelas=3)
    assert res["janelas"] >= 1
    assert len(res["limiares"]) == 3
    for item in res["limiares"]:
        assert item["vetados"] == item["cortes_evitados"] + item["vetos_falsos"]
        assert 0.0 <= item["acuracia"] <= 1.0


def test_tabela_limiares_utilidade_lambda_meio():
    # 4 amostras: probs/labels conhecidos, conta conferida a mao.
    probs = [0.30, 0.50, 0.50, 0.90]
    labels = [0, 0, 1, 1]
    tab = {t["limiar"]: t for t in _tabela_limiares(probs, labels, (0.40, 0.60))}
    # 0,40: veta 1 corte, 0 falsos -> utilidade 1/4*1000 = 250
    assert tab[0.40]["cortes_evitados"] == 1
    assert tab[0.40]["vetos_falsos"] == 0
    assert tab[0.40]["utilidade_por_1000"] == 250.0
    # 0,60: veta 2 cortes e 1 falso -> (2 - 0,5)/4*1000 = 375
    assert tab[0.60]["cortes_evitados"] == 2
    assert tab[0.60]["vetos_falsos"] == 1
    assert tab[0.60]["utilidade_por_1000"] == 375.0
    assert tab[0.60]["taxa_veto_falso"] == 0.5


def test_estudo_limiar_veto_aninhado_selecao_e_avaliacao_separadas():
    # Amostras mensais 2015-2024, feature 0 separa corte de sustentacao
    # com ruido: a estrutura selecao/avaliacao e o purge tem que valer,
    # e a decisao segue as checagens declaradas.
    amostras = []
    for i in range(120):
        ano = 2015 + i // 12
        mes = i % 12 + 1
        for j in range(10):
            corte = (i + j) % 4 == 0
            base = 0.25 if corte else 0.80
            feats = [base + ((i * 7 + j * 3) % 10) / 100.0,
                     0.5, 0.5, 0.5, 0.8, 0.5, 0.5, 0.5, 0.5, 0.5, 1.0]
            amostras.append(Sample(
                ticker=f"T{j}3", as_of=date(ano, mes, 1),
                features=feats, label=0 if corte else 1, missing=[]))
    res = estudo_limiar_veto_aninhado(amostras, n_janelas=4)
    assert res["janelas"] == 4
    assert res["criterio"]["candidatos"] == [0.40, 0.60]
    assert res["selecao"]["amostras"] > 0
    assert res["avaliacao"]["amostras"] > 0
    # Selecao menor que metade das amostras de teste: purge cortou.
    assert res["selecao"]["amostras"] < res["avaliacao"]["amostras"]
    assert res["trocar_limiar"] == all(res["checagens"].values())
    if not res["trocar_limiar"]:
        assert res["limiar_final"] == 0.40
