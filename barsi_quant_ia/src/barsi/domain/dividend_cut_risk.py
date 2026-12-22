"""ML-3: Modelo Cox Proportional Hazards para Risco de Corte de Dividendos.

Modelo parametrico ultraleve (< 2 KB de coeficientes, zero dependencia de sklearn/lifelines
em runtime na TV Box) que estima a probabilidade de uma empresa reduzir ou suspender
proventos nos proximos 6 e 12 meses:

    h(t | x) = h0(t) * exp(beta^T * x_norm)
    P(corte <= t | x) = 1 - S0(t)^exp(eta)
"""
from __future__ import annotations

import json
import math
import os
from typing import Any, Dict, Optional

from barsi.domain.models import Position

COX_FEATURES = [
    "payout_ratio",          # > 0.90 aumenta risco (especialmente em acoes)
    "divida_ebitda",         # alavancagem elevada pressiona caixa
    "roe",                   # rentabilidade protege dividendo (coeficiente negativo)
    "historico_cortes",      # contagem ou flag de cortes recentes
    "margem_seguranca",      # margem Barsi negativa indica preco esticado / yield comprimido
    "volatilidade_ano",      # maior vol de preco reflete estresse operacional
]

# Baseline calibrado na metodologia Barsi B.E.S.T.
DEFAULT_COX_COEFFS: Dict[str, Any] = {
    "s0_6m": 0.96,
    "s0_12m": 0.92,
    "means": {
        "payout_ratio": 0.55,
        "divida_ebitda": 1.80,
        "roe": 0.16,
        "historico_cortes": 0.0,
        "margem_seguranca": 15.0,
        "volatilidade_ano": 0.25,
    },
    "stds": {
        "payout_ratio": 0.25,
        "divida_ebitda": 1.20,
        "roe": 0.08,
        "historico_cortes": 1.0,
        "margem_seguranca": 20.0,
        "volatilidade_ano": 0.12,
    },
    # Betas positivos aumentam o hazard (risco de corte); negativos protegem
    "betas": {
        "payout_ratio": 0.45,
        "divida_ebitda": 0.55,
        "roe": -0.50,
        "historico_cortes": 0.70,
        "margem_seguranca": -0.25,
        "volatilidade_ano": 0.35,
    },
}


class CoxDividendCutModel:
    """Inferencia leve Cox Proportional Hazards para risco de corte de dividendos."""

    _instance: Optional["CoxDividendCutModel"] = None

    def __init__(self, weights_path: Optional[str] = None):
        self.weights_path = weights_path or self._default_path()
        self.coeffs = dict(DEFAULT_COX_COEFFS)
        self.is_loaded = False
        self._load()

    @staticmethod
    def _default_path() -> str:
        from barsi.config import settings
        mem_dir = getattr(settings, "memory_dir", None) or os.path.dirname(settings.sqlite_db_path) or "memory"
        return os.path.join(mem_dir, "cox_cut_weights.json")

    @classmethod
    def get_instance(cls, weights_path: Optional[str] = None) -> "CoxDividendCutModel":
        if cls._instance is None or (weights_path and cls._instance.weights_path != weights_path):
            cls._instance = cls(weights_path=weights_path)
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    def _load(self) -> None:
        if self.weights_path and os.path.exists(self.weights_path):
            try:
                with open(self.weights_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if "betas" in data and "s0_6m" in data and "s0_12m" in data:
                    self.coeffs = data
                    self.is_loaded = True
            except Exception:
                self.is_loaded = False

    def predict(self, pos: Position, extras: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Estima risco de corte de dividendos em 6m e 12m com explicabilidade."""
        ex = extras or {}
        raw = {
            "payout_ratio": float(ex.get("payout_ratio", 0.55) or 0.55),
            "divida_ebitda": float(ex.get("divida_ebitda", 1.80) or 1.80),
            "roe": float(ex.get("roe", 0.16) or 0.16),
            "historico_cortes": float(ex.get("historico_cortes", 0.0) or 0.0),
            "margem_seguranca": float(getattr(pos, "margem_seguranca", 0.0) or 0.0),
            "volatilidade_ano": float(ex.get("volatilidade_ano", 0.25) or 0.25),
        }

        means = self.coeffs["means"]
        stds = self.coeffs["stds"]
        betas = self.coeffs["betas"]

        eta = 0.0
        contribs: Dict[str, float] = {}
        for feat in COX_FEATURES:
            std = max(float(stds.get(feat, 1.0)), 1e-6)
            z = (raw[feat] - float(means.get(feat, 0.0))) / std
            c = float(betas.get(feat, 0.0)) * z
            contribs[feat] = round(c, 4)
            eta += c

        # Clamp para estabilidade numerica em exp()
        eta_clamped = max(-6.0, min(6.0, eta))
        hr = math.exp(eta_clamped)

        s0_6m = float(self.coeffs.get("s0_6m", 0.96))
        s0_12m = float(self.coeffs.get("s0_12m", 0.92))
        prob_6m = 1.0 - (s0_6m ** hr)
        prob_12m = 1.0 - (s0_12m ** hr)

        if prob_12m >= 0.25:
            label, badge = "ALTO", "🔴"
        elif prob_12m >= 0.12:
            label, badge = "MODERADO", "🟡"
        else:
            label, badge = "BAIXO", "🟢"

        return {
            "ticker": pos.ticker,
            "hazard_ratio": round(hr, 3),
            "prob_corte_6m": round(prob_6m, 4),
            "prob_corte_12m": round(prob_12m, 4),
            "risco_label": label,
            "badge": badge,
            "features": raw,
            "contributions": contribs,
            "is_loaded": self.is_loaded,
        }
