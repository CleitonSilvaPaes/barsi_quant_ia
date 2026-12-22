"""Modelos puros de domínio do Sistema Previdenciário Barsi."""
from pydantic import BaseModel, Field
from typing import Optional, List, Dict
from datetime import datetime, timezone
from enum import Enum

class AcaoBarsi(str, Enum):
    ACUMULAR = "ACUMULAR"
    AGUARDAR = "AGUARDAR"
    MANTER = "MANTER"

class Categoria(str, Enum):
    SALARIO = "Salário / Renda Principal"
    PROVENTOS = "Proventos B3"
    RENDIMENTO_CONTA = "Rendimento Conta"
    APORTE = "Aporte Ações/FIIs"
    FATURA = "Fatura Cartão Nubank"
    ENCARGOS = "Encargos Cartão"
    TRIBUTO = "Tributos & Taxas"
    MORADIA = "Compromisso Familiar / Moradia"
    AILOS = "Cooperativa Ailos"
    RDB = "Reserva / RDB"
    VARIAVEL = "Despesas Variáveis"
    TRANSF_FAMILIAR = "Transferência Familiar"
    OUTROS = "Outros"

class Position(BaseModel):
    ticker: str
    row_index: int
    empresa: str = ""
    setor: str = ""
    qtd_antes: int = 0
    qtd_aporte: int = 0
    qtd_total: int = 0
    preco_atual: float = 0.0
    div_proj: float = 0.0
    preco_teto: float = 0.0
    margem_seguranca: float = 0.0
    dy: float = 0.0
    valor_total: float = 0.0
    total_aporte: float = 0.0
    status_barsi: AcaoBarsi = AcaoBarsi.AGUARDAR
    feedback_usuario: str = ""
    insight_atual: str = ""
    teto_manual: bool = False
    custo_medio: float = 0.0

    @property
    def yield_on_cost(self) -> float:
        if self.custo_medio and self.custo_medio > 0 and self.div_proj and self.div_proj > 0:
            return round((self.div_proj / self.custo_medio) * 100.0, 2)
        return 0.0

class DividendReceived(BaseModel):
    id: Optional[int] = None
    ticker: str
    data_pagamento: str  # YYYY-MM-DD
    mes_ano: str         # YYYY-MM
    valor_total: float
    valor_por_cota: float = 0.0
    quantidade: int = 0
    tipo: str = "DIVIDENDO"  # DIVIDENDO | JCP | RENDIMENTO
    fonte: str = "manual"    # manual | ofx | b3


class SimuladorOrder(BaseModel):
    rank: int
    ticker: str
    empresa: str
    setor: str
    cotacao: float
    preco_teto: float
    margem_seg: float
    alocacao_meta_pct: float
    orcamento_teorico: float
    qtd_fracionaria: int
    gasto_efetivo: float
    troco: float
    provento_anual_adic: float
    yield_compra_pct: float
    status_ordem: str

class MarketQuote(BaseModel):
    ticker: str
    price: float
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source: str = "unknown"

class NewsSummary(BaseModel):
    ticker: str
    headlines: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source: str = "rss"

class InsightResult(BaseModel):
    ticker: str
    insight: str
    acao_sugerida: AcaoBarsi
    provider: str
    model: str = "none"
    latency_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    fallback_used: bool = False

class RunSummary(BaseModel):
    run_id: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    tickers_analyzed: int = 0
    positions_updated: int = 0
    actions_recommended: Dict[str, int] = Field(default_factory=dict)
    duration_ms: int = 0
    memory_peak_mb: float = 0.0
    errors: List[str] = Field(default_factory=list)

