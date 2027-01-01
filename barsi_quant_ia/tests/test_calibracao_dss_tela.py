"""Calibracao do DSS: a tela le o score como a curva walk-forward mede.

Score alto e "sem sinal de corte", nao certeza: os numeros do estudo
(docs/estudo-calibracao-dss.md) ficam ao lado do score em Quant,
Insights e Carteira, sem mudar limiar de veto nem modelo.
"""
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "barsi"


def _ler(rel):
    return (SRC / rel).read_text(encoding="utf-8")


def test_texto_calibrado_nas_tres_telas():
    for rel in ("api/templates/quant.html",
                "api/templates/insights.html",
                "api/templates/carteira.html"):
        texto = _ler(rel)
        assert "sem sinal de corte" in texto, rel
        assert "não certeza" in texto, rel
        # Frequencias reais da curva, nao o score literal.
        assert "79,4%" in texto and "84,0%" in texto, rel
        assert "96,9%" in texto and "114 cortes em 3.686" in texto, rel
        assert "48,0%" in texto, rel
    # O modal nao chama mais o score de probabilidade de proventos seguros.
    assert "Probabilidade de Proventos Seguros" not in _ler(
        "api/templates/insights.html")


def test_script_versionado_e_cache_novo():
    assert "insights.js?v=1" in _ler("api/templates/insights.html")
    assert "carteira.js?v=1" in _ler("api/templates/carteira.html")
    assert "barsi-pwa-v1.22" in _ler("api/static/service-worker.js")


def test_status_do_modelo_diz_gbm_quando_gbm():
    for rel in ("api/static/js/insights.js", "api/static/js/carteira.js"):
        js = _ler(rel)
        assert "gbm_walk_forward" in js and "GBM walk-forward" in js, rel
    assert "sem sinal de corte" in _ler("api/static/js/insights.js")


def test_veto_mantido_em_040():
    from barsi.domain.dss_veto import ALERT_THRESHOLD, VETO_THRESHOLD

    assert VETO_THRESHOLD == 0.40
    assert ALERT_THRESHOLD == 0.60
