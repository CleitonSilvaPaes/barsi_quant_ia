"""Monitoramento automatizado da carteira: varre, registra e notifica.

Roda sob demanda (endpoint) ou agendado (systemd timer na TV Box).
Alertas novos sao gravados em thesis_alerts (dedupe por ticker+tipo
ativo) e, se houver notificador configurado, enviados ao investidor.
"""
from datetime import date
from typing import Any, Dict, List, Optional

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.domain.alertas import avaliar_alertas
from barsi.infra.logging import logger


class MonitoramentoService:
    def __init__(self, repo: BudgetRepository, notifier: Optional[Any] = None):
        self.repo = repo
        self.notifier = notifier

    def varrer(self, hoje: Optional[date] = None) -> Dict[str, Any]:
        hoje = hoje or date.today()
        posicoes = [{
            "ticker": p.ticker, "preco": p.preco_atual,
            "margem": p.margem_seguranca, "div_proj": p.div_proj,
            "qtd": p.qtd_antes,
        } for p in self.repo.load_positions()]
        proventos = [{
            "ticker": d["ticker"], "data": d["data_pagamento"],
            "valor": d["valor_total"],
        } for d in self.repo.list_dividends_received(limit=10000)]

        try:
            anunciados = self.repo.list_proventos_anunciados()
        except Exception:  # tabela ainda nao criada numa base antiga
            anunciados = []
        alertas = avaliar_alertas(posicoes, proventos, hoje,
                                  anunciados=anunciados)
        novos: List[Dict[str, Any]] = []
        for alerta in alertas:
            existentes = self.repo.list_thesis_alerts(
                ticker=alerta.ticker, active_only=True)
            if any(e["risk_type"] == alerta.tipo for e in existentes):
                continue
            self.repo.record_thesis_alert(
                ticker=alerta.ticker, risk_type=alerta.tipo,
                severity=alerta.severidade, headline=alerta.mensagem,
                snippet="", source="monitoramento")
            novos.append({"ticker": alerta.ticker, "tipo": alerta.tipo,
                          "severidade": alerta.severidade,
                          "mensagem": alerta.mensagem})
            logger.info("alerta_carteira", ticker=alerta.ticker, tipo=alerta.tipo)
        return {"alertas_ativos": len(alertas), "novos": novos,
                "data": hoje.isoformat()}
