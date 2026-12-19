"""PR 3: veto do DSS em modo sombra, payout em U invertido, ausencia explicita."""
from barsi.domain.dss_veto import evaluate_dss_veto
from barsi.domain.models import AcaoBarsi, Position
from barsi.domain.payout_scorer import (
    extract_position_features_detailed,
    payout_feature,
)


def _dss(score, loaded=True):
    return {"score": score, "label": "BAIXA" if score < 0.4 else "ALTA",
            "badge": "🔴", "is_loaded": loaded}


def test_veto_ativo_rebaixa_acumular():
    v = evaluate_dss_veto(AcaoBarsi.ACUMULAR, _dss(0.32), mode="active")
    assert v["would_veto"] and v["applied"]
    assert v["acao_final"] == AcaoBarsi.AGUARDAR


def test_modo_sombra_nao_altera_acao():
    v = evaluate_dss_veto(AcaoBarsi.ACUMULAR, _dss(0.32), mode="shadow")
    assert v["would_veto"] and not v["applied"]
    assert v["acao_final"] == AcaoBarsi.ACUMULAR


def test_dss_alto_nunca_promove():
    v = evaluate_dss_veto(AcaoBarsi.AGUARDAR, _dss(0.95), mode="active")
    assert not v["would_veto"] and not v["applied"]
    assert v["acao_final"] == AcaoBarsi.AGUARDAR


def test_modelo_nao_treinado_nao_veta():
    v = evaluate_dss_veto(AcaoBarsi.ACUMULAR, _dss(0.10, loaded=False), mode="active")
    assert not v["would_veto"]
    assert v["acao_final"] == AcaoBarsi.ACUMULAR


def test_faixa_de_alerta_so_avisa():
    v = evaluate_dss_veto(AcaoBarsi.ACUMULAR, _dss(0.50), mode="active")
    assert v["alert"] and not v["would_veto"]
    assert v["acao_final"] == AcaoBarsi.ACUMULAR


def test_payout_u_invertido_penaliza_acima_de_90():
    assert payout_feature(0.55) > payout_feature(0.95) > payout_feature(1.30)
    assert payout_feature(0.55) == 1.0


def test_feature_ausente_reduz_confianca():
    pos = Position(ticker="BBAS3", row_index=1, preco_atual=28.0, div_proj=2.8,
                   preco_teto=47.0, margem_seguranca=60.0)
    sem = extract_position_features_detailed(pos, extras={"perenidade": 0.95})
    com = extract_position_features_detailed(pos, extras={
        "perenidade": 0.95, "lucro_estimado": 5.0, "deb_ebitda": 1.2,
        "roe": 0.22, "anos_pagando": 10.0, "vol_anual": 0.25})
    assert sem["missing_features"] and sem["confidence"] < com["confidence"] == 1.0
    assert sem["features"][0] == 0.5  # payout ausente = neutro, nao otimo
