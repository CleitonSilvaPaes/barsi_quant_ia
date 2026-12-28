"""Estudo 3.5: RNA na unha contra o GBM do DSS.

Prova o que importa antes do numero real: o backprop esta certo
(gradiente numerico), a rede aprende um padrao nao linear, a AUC
manual bate com a conta a mao e a trave de promocao nao afrouxa.
"""
from datetime import date, timedelta

import numpy as np
import pytest

from barsi.training.point_in_time import Sample
from barsi.training.rna_na_unha import (
    EnsembleRNA,
    RedeMLP,
    auc_mann_whitney,
    comparar_rna_gbm,
    criterio_promocao_rna,
)


def test_backprop_bate_com_gradiente_numerico():
    rng = np.random.default_rng(7)
    X = rng.normal(size=(9, 4))
    y = (rng.random(9) > 0.4).astype(float)
    rede = RedeMLP(4, n_ocultos=5, semente=3, prevalencia=0.6)
    _, gradientes = rede.perda_e_gradientes(X, y, l2=1e-3)
    eps = 1e-6
    for nome in ("W1", "b1", "W2", "b2"):
        param = getattr(rede, nome)
        for idx in np.ndindex(param.shape):
            original = param[idx]
            param[idx] = original + eps
            perda_mais, _ = rede.perda_e_gradientes(X, y, l2=1e-3)
            param[idx] = original - eps
            perda_menos, _ = rede.perda_e_gradientes(X, y, l2=1e-3)
            param[idx] = original
            numerico = (perda_mais - perda_menos) / (2 * eps)
            assert gradientes[nome][idx] == pytest.approx(numerico, abs=1e-6)


def test_rede_aprende_padrao_nao_linear_e_e_deterministica():
    # XOR suave: rotulo = sinais opostos. Regressao linear nao separa;
    # a camada oculta tanh precisa aprender a interacao.
    rng = np.random.default_rng(11)
    X = rng.normal(size=(400, 2))
    y = ((X[:, 0] > 0) != (X[:, 1] > 0)).astype(float)
    historicos = []
    for _ in range(2):
        rede = RedeMLP(2, n_ocultos=16, semente=42, prevalencia=float(y.mean()))
        historicos.append(rede.treinar(X, y, epocas=120, tamanho_lote=32))
        probs = rede.prever(X)
        acuracia = float(np.mean((probs >= 0.5) == (y == 1)))
        assert acuracia > 0.90
    assert historicos[0][-1] < historicos[0][0]
    assert historicos[0] == historicos[1]  # mesma semente, mesmo treino


def test_vies_de_saida_comeca_na_taxa_base():
    rede = RedeMLP(3, n_ocultos=4, semente=1, prevalencia=0.85)
    # Com pesos zerados, a saida e exatamente a prevalencia declarada.
    rede.W1[:] = 0.0
    rede.W2[:] = 0.0
    assert rede.prever(np.zeros((2, 3))) == pytest.approx([0.85, 0.85])


def test_auc_manual_conta_conferida_a_mao():
    # Positivos com scores 0,9 e 0,4; negativos 0,8 e 0,1:
    # pares: 0,9 vence 2; 0,4 vence 1 -> 3/4.
    assert auc_mann_whitney([0.9, 0.4, 0.8, 0.1], [1, 1, 0, 0]) == 0.75
    # Empate conta meio.
    assert auc_mann_whitney([0.5, 0.5], [1, 0]) == 0.5
    assert auc_mann_whitney([0.9, 0.1], [1, 0]) == 1.0


def _res(acc, auc):
    return {"accuracy": acc, "auc": auc}


def test_criterio_rna_exige_tudo_e_empate_nao_promove():
    gbm = _res(0.8431, 0.8085)
    boa = criterio_promocao_rna(_res(0.8550, 0.8100), gbm, 0.8489)
    assert boa["promover_para_shadow"] is True
    # Empata com o baseline: nao bate (estrito).
    assert criterio_promocao_rna(
        _res(0.8489, 0.8200), gbm, 0.8489)["promover_para_shadow"] is False
    # Bate o baseline mas sem margem de 0,3 p.p. sobre o GBM.
    assert criterio_promocao_rna(
        _res(0.8450, 0.8200), _res(0.8431, 0.8085),
        0.8400)["promover_para_shadow"] is False
    # Acuracia alta com AUC abaixo do piso nao promove.
    assert criterio_promocao_rna(
        _res(0.8600, 0.6900), gbm, 0.8489)["promover_para_shadow"] is False
    # AUC pior que o GBM alem da tolerancia nao promove.
    assert criterio_promocao_rna(
        _res(0.8600, 0.8000), gbm, 0.8489)["promover_para_shadow"] is False


def _amostras_sinteticas(n=600):
    rng = np.random.default_rng(5)
    amostras = []
    inicio = date(2015, 1, 1)
    for i in range(n):
        sinal = rng.normal()
        features = [float(min(max(0.5 + 0.2 * sinal + rng.normal(0, 0.05), 0), 1))]
        features += [float(rng.random()) for _ in range(10)]
        label = 1 if sinal + rng.normal(0, 0.7) > -0.8 else 0
        amostras.append(Sample(
            ticker="TEST3", as_of=inicio + timedelta(days=30 * (i // 10)),
            features=features, label=label, missing=[]))
    return amostras


def test_comparacao_usa_mesmas_janelas_e_baseline_ao_lado():
    resultado = comparar_rna_gbm(_amostras_sinteticas(), n_janelas=4)
    assert resultado["janelas"] == 4
    assert resultado["amostras"] == 600
    assert len(resultado["por_janela"]) == 4
    for janela in resultado["por_janela"]:
        assert janela["rna"]["amostras_teste"] == janela["gbm"]["amostras_teste"]
        assert 0.0 <= janela["baseline_accuracy"] <= 1.0
    assert resultado["rna"]["auc"] > 0.6  # aprendeu o sinal sintetico
    assert "promover_para_shadow" in resultado["criterio"]
    assert resultado["arquitetura"]["ocultos_tanh"] == 16


def test_ensemble_padroniza_com_o_treino():
    X = [[0.0] * 11, [1.0] * 11, [0.2] * 11, [0.8] * 11] * 10
    y = [0, 1, 0, 1] * 10
    ensemble = EnsembleRNA(sementes=(42,), epocas=5).fit(X, y)
    assert ensemble._media == pytest.approx([0.5] * 11)
    probs = ensemble.prever([[0.9] * 11, [0.1] * 11])
    assert probs[0] > probs[1]
