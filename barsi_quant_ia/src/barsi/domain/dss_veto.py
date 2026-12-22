"""Veto do DSS sobre a acao sugerida (PR 3 da auditoria).

Principio: o DSS ainda nao e um modelo validado, entao ele ganha poder
de VETO, nao de promocao:
- Pode rebaixar ACUMULAR -> AGUARDAR se a sustentabilidade estiver baixa.
- Nunca promove AGUARDAR -> ACUMULAR. Quem promove e a regra Barsi.
- Modelo nao treinado / sem score nao veta nada.

Modos (env BARSI_DSS_VETO_MODE):
- "shadow" (padrao): calcula e registra o que teria mudado, sem alterar
  a acao exibida. Serve para calibrar limiares com o portfolio real.
- "active": o veto vale na acao exibida, com motivo explicito.
- "off": desliga ate o registro.
"""
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from barsi.domain.models import AcaoBarsi

VETO_THRESHOLD = 0.40   # sustentabilidade abaixo disso veta
ALERT_THRESHOLD = 0.60  # entre veto e alerta: so avisa no texto
MODEL_MAX_AGE_DAYS = 30 # modelo com mais de 30 dias gera alerta de recalibracao


def veto_mode() -> str:
    mode = os.environ.get("BARSI_DSS_VETO_MODE", "").strip().lower()
    if not mode:
        # systemd nao exporta o .env: le direto do arquivo do projeto.
        try:
            with open(".env", encoding="utf-8") as f:
                for linha in f:
                    if linha.startswith("BARSI_DSS_VETO_MODE="):
                        mode = linha.split("=", 1)[1].strip().strip('"').lower()
        except OSError:
            pass
    return mode if mode in ("shadow", "active", "off") else "shadow"


def evaluate_dss_veto(
    acao: AcaoBarsi,
    dss: Optional[Dict[str, Any]],
    mode: Optional[str] = None,
    expected_dataset_hash: Optional[str] = None,
) -> Dict[str, Any]:
    """Decide o efeito do DSS sobre a acao. Funcao pura, sem efeitos colaterais."""
    mode = mode or veto_mode()
    result: Dict[str, Any] = {
        "mode": mode,
        "acao_original": acao,
        "acao_final": acao,
        "would_veto": False,
        "applied": False,
        "alert": False,
        "stale_model": False,
        "hash_mismatch": False,
        "reason": "",
    }
    if mode == "off" or not dss:
        return result
    # Sem modelo treinado nao ha veto: score neutro nao e evidencia.
    if dss.get("is_loaded") is False or dss.get("label") == "NÃO TREINADO":
        return result

    # Validação de integridade/idade dos metadados do modelo (dataset_hash e trained_at > 30 dias)
    if expected_dataset_hash and dss.get("dataset_hash") and dss.get("dataset_hash") != expected_dataset_hash:
        result["hash_mismatch"] = True
        result["alert"] = True

    trained_at_raw = dss.get("trained_at")
    if isinstance(trained_at_raw, str) and trained_at_raw.strip():
        try:
            dt_trained = datetime.fromisoformat(trained_at_raw.replace("Z", "+00:00"))
            if dt_trained.tzinfo is None:
                dt_trained = dt_trained.replace(tzinfo=timezone.utc)
            age_days = (datetime.now(timezone.utc) - dt_trained).total_seconds() / 86400.0
            if age_days > MODEL_MAX_AGE_DAYS:
                result["stale_model"] = True
                result["alert"] = True
        except ValueError:
            pass

    score = float(dss.get("score", 0.5))
    if score < VETO_THRESHOLD:
        result["alert"] = True
        if acao == AcaoBarsi.ACUMULAR:
            result["would_veto"] = True
            result["reason"] = (
                f"sustentabilidade do dividendo baixa ({score:.0%} < {VETO_THRESHOLD:.0%})"
            )
            if mode == "active":
                result["applied"] = True
                result["acao_final"] = AcaoBarsi.AGUARDAR
    elif score < ALERT_THRESHOLD:
        result["alert"] = True
        result["reason"] = f"sustentabilidade do dividendo moderada ({score:.0%})"
    elif result["stale_model"]:
        result["reason"] = f"modelo DSS com mais de {MODEL_MAX_AGE_DAYS} dias sem retreino"
    elif result["hash_mismatch"]:
        result["reason"] = "dataset_hash do modelo DSS diverge do baseline esperado"
    return result
