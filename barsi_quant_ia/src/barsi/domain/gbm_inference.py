"""Inferencia do GBM do DSS em Python puro (sem sklearn na TV Box).

O treino exporta as arvores do HistGradientBoosting para JSON
(memory/dss_gbm.json); aqui so percorremos os nos. Features na mesma
ordem do treino point-in-time.
"""
import json
import math
import os
from typing import Any, Dict, List, Optional

FEATURES = ["payout", "dy", "divida", "roe", "perenidade", "anos_pagando",
            "tendencia", "regularidade", "preco_tendencia", "volatilidade",
            "sem_corte"]


class GbmDss:
    def __init__(self, path: str = "memory/dss_gbm.json"):
        self.path = path
        self.modelo: Optional[Dict[str, Any]] = None
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    self.modelo = json.load(f)
            except (OSError, ValueError):
                self.modelo = None

    @property
    def is_loaded(self) -> bool:
        return self.modelo is not None

    def predict_proba(self, features: List[float]) -> float:
        if not self.modelo:
            return 0.5
        raw = float(self.modelo["baseline_prediction"])
        for arvore in self.modelo["trees"]:
            no = 0
            nos = arvore["nodes"]
            while not nos[no].get("is_leaf"):
                n = nos[no]
                valor = features[int(n["feature_idx"])]
                # missing_go_to_left trata NaN; nossas features nunca sao NaN.
                no = int(n["left"] if valor <= float(n["threshold"]) else n["right"])
            raw += float(nos[no]["value"])
        if raw >= 0:
            return 1.0 / (1.0 + math.exp(-raw))
        ex = math.exp(raw)
        return ex / (1.0 + ex)
