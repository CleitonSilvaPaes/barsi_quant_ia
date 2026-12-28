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
        feedback = self._registrar_feedback_dss(hoje)
        # Carimbo de sucesso para o card de saude da caixa; registro
        # nunca derruba a varredura que ja concluiu.
        try:
            from barsi.services.saude_caixa import registrar_scan_alertas
            registrar_scan_alertas(self.repo.db_path,
                                   alertas_ativos=len(alertas),
                                   novos=len(novos))
        except Exception as exc:
            logger.warning("scan_alertas_registro_erro", error=str(exc))
        return {"alertas_ativos": len(alertas), "novos": novos,
                "data": hoje.isoformat(), "dss_feedback": feedback}

    def _registrar_feedback_dss(self, hoje: date) -> Dict[str, Any]:
        """Registra a previsao DSS do dia por posicao e confere desfechos.

        Mesmo caminho de score da tela de insights (GBM em producao com
        extras reais do historico local). Falha aqui nao derruba o scan
        de alertas: feedback e registro, nao decisao.
        """
        registradas = 0
        try:
            from barsi.config import settings
            from barsi.domain.dss_features import carregar_extras
            from barsi.domain.dss_feedback import decisao_do_score
            from barsi.domain.quant_ai import DividendSustainabilityScorer
            scorer = DividendSustainabilityScorer.get()
            for posicao in self.repo.load_positions():
                if not posicao.div_proj or posicao.div_proj <= 0:
                    continue
                extras = carregar_extras(settings.sqlite_db_path,
                                         posicao.ticker)
                dss = scorer.score(posicao, extras=extras)
                if dss.get("is_loaded") is False:
                    continue
                score = float(dss.get("score", 0.5))
                base = self.repo.base_proventos_12m_detalhe(
                    posicao.ticker, hoje.isoformat())
                entrou = self.repo.registrar_previsao_dss(
                    data=hoje.isoformat(), ticker=posicao.ticker,
                    score=score, decisao=decisao_do_score(score),
                    modelo_versao=str(dss.get("model_version")
                                      or "desconhecido"),
                    features={"label": dss.get("label"),
                              "features_reais": dss.get("features_reais")},
                    base_12m_por_cota=base["valor"],
                    base_fonte=base["fonte"])
                registradas += 1 if entrou else 0
            # Previsao antiga com base zero fecha com provento oficial
            # point-in-time (fonte declarada), antes de conferir.
            bases_fechadas = self.repo.preencher_bases_dss_sem_base()
            conferidas = self.repo.conferir_desfechos_dss(
                hoje.isoformat())
        except Exception as exc:  # registro nao pode derrubar o scan
            logger.warning("dss_feedback_erro", error=str(exc))
            return {"registradas": registradas, "conferidas": 0,
                    "erro": str(exc)}
        return {"registradas": registradas, "conferidas": conferidas,
                "bases_fechadas": bases_fechadas}
