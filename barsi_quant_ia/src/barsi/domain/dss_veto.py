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
from typing import Any, Dict, Optional

from barsi.domain.models import AcaoBarsi

VETO_THRESHOLD = 0.40   # sustentabilidade abaixo disso veta
ALERT_THRESHOLD = 0.60  # entre veto e alerta: so avisa no texto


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
        "reason": "",
    }
    if mode == "off" or not dss:
        return result
    # Sem modelo treinado nao ha veto: score neutro nao e evidencia.
    if dss.get("is_loaded") is False or dss.get("label") == "NÃO TREINADO":
        return result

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
    return result
