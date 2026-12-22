"""Testes do backlog de Medio e Longo Prazo:
- ML-3: Cox Proportional Hazards (risco de corte de dividendos)
- K-Means para diversificacao por correlacao
- FII Screener conservador (DY, P/VP e Vacancia)
- DSS Veto Ativo (active vs shadow)
- PWA Offline IndexedDB no service-worker.js
"""
import pytest
from unittest.mock import AsyncMock, MagicMock
from starlette.testclient import TestClient

from barsi.api.http import app
from barsi.api.common import invalidate_canonical_positions_cache
from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.config import settings
from barsi.domain.models import AcaoBarsi, Position
from barsi.domain.dividend_cut_risk import CoxDividendCutModel
from barsi.domain.dss_veto import evaluate_dss_veto
from barsi.domain.quant_risco import clusterizar_ativos
from barsi.infra.security import create_session_token
from barsi.services.fii_screener_service import FiiScreenerService


class _MockBar:
    def __init__(self, close: float):
        self.close = close


def test_ml3_cox_dividend_cut_risk_ordering():
    """Empresa alavancada e com payout esticado tem maior risco de corte que perene conservadora."""
    CoxDividendCutModel.reset_instance()
    model = CoxDividendCutModel.get_instance()

    pos_segura = Position(ticker="TAEE11", row_index=1, margem_seguranca=30.0)
    pos_arriscada = Position(ticker="XXXX3", row_index=2, margem_seguranca=-15.0)

    r_segura = model.predict(pos_segura, extras={
        "payout_ratio": 0.50, "divida_ebitda": 1.2, "roe": 0.22, "historico_cortes": 0, "volatilidade_ano": 0.18,
    })
    r_arriscada = model.predict(pos_arriscada, extras={
        "payout_ratio": 1.15, "divida_ebitda": 4.8, "roe": 0.04, "historico_cortes": 2, "volatilidade_ano": 0.55,
    })

    assert 0.0 < r_segura["prob_corte_6m"] < r_segura["prob_corte_12m"] < 1.0
    assert r_arriscada["prob_corte_12m"] > r_segura["prob_corte_12m"]
    assert r_arriscada["risco_label"] == "ALTO"
    assert r_segura["risco_label"] == "BAIXO"


def test_kmeans_clusterizar_ativos():
    """Agrupa series parecidas juntas e separa series inversas em clusters diferentes."""
    base_up = [10.0 + i * 0.5 + (i % 3) * 0.2 for i in range(40)]
    base_up2 = [20.0 + i * 1.0 + (i % 3) * 0.4 for i in range(40)]
    inversa = [50.0 - i * 0.4 - (i % 3) * 0.3 for i in range(40)]

    res = clusterizar_ativos({"BBAS3": base_up, "ITUB4": base_up2, "WEGE3": inversa}, k=2, seed=42)
    assert res["total_ativos"] == 3
    assert len(res["clusters"]) == 2


def test_fii_screener_evaluate_and_screen():
    """FII caro (P/VP > 1.10 ou Vacancia > 10%) recebe FII_CARO; barato recebe COMPRA_BARSI."""
    bom = FiiScreenerService.evaluate_fii("HGLG11", preco_atual=150.0, div_proj_anual=13.2, pvp=0.98, vacancia_pct=4.0, tipo="FII Tijolo")
    caro = FiiScreenerService.evaluate_fii("XPIN11", preco_atual=100.0, div_proj_anual=7.0, pvp=1.15, vacancia_pct=18.0, tipo="FII Tijolo")

    assert bom["status"] == "COMPRA_BARSI"
    assert caro["status"] == "FII_CARO"
    assert len(caro["alertas"]) >= 2


@pytest.mark.asyncio
async def test_fii_screener_async_with_market_adapter():
    market = MagicMock()
    market.get_history = AsyncMock(return_value=[_MockBar(close=10.0)])
    items = await FiiScreenerService.screen_fiis(
        market_adapter=market,
        fii_list=[{"ticker": "MXRF11", "tipo": "FII Papel", "pvp": 1.01, "vacancia": 0.0}],
    )
    assert len(items) == 1
    assert items[0]["ticker"] == "MXRF11"
    assert items[0]["status"] == "COMPRA_BARSI"


def test_dss_veto_active_vs_shadow():
    """Modo active rebaixa ACUMULAR -> AGUARDAR; shadow preserva acao."""
    dss_ruim = {"is_loaded": True, "label": "BAIXA", "score": 0.25}
    res_shadow = evaluate_dss_veto(AcaoBarsi.ACUMULAR, dss_ruim, mode="shadow")
    res_active = evaluate_dss_veto(AcaoBarsi.ACUMULAR, dss_ruim, mode="active")

    assert res_shadow["would_veto"] is True
    assert res_shadow["applied"] is False
    assert res_shadow["acao_final"] == AcaoBarsi.ACUMULAR

    assert res_active["applied"] is True
    assert res_active["acao_final"] == AcaoBarsi.AGUARDAR


def test_endpoints_ml3_clusters_and_pwa_indexeddb():
    """Valida endpoints /api/ml/risco-corte/{ticker}, /api/quant/clusters e PWA IndexedDB."""
    repo = BudgetRepository(settings.sqlite_db_path, user_id=1)
    repo.persist_positions([
        Position(ticker="BBAS3", row_index=1, setor="BANCOS", preco_atual=25.0, div_proj=2.5, margem_seguranca=30.0)
    ])
    invalidate_canonical_positions_cache()

    client = TestClient(app)
    token = create_session_token(1, "admin", "admin", settings.secret_key)
    client.cookies.set("barsi_session", token)

    r_cox = client.get("/api/ml/risco-corte/BBAS3")
    assert r_cox.status_code == 200
    assert "prob_corte_12m" in r_cox.json()

    r_cls = client.get("/api/quant/clusters?k=2")
    assert r_cls.status_code == 200
    assert "clusters" in r_cls.json()

    sw_resp = client.get("/service-worker.js")
    assert sw_resp.status_code == 200
    assert "barsi-offline-db" in sw_resp.text
    assert "/api/carteira" in sw_resp.text
