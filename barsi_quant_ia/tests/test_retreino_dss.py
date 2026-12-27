"""Criterio de promocao do retreino com data corrigida e avaliacao de limiares de veto."""
from datetime import date

from barsi.training.point_in_time import Sample, avaliar_limiares_veto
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
