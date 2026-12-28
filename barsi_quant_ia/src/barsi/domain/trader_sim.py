"""Domínio puro do Simulador de Treino de Trader (estilo MetaTrader 5).

Sem I/O de rede ou banco de dados. Gera candles sintéticos realistas,
calcula EMAs, sintetiza Book de Ofertas (DOM) e Times & Trades, e simula
matching de ordens (Market, Limit, Stop) com SL/TP, taxas B3 e estatísticas.
"""

from __future__ import annotations

import math
import random
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

TAXA_B3_PCT = 0.0003  # 0,03% de emolumentos/liquidação por ponta
# Margem do treino: sem alavancagem. A exposição (|qtd| x preço) não pode
# passar do patrimônio líquido, e a posição é liquidada quando o patrimônio
# cai a 20% da exposição (margem de manutenção), como numa corretora.
MARGEM_MANUTENCAO_PCT = 0.20

# Imposto simulado da Etapa 1 do robô ML (registro com contexto). O imposto
# NÃO é descontado do saldo da sessão (no real ele é pago depois, via DARF);
# ele entra no resultado líquido final do registro e do painel.
# Day trade: 20% sem isenção. Operação comum em ações: 15% com isenção se as
# vendas do mês ficarem até R$ 20 mil. FII: 20% sem isenção.
ALIQUOTA_DAY_TRADE = 0.20
ALIQUOTA_COMUM = 0.15
ALIQUOTA_FII = 0.20
ISENCAO_VENDAS_MES = 20000.0

# Etiquetas fechadas de motivo declarado antes de entrar (dataset do operador).
MOTIVOS_ENTRADA = (
    "leitura_book",
    "rompimento",
    "suporte_resistencia",
    "tendencia_ema",
    "provento_proximo",
    "preco_teto",
    "estudo_curso",
    "outro",
    "sem_motivo_declarado",
)


def normalizar_motivo(motivo: Optional[str]) -> str:
    m = (motivo or "").strip().lower()
    return m if m in MOTIVOS_ENTRADA else "sem_motivo_declarado"


# Camada 0 de risco (regras determinísticas antes de qualquer modelo):
# modo avaliado exige stop declarado, limita o risco planejado por
# operação a um percentual fixo do capital da sessão (quantidade máxima
# = risco em R$ / distância ao stop) e bloqueia novas aberturas quando
# a perda da sessão atinge o limite. Fechar/reduzir é sempre permitido.
# Modo livre é declarado e não aplica as recusas (margem continua valendo).
RISCO_POR_OPERACAO_PADRAO_PCT = 1.0
LIMITE_PERDA_SESSAO_PADRAO_PCT = 3.0
MODOS_RISCO = ("avaliado", "livre")


def normalizar_config_risco(
    modo_risco: Optional[str] = None,
    risco_por_operacao_pct: Optional[float] = None,
    limite_perda_sessao_pct: Optional[float] = None,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Config da Camada 0 com tetos duros; sessão antiga sem config = livre legado."""
    cfg = dict(config or {})
    modo = str(modo_risco or cfg.get("modo_risco") or "livre").strip().lower()
    if modo not in MODOS_RISCO:
        modo = "livre"
    risco = risco_por_operacao_pct
    if risco is None:
        risco = cfg.get("risco_por_operacao_pct", RISCO_POR_OPERACAO_PADRAO_PCT)
    limite = limite_perda_sessao_pct
    if limite is None:
        limite = cfg.get("limite_perda_sessao_pct", LIMITE_PERDA_SESSAO_PADRAO_PCT)
    return {
        "modo_risco": modo,
        "risco_por_operacao_pct": round(max(0.1, min(float(risco), 5.0)), 4),
        "limite_perda_sessao_pct": round(max(0.5, min(float(limite), 20.0)), 4),
        "legado_sem_config": not cfg and modo_risco is None,
    }


class RecusaRiscoCamada0(ValueError):
    """Recusa determinística da Camada 0, com a decisão para o registro."""

    def __init__(self, decisao: Dict[str, Any]):
        self.decisao = decisao
        super().__init__(str(decisao.get("mensagem") or "Operação recusada pela Camada 0 de risco."))


def _patrimonio_referencia(estado: Dict[str, Any], preco: float) -> float:
    pos = estado.get("posicao") or {}
    qtd = int(pos.get("quantidade", 0) or 0)
    pm = float(pos.get("preco_medio", 0.0) or 0.0)
    pnl = (float(preco) - pm) * qtd if qtd > 0 else (pm - float(preco)) * abs(qtd) if qtd < 0 else 0.0
    return round(float(estado.get("saldo_atual", 0.0)) + pnl, 2)


def resumo_camada0(estado: Dict[str, Any], preco_referencia: float) -> Dict[str, Any]:
    """Declaração da Camada 0 da sessão para a tela (web e app, mesma fonte)."""
    cfg = normalizar_config_risco(config=estado.get("config_risco"))
    capital = round(float(estado.get("saldo_inicial", 0.0) or 0.0), 2)
    limite_valor = round(capital * cfg["limite_perda_sessao_pct"] / 100.0, 2)
    patrimonio = _patrimonio_referencia(estado, preco_referencia)
    perda = round(max(0.0, capital - patrimonio), 2)
    bloqueado = cfg["modo_risco"] == "avaliado" and limite_valor > 0 and perda >= limite_valor - 1e-9
    if cfg["modo_risco"] == "avaliado":
        regra = (
            "Camada 0 (avaliado): stop obrigatório para abrir/aumentar; risco planejado "
            f"máximo de {cfg['risco_por_operacao_pct']:g}% do capital da sessão por operacao "
            "(quantidade máxima = risco em R$ / distância ao stop); novas aberturas "
            f"bloqueadas ao atingir perda de {cfg['limite_perda_sessao_pct']:g}% do capital "
            "da sessão. Fechar ou reduzir é sempre permitido."
        )
    else:
        regra = (
            "Camada 0 (livre declarado): sem stop obrigatório e sem limite de risco/perda "
            "da sessão; margem sem alavancagem e liquidação continuam valendo."
            + (" Sessão antiga sem config de risco." if cfg["legado_sem_config"] else "")
        )
    return {
        **cfg,
        "capital_sessao": capital,
        "risco_maximo_valor": round(capital * cfg["risco_por_operacao_pct"] / 100.0, 2),
        "limite_perda_valor": limite_valor,
        "patrimonio_referencia": patrimonio,
        "perda_sessao_atual": perda,
        "perda_restante_ate_limite": round(max(0.0, limite_valor - perda), 2),
        "novas_aberturas_bloqueadas": bloqueado,
        "regra": regra,
    }


def avaliar_camada0(
    estado: Dict[str, Any],
    lado: str,
    quantidade: int,
    preco_referencia: float,
    stop_loss: Optional[float] = None,
    tipo: str = "MARKET",
) -> Dict[str, Any]:
    """Decisão da Camada 0 para uma ordem, sem executar nada."""
    lado_up = str(lado or "").strip().upper()
    qtd_exec = int(quantidade)
    preco = float(preco_referencia)
    pos = estado.get("posicao") or {}
    qtd_atual = int(pos.get("quantidade", 0) or 0)
    signed = qtd_exec if lado_up == "BUY" else -qtd_exec
    projetada = qtd_atual + signed
    if qtd_atual == 0:
        acao = "abertura"
    elif (qtd_atual > 0) == (signed > 0):
        acao = "aumento"
    elif projetada == 0 or (projetada > 0) == (qtd_atual > 0):
        acao = "fechamento"
    else:
        acao = "reversao"
    resumo = resumo_camada0(estado, preco)
    # Stop efetivo: no aumento vale o stop já declarado da posição; em
    # abertura/reversão o stop precisa vir nesta ordem (o antigo era da
    # mão contrária).
    stop_efetivo = stop_loss
    if stop_efetivo is None and acao == "aumento":
        stop_efetivo = pos.get("stop_loss")
    distancia = (
        round(abs(preco - float(stop_efetivo)), 4)
        if stop_efetivo is not None and float(stop_efetivo) > 0 else None
    )
    risco_planejado = (
        round(abs(projetada) * distancia, 2)
        if distancia is not None and acao != "fechamento" else None
    )
    quantidade_maxima = (
        int(resumo["risco_maximo_valor"] // distancia)
        if distancia and distancia > 0 else None
    )
    decisao: Dict[str, Any] = {
        "camada0": True,
        "modo_risco": resumo["modo_risco"],
        "acao": acao,
        "lado": lado_up,
        "tipo": str(tipo or "MARKET").strip().upper(),
        "quantidade_solicitada": qtd_exec,
        "quantidade_projetada": projetada,
        "preco_referencia": round(preco, 4),
        "stop_loss": float(stop_efetivo) if stop_efetivo is not None else None,
        "distancia_stop": distancia,
        "capital_sessao": resumo["capital_sessao"],
        "risco_por_operacao_pct": resumo["risco_por_operacao_pct"],
        "risco_maximo_valor": resumo["risco_maximo_valor"],
        "risco_planejado": risco_planejado,
        "risco_pct_capital": (
            round(risco_planejado / resumo["capital_sessao"] * 100.0, 4)
            if risco_planejado is not None and resumo["capital_sessao"] > 0 else None
        ),
        "quantidade_maxima_por_risco": quantidade_maxima,
        "limite_perda_sessao_pct": resumo["limite_perda_sessao_pct"],
        "limite_perda_valor": resumo["limite_perda_valor"],
        "perda_sessao_atual": resumo["perda_sessao_atual"],
        "permitido": True,
        "regra_aplicada": "dentro_do_risco",
        "mensagem": None,
    }

    def recusar(regra: str, mensagem: str) -> Dict[str, Any]:
        decisao.update({"permitido": False, "regra_aplicada": regra, "mensagem": mensagem})
        return decisao

    if acao == "fechamento":
        decisao["regra_aplicada"] = "fechamento_sempre_permitido"
        return decisao
    if resumo["modo_risco"] == "livre":
        decisao["regra_aplicada"] = "modo_livre_declarado"
        return decisao
    if resumo["novas_aberturas_bloqueadas"]:
        return recusar(
            "limite_perda_sessao",
            "Camada 0: limite de perda da sessão atingido "
            f"(perda de R$ {resumo['perda_sessao_atual']:,.2f} >= limite de "
            f"R$ {resumo['limite_perda_valor']:,.2f}, "
            f"{resumo['limite_perda_sessao_pct']:g}% do capital). "
            "Novas aberturas bloqueadas; fechar ou reduzir continua permitido.",
        )
    if stop_efetivo is None or float(stop_efetivo) <= 0:
        return recusar(
            "stop_obrigatorio",
            "Camada 0 (modo avaliado): operação de abertura/aumento recusada sem stop "
            "declarado. Informe o stop loss ou crie a sessão em modo livre declarado.",
        )
    stop_f = float(stop_efetivo)
    if (projetada > 0 and stop_f >= preco) or (projetada < 0 and stop_f <= preco):
        lado_stop = "abaixo" if projetada > 0 else "acima"
        return recusar(
            "stop_lado_errado",
            f"Camada 0: stop inválido para a posição projetada; ele precisa ficar {lado_stop} "
            f"do preço de referência ({preco:g}).",
        )
    if quantidade_maxima is not None and abs(projetada) > quantidade_maxima:
        return recusar(
            "risco_por_operacao",
            "Camada 0: risco planejado de "
            f"R$ {risco_planejado:,.2f} passa do máximo de "
            f"R$ {resumo['risco_maximo_valor']:,.2f} "
            f"({resumo['risco_por_operacao_pct']:g}% do capital da sessão). "
            f"Quantidade máxima pela distância ao stop: {quantidade_maxima}.",
        )
    return decisao


def validar_camada0(
    estado: Dict[str, Any],
    lado: str,
    quantidade: int,
    preco_referencia: float,
    stop_loss: Optional[float] = None,
    tipo: str = "MARKET",
) -> Dict[str, Any]:
    """Como avaliar_camada0, mas levanta RecusaRiscoCamada0 se recusada."""
    decisao = avaliar_camada0(estado, lado, quantidade, preco_referencia, stop_loss, tipo)
    if not decisao["permitido"]:
        raise RecusaRiscoCamada0(decisao)
    return decisao


def contexto_de_candle_book(
    candle: Dict[str, Any],
    book: Optional[Dict[str, Any]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Contexto point-in-time da decisão: só o que era visível no candle."""
    book = book or {}
    bids = book.get("bids") or []
    asks = book.get("asks") or []
    ctx: Dict[str, Any] = {
        "candle_ts": int(candle.get("ts", 0) or 0),
        "candle_label": str(candle.get("label", "")),
        "candle": {
            k: candle.get(k) for k in ("open", "high", "low", "close", "volume")
        },
        "best_bid": book.get("best_bid"),
        "best_ask": book.get("best_ask"),
        "spread": book.get("spread"),
        "imbalance": book.get("imbalance"),
        "profundidade_bid": sum(int(n.get("quantidade", 0)) for n in bids),
        "profundidade_ask": sum(int(n.get("quantidade", 0)) for n in asks),
    }
    if extra:
        ctx.update(extra)
    return ctx


def calcular_imposto_simulado(
    pnl_antes_imposto: float,
    *,
    mesmo_dia: bool,
    eh_fii: bool,
    vendas_no_mes: float,
) -> Dict[str, Any]:
    """Imposto simulado pela regra real, com regime e alíquota declarados."""
    lucro = float(pnl_antes_imposto)
    if mesmo_dia:
        regime, aliquota, isento = "day_trade", ALIQUOTA_DAY_TRADE, False
    elif eh_fii:
        regime, aliquota, isento = "fii", ALIQUOTA_FII, False
    elif float(vendas_no_mes) <= ISENCAO_VENDAS_MES:
        regime, aliquota, isento = "comum_isento", ALIQUOTA_COMUM, True
    else:
        regime, aliquota, isento = "comum", ALIQUOTA_COMUM, False
    imposto = 0.0 if isento or lucro <= 0 else round(lucro * aliquota, 2)
    return {
        "regime": regime,
        "aliquota_pct": round(aliquota * 100.0, 2),
        "isento": isento,
        "vendas_no_mes": round(float(vendas_no_mes), 2),
        "imposto": imposto,
    }


def _marco_volume(total: int) -> Dict[str, Any]:
    """Marco de volume do estudo: o que a amostra autoriza afirmar."""
    if total <= 50:
        return {"marco": "descritivo", "rotulo": "Descritivo (até 50 operações)",
                "proximo_marco_em": 51, "faltam": 51 - total}
    if total <= 200:
        return {"marco": "hipoteses", "rotulo": "Hipóteses (51–200 operações)",
                "proximo_marco_em": 201, "faltam": 201 - total}
    if total <= 400:
        return {"marco": "shadow", "rotulo": "Modelo em shadow (201–400 operações)",
                "proximo_marco_em": 401, "faltam": 401 - total}
    return {"marco": "criterio", "rotulo": "Elegível ao critério pré-declarado (400+)",
            "proximo_marco_em": None, "faltam": 0}


def calcular_painel_registro(
    registros: Sequence[Dict[str, Any]],
    oportunidades: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Painel líquido descritivo das operações registradas com contexto.

    Sem afirmar vantagem: taxa de acerto sempre com incerteza conservadora
    (aproximação binomial de variância máxima, a mesma tabela do estudo).
    """
    regs = list(registros)
    total = len(regs)
    finais = [float(r.get("pnl_liquido_final", r.get("pnl_liquido", 0.0))) for r in regs]
    vencedores = sum(1 for v in finais if v > 0)
    taxa = round(vencedores / total * 100.0, 1) if total else None
    incerteza = round(min(100.0, 1.96 * math.sqrt(0.25 / total) * 100.0), 1) if total else None
    com_plano = [r for r in regs if r.get("stop_planejado") is not None
                 or r.get("take_planejado") is not None]
    seguiu = sum(1 for r in com_plano if r.get("aderencia") == "seguiu_plano")
    por_motivo: Dict[str, Dict[str, Any]] = {}
    for r, v in zip(regs, finais):
        m = str(r.get("motivo_entrada") or "sem_motivo_declarado")
        item = por_motivo.setdefault(m, {"total": 0, "pnl_liquido_final": 0.0})
        item["total"] += 1
        item["pnl_liquido_final"] = round(item["pnl_liquido_final"] + v, 2)
    opps = list(oportunidades or [])
    opps_concluidas = [o for o in opps if o.get("status") == "concluida"]
    opps_finais = [float(o.get("pnl_liquido_final") or 0.0) for o in opps_concluidas]
    return {
        "total_operacoes": total,
        "vencedores": vencedores,
        "perdedores": sum(1 for v in finais if v < 0),
        "taxa_acerto_pct": taxa,
        "incerteza_pp": incerteza,
        "expectativa_liquida": round(sum(finais) / total, 2) if total else None,
        "pnl_bruto_total": round(sum(float(r.get("pnl_bruto", 0.0)) for r in regs), 2),
        "taxas_total": round(sum(float(r.get("taxas", 0.0)) for r in regs), 2),
        "corretagem_total": round(sum(float(r.get("corretagem", 0.0) or 0.0) for r in regs), 2),
        "spread_pago_total": round(sum(float(r.get("spread_pago", 0.0) or 0.0) for r in regs), 2),
        "imposto_simulado_total": round(sum(float(r.get("imposto", 0.0) or 0.0) for r in regs), 2),
        "pnl_liquido_final_total": round(sum(finais), 2),
        "com_stop_pct": (
            round(sum(1 for r in regs if r.get("stop_planejado") is not None) / total * 100.0, 1)
            if total else None
        ),
        "aderencia_pct": round(seguiu / len(com_plano) * 100.0, 1) if com_plano else None,
        "com_plano": len(com_plano),
        "por_motivo": por_motivo,
        "volume": _marco_volume(total),
        "afirmacao": (
            "Amostra descritiva: nenhum modelo treinado e nenhuma vantagem afirmada "
            "antes do critério pré-declarado do estudo."
            if total <= 50 else
            "Sem vantagem afirmada antes do critério pré-declarado do estudo."
        ),
        "aliquotas": {
            "day_trade_pct": ALIQUOTA_DAY_TRADE * 100,
            "comum_pct": ALIQUOTA_COMUM * 100,
            "fii_pct": ALIQUOTA_FII * 100,
            "isencao_vendas_mes": ISENCAO_VENDAS_MES,
            "taxa_b3_pct_ponta": TAXA_B3_PCT * 100,
            "spread": "já embutido nos preços executados (compra no ask, venda no bid); "
                      "não é descontado de novo",
        },
        "oportunidades": {
            "total": len(opps),
            "pendentes": sum(1 for o in opps if o.get("status") == "pendente"),
            "concluidas": len(opps_concluidas),
            "expectativa_contrafactual": (
                round(sum(opps_finais) / len(opps_finais), 2) if opps_finais else None
            ),
            "pnl_contrafactual_total": round(sum(opps_finais), 2),
        },
    }


def _ic_bootstrap_sessao(registros: Sequence[Dict[str, Any]],
                         finais: Sequence[float]) -> Dict[str, Any]:
    """IC 95% da expectativa liquida por bootstrap agrupado por sessao.

    Operacoes do mesmo replay sao correlacionadas; reamostrar sessoes
    inteiras (com reposicao, seed fixa) respeita isso. Com uma sessao
    so, o bootstrap agrupado degenera: cai para bootstrap por operacao
    e declara o metodo, sem fingir independencia entre sessoes.
    """
    total = len(finais)
    if total == 0:
        return {"ic95_inferior": None, "ic95_superior": None,
                "metodo": "sem_operacoes", "sessoes": 0}
    por_sessao: Dict[str, List[float]] = {}
    for r, v in zip(registros, finais):
        por_sessao.setdefault(str(r.get("session_id") or "sem_sessao"), []).append(v)
    sessoes = list(por_sessao.values())
    rng = random.Random(20261228)
    medias: List[float] = []
    if len(sessoes) >= 2:
        for _ in range(2000):
            amostra: List[float] = []
            for _ in range(len(sessoes)):
                amostra.extend(rng.choice(sessoes))
            medias.append(sum(amostra) / len(amostra))
        metodo = "bootstrap_por_sessao"
    elif total >= 2:
        valores = list(finais)
        for _ in range(2000):
            medias.append(sum(rng.choice(valores) for _ in valores) / total)
        metodo = "bootstrap_por_operacao_sessao_unica"
    else:
        return {"ic95_inferior": round(finais[0], 2),
                "ic95_superior": round(finais[0], 2),
                "metodo": "operacao_unica_sem_ic", "sessoes": len(sessoes)}
    medias.sort()
    return {
        "ic95_inferior": round(medias[int(0.025 * len(medias))], 2),
        "ic95_superior": round(medias[min(len(medias) - 1, int(0.975 * len(medias)))], 2),
        "metodo": metodo,
        "sessoes": len(sessoes),
    }


def _wilson(vencedores: int, total: int) -> Dict[str, Any]:
    """Taxa de acerto com intervalo de Wilson 95% (honesto em n pequeno)."""
    if total == 0:
        return {"taxa_acerto_pct": None, "ic95_inferior_pct": None,
                "ic95_superior_pct": None}
    z = 1.96
    p = vencedores / total
    denominador = 1 + z * z / total
    centro = (p + z * z / (2 * total)) / denominador
    margem = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominador
    return {
        "taxa_acerto_pct": round(p * 100.0, 1),
        "ic95_inferior_pct": round(max(0.0, centro - margem) * 100.0, 1),
        "ic95_superior_pct": round(min(1.0, centro + margem) * 100.0, 1),
    }


def _quebra(registros: Sequence[Dict[str, Any]], finais: Sequence[float],
            chave: str, padrao: str) -> Dict[str, Dict[str, Any]]:
    grupos: Dict[str, List[float]] = {}
    for r, v in zip(registros, finais):
        grupos.setdefault(str(r.get(chave) or padrao), []).append(v)
    return {
        nome: {
            "total": len(valores),
            "expectativa_liquida": round(sum(valores) / len(valores), 2),
            "pnl_liquido_final_total": round(sum(valores), 2),
            **_wilson(sum(1 for v in valores if v > 0), len(valores)),
        }
        for nome, valores in sorted(grupos.items())
    }


def calcular_medicao_criterio(
    registros: Sequence[Dict[str, Any]],
    oportunidades: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Etapa 2 do robo ML: medicao do criterio pessoal, sem modelo.

    Expectativa liquida com IC, taxa de acerto com incerteza, baselines
    triviais ao lado (nao operar = zero; operar tudo que foi avaliado =
    operacoes + contrafactuais concluidos) e quebra por motivo e modo.
    Com poucas operacoes e so descritivo: nenhuma vantagem afirmada
    antes do criterio pre-declarado do estudo.
    """
    regs = list(registros)
    total = len(regs)
    finais = [float(r.get("pnl_liquido_final", r.get("pnl_liquido", 0.0))) for r in regs]
    vencedores = sum(1 for v in finais if v > 0)
    expectativa = round(sum(finais) / total, 2) if total else None
    ic = _ic_bootstrap_sessao(regs, finais)
    opps = [o for o in (oportunidades or []) if o.get("status") == "concluida"]
    opps_finais = [float(o.get("pnl_liquido_final") or 0.0) for o in opps]
    tudo = finais + opps_finais
    marco = _marco_volume(total)
    ic_cruza_zero = (
        ic["ic95_inferior"] is not None
        and ic["ic95_inferior"] <= 0 <= (ic["ic95_superior"] or 0)
    )
    return {
        "total_operacoes": total,
        "expectativa_liquida": expectativa,
        **ic,
        "ic_cruza_zero": ic_cruza_zero if total else None,
        **_wilson(vencedores, total),
        "vencedores": vencedores,
        "pnl_liquido_final_total": round(sum(finais), 2),
        "baselines": {
            "nao_operar": {"expectativa_liquida": 0.0, "pnl_total": 0.0},
            "contrafactual_regra_fixa": {
                "total": len(opps_finais),
                "expectativa_liquida": (
                    round(sum(opps_finais) / len(opps_finais), 2) if opps_finais else None
                ),
                "pnl_total": round(sum(opps_finais), 2),
            },
            "operar_tudo_avaliado": {
                "total": len(tudo),
                "expectativa_liquida": (
                    round(sum(tudo) / len(tudo), 2) if tudo else None
                ),
                "pnl_total": round(sum(tudo), 2),
            },
        },
        "por_motivo": _quebra(regs, finais, "motivo_entrada", "sem_motivo_declarado"),
        "por_modo": _quebra(regs, finais, "modo_fonte", "sem_modo_declarado"),
        "volume": marco,
        "afirmacao": (
            "Sem operacoes registradas com contexto ainda: medicao pronta "
            "para quando houver, nenhum numero inventado."
            if total == 0 else
            "Medicao descritiva: nenhuma vantagem afirmada antes do "
            "criterio pre-declarado do estudo (volume, IC sem cruzar o "
            "zero e baselines batidos fora da amostra)."
            if marco["marco"] in ("descritivo", "hipoteses") else
            "Nenhuma vantagem afirmada antes do criterio pre-declarado do estudo."
        ),
    }

TIMEFRAME_MINUTOS: Dict[str, int] = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "D1": 1440,
}

PRECOS_REFERENCIA: Dict[str, float] = {
    "BBAS3": 26.50,
    "PETR4": 36.80,
    "VALE3": 61.20,
    "ITUB4": 34.40,
    "TAEE11": 35.10,
    "SAPR4": 5.85,
    "BBSE3": 35.90,
    "WINFUT": 128500.0,
    "WDOFUT": 5.750,
}


def obter_tick_size(ticker: str) -> float:
    """Retorna o tamanho mínimo de variação de preço (tick) do ativo."""
    t = (ticker or "").strip().upper()
    if t.startswith("WIN"):
        return 5.0
    if t.startswith("WDO"):
        return 0.5
    return 0.01


def _casas_decimais(tick_size: float) -> int:
    if tick_size >= 1.0:
        return 0
    s = f"{tick_size:.6f}".rstrip("0")
    return len(s.split(".")[1]) if "." in s else 0


def arredondar_tick(preco: float, tick_size: float) -> float:
    """Arredonda o preço para o múltiplo válido mais próximo de tick_size."""
    if tick_size <= 0:
        return round(float(preco), 2)
    passos = round(float(preco) / tick_size)
    return round(passos * tick_size, _casas_decimais(tick_size))


def gerar_candles_sinteticos(
    ticker: str,
    timeframe: str = "M5",
    qtd: int = 180,
    preco_inicial: Optional[float] = None,
    seed: Optional[int] = None,
    dt_inicio: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Gera série determinística de candles OHLCV com alternância de regimes."""
    t = (ticker or "BBAS3").strip().upper()
    tf = (timeframe or "M5").strip().upper()
    minutos = TIMEFRAME_MINUTOS.get(tf, 5)
    tick = obter_tick_size(t)
    qtd = max(40, min(int(qtd), 1000))

    if seed is None:
        seed = random.SystemRandom().randint(1, 2**31 - 1)
    rng = random.Random(seed)

    base_inicial = (
        float(preco_inicial)
        if preco_inicial and preco_inicial > 0
        else PRECOS_REFERENCIA.get(t, 30.0)
    )
    preco = max(tick * 10, arredondar_tick(base_inicial, tick))

    # Volatilidade típica por candle escalada pelo timeframe
    escala_tf = math.sqrt(minutos / 5.0)
    vol_base = 0.0022 * min(escala_tf, 4.0)
    if t.startswith("WIN"):
        vol_base *= 0.85
    elif t.startswith("WDO"):
        vol_base *= 0.65

    if dt_inicio is None:
        dt_inicio = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
        if tf == "D1":
            dt_inicio = datetime(2026, 1, 2, 18, 0, tzinfo=timezone.utc)

    candles: List[Dict[str, Any]] = []
    regime_drift = 0.0
    regime_vol_mult = 1.0
    regime_restante = 0

    for i in range(qtd):
        if regime_restante <= 0:
            regime = rng.choice(["alta", "baixa", "lateral", "volatil"])
            regime_restante = rng.randint(14, 34)
            if regime == "alta":
                regime_drift = vol_base * 0.35
                regime_vol_mult = 1.0
            elif regime == "baixa":
                regime_drift = -vol_base * 0.35
                regime_vol_mult = 1.0
            elif regime == "lateral":
                regime_drift = 0.0
                regime_vol_mult = 0.7
            else:
                regime_drift = rng.choice([-1.0, 1.0]) * vol_base * 0.25
                regime_vol_mult = 1.85
        regime_restante -= 1

        open_p = preco
        sigma = vol_base * regime_vol_mult
        choque = rng.gauss(regime_drift, sigma)
        close_p = max(tick * 5, arredondar_tick(open_p * (1.0 + choque), tick))

        # Pavios proporcionais à volatilidade do candle
        corpo = abs(close_p - open_p)
        pavio_sup = max(tick * rng.randint(1, 3), arredondar_tick(abs(rng.gauss(0, open_p * sigma * 0.65)) + corpo * 0.15, tick))
        pavio_inf = max(tick * rng.randint(1, 3), arredondar_tick(abs(rng.gauss(0, open_p * sigma * 0.65)) + corpo * 0.15, tick))

        high_p = arredondar_tick(max(open_p, close_p) + pavio_sup, tick)
        low_p = max(tick * 2, arredondar_tick(min(open_p, close_p) - pavio_inf, tick))
        if high_p < max(open_p, close_p):
            high_p = max(open_p, close_p)
        if low_p > min(open_p, close_p):
            low_p = min(open_p, close_p)

        dt_bar = dt_inicio + timedelta(minutes=i * minutos)
        label = dt_bar.strftime("%d/%m") if tf == "D1" else dt_bar.strftime("%d/%m %H:%M")

        amp_rel = (high_p - low_p) / max(open_p, tick)
        vol_base_lotes = 400 if not t.startswith("WIN") else 1200
        volume = max(100, int(vol_base_lotes * (1.0 + amp_rel * 85.0) * rng.uniform(0.6, 1.8)))
        volume = (volume // 100) * 100 if volume >= 100 else 100

        candles.append({
            "ts": int(dt_bar.timestamp()),
            "label": label,
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": volume,
        })
        preco = close_p

    return candles


def calcular_ema(valores: Sequence[float], periodo: int) -> List[Optional[float]]:
    """Calcula média móvel exponencial (EMA) alinhada à série de entrada."""
    n = len(valores)
    if periodo <= 0 or n == 0:
        return [None] * n
    resultado: List[Optional[float]] = [None] * n
    if n < periodo:
        return resultado
    k = 2.0 / (periodo + 1.0)
    sma_ini = sum(float(v) for v in valores[:periodo]) / periodo
    ema = sma_ini
    resultado[periodo - 1] = round(ema, 4)
    for i in range(periodo, n):
        ema = (float(valores[i]) - ema) * k + ema
        resultado[i] = round(ema, 4)
    return resultado


def gerar_book_ofertas(
    candle: Dict[str, Any],
    tick_size: float = 0.01,
    niveis: int = 8,
    seed: int = 42,
    ordens_pendentes: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Sintetiza Book de Ofertas (DOM Level 2) e Times & Trades para o candle atual."""
    tick = tick_size if tick_size > 0 else 0.01
    niveis = max(3, min(int(niveis), 20))
    rng = random.Random(int(seed) + int(candle.get("ts", 0)))

    close_p = arredondar_tick(float(candle["close"]), tick)
    open_p = float(candle["open"])
    high_p = float(candle["high"])
    low_p = float(candle["low"])
    vies = 1.0 if close_p >= open_p else -1.0

    # Spread mínimo de 1 tick garantindo best_bid < best_ask
    best_bid = max(tick, arredondar_tick(close_p - (tick if rng.random() < 0.55 else 0.0), tick))
    best_ask = arredondar_tick(best_bid + tick, tick)
    if best_ask <= best_bid:
        best_ask = arredondar_tick(best_bid + tick, tick)

    # Mapeia preços com ordens pendentes do usuário para destaque visual no DOM
    precos_minha_ordem = set()
    for o in ordens_pendentes or []:
        if o.get("status", "pendente") == "pendente" and o.get("preco_gatilho") is not None:
            precos_minha_ordem.add(arredondar_tick(float(o["preco_gatilho"]), tick))

    bids_raw: List[Dict[str, Any]] = []
    asks_raw: List[Dict[str, Any]] = []
    soma_bid = 0
    soma_ask = 0

    for i in range(niveis):
        p_bid = max(tick, arredondar_tick(best_bid - i * tick, tick))
        p_ask = arredondar_tick(best_ask + i * tick, tick)
        mult_bid = 1.25 if vies > 0 else 0.85
        mult_ask = 0.85 if vies > 0 else 1.25
        # Profundidade tende a aumentar levemente nos níveis intermediários
        prof = 1.0 + 0.18 * i
        q_bid = max(100, int(rng.randint(2, 18) * 100 * mult_bid * prof))
        q_ask = max(100, int(rng.randint(2, 18) * 100 * mult_ask * prof))
        q_bid = (q_bid // 100) * 100
        q_ask = (q_ask // 100) * 100
        soma_bid += q_bid
        soma_ask += q_ask

        bids_raw.append({
            "preco": p_bid,
            "quantidade": q_bid,
            "ordens": rng.randint(1, 14),
            "pct_bar": 0.0,
            "minha_ordem": p_bid in precos_minha_ordem,
        })
        asks_raw.append({
            "preco": p_ask,
            "quantidade": q_ask,
            "ordens": rng.randint(1, 14),
            "pct_bar": 0.0,
            "minha_ordem": p_ask in precos_minha_ordem,
        })

    # Ordenação canônica: bids decrescente, asks crescente
    bids_raw.sort(key=lambda x: x["preco"], reverse=True)
    asks_raw.sort(key=lambda x: x["preco"])

    max_qty = max(
        [n["quantidade"] for n in bids_raw] + [n["quantidade"] for n in asks_raw] + [1]
    )
    for item in bids_raw:
        item["pct_bar"] = round(item["quantidade"] / max_qty * 100.0, 1)
    for item in asks_raw:
        item["pct_bar"] = round(item["quantidade"] / max_qty * 100.0, 1)

    total_vol_book = soma_bid + soma_ask
    imbalance = round((soma_bid - soma_ask) / total_vol_book, 4) if total_vol_book > 0 else 0.0
    spread = round(best_ask - best_bid, _casas_decimais(tick))

    # Times & Trades: 12 negócios coerentes com [low, high]
    negocios: List[Dict[str, Any]] = []
    dt_base = datetime.fromtimestamp(int(candle.get("ts", 0)), tz=timezone.utc)
    for i in range(12):
        dt_t = dt_base + timedelta(seconds=i * 15)
        if i == 11:
            p_neg = close_p
        else:
            p_rand = rng.uniform(low_p, high_p) if high_p > low_p else close_p
            p_neg = arredondar_tick(p_rand, tick)
        prob_compra = 0.62 if vies > 0 else 0.38
        agressor = "COMPRADOR" if rng.random() < prob_compra else "VENDEDOR"
        qtd_neg = rng.randint(1, 15) * 100
        negocios.append({
            "hora": dt_t.strftime("%H:%M:%S"),
            "preco": p_neg,
            "quantidade": qtd_neg,
            "agressor": agressor,
        })
    negocios.reverse()  # Mais recente no topo

    return {
        "bids": bids_raw,
        "asks": asks_raw,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "spread": spread,
        "imbalance": imbalance,
        "negocios": negocios,
    }


def novo_estado_inicial(
    saldo_inicial: float,
    corretagem_por_ordem: float = 0.0,
    modo_risco: str = "livre",
    risco_por_operacao_pct: float = RISCO_POR_OPERACAO_PADRAO_PCT,
    limite_perda_sessao_pct: float = LIMITE_PERDA_SESSAO_PADRAO_PCT,
) -> Dict[str, Any]:
    """Cria estrutura de estado em memória de uma nova sessão de treino."""
    saldo = round(float(saldo_inicial), 2)
    return {
        "saldo_inicial": saldo,
        "saldo_atual": saldo,
        "pico_patrimonio": saldo,
        "drawdown_max_pct": 0.0,
        "corretagem_por_ordem": round(max(0.0, float(corretagem_por_ordem or 0.0)), 2),
        "config_risco": normalizar_config_risco(
            modo_risco, risco_por_operacao_pct, limite_perda_sessao_pct
        ),
        "posicao": {
            "quantidade": 0,  # >0 Long, <0 Short
            "preco_medio": 0.0,
            "stop_loss": None,
            "take_profit": None,
            "aberto_em": None,
            "pnl_aberto": 0.0,
            # Registro com contexto (Etapa 1): decisão de entrada, excursões
            # e corretagem acumulada para ratear no fechamento.
            "contexto_entrada": None,
            "mfe_pct": 0.0,
            "mae_pct": 0.0,
            "corretagem_acumulada": 0.0,
        },
        "ordens_pendentes": [],
    }


class TraderSimEngine:
    """Motor determinístico de execução simulada (sem ordens reais)."""

    TAXA_B3_PCT = TAXA_B3_PCT

    @staticmethod
    def _calcular_taxa(preco: float, quantidade: int) -> float:
        return round(abs(float(preco) * int(quantidade)) * TAXA_B3_PCT, 2)

    @classmethod
    def _patrimonio_em(cls, estado: Dict[str, Any], preco: float) -> float:
        pos = estado["posicao"]
        qtd = int(pos.get("quantidade", 0))
        pm = float(pos.get("preco_medio", 0.0))
        if qtd > 0:
            pnl = (float(preco) - pm) * qtd
        elif qtd < 0:
            pnl = (pm - float(preco)) * abs(qtd)
        else:
            pnl = 0.0
        return round(float(estado["saldo_atual"]) + pnl, 2)

    @classmethod
    def validar_margem(cls, estado: Dict[str, Any], lado: str, quantidade: int, preco: float) -> None:
        """Recusa ordem que abriria/aumentaria exposição além do patrimônio.

        Fechar ou reduzir posição é sempre permitido, mesmo sem margem.
        """
        signed = int(quantidade) if lado.strip().upper() == "BUY" else -int(quantidade)
        qtd_atual = int(estado["posicao"].get("quantidade", 0))
        projetada = qtd_atual + signed
        if abs(projetada) <= abs(qtd_atual):
            return
        patrimonio = cls._patrimonio_em(estado, preco)
        exposicao = round(abs(projetada) * float(preco), 2)
        if exposicao > patrimonio:
            raise ValueError(
                f"Margem insuficiente: exposição de R$ {exposicao:,.2f} maior que o "
                f"patrimônio de R$ {patrimonio:,.2f} (sem alavancagem no treino). "
                "Reduza a quantidade."
            )

    @classmethod
    def _preco_liquidacao(cls, estado: Dict[str, Any]) -> Optional[float]:
        """Preço em que o patrimônio atinge a margem de manutenção, se houver."""
        pos = estado["posicao"]
        qtd = int(pos.get("quantidade", 0))
        if qtd == 0:
            return None
        pm = float(pos.get("preco_medio", 0.0))
        saldo = float(estado["saldo_atual"])
        m = MARGEM_MANUTENCAO_PCT
        if qtd > 0:
            # saldo + (p - pm)*q = m*p*q  ->  p = (pm*q - saldo) / ((1-m)*q)
            p = (pm * qtd - saldo) / ((1.0 - m) * qtd)
            return p if p > 0 else None
        q = abs(qtd)
        # saldo + (pm - p)*q = m*p*q  ->  p = (saldo + pm*q) / ((1+m)*q)
        return (saldo + pm * q) / ((1.0 + m) * q)

    @staticmethod
    def _atualizar_metricas_patrimonio(estado: Dict[str, Any], preco_marcacao: float) -> None:
        pos = estado["posicao"]
        qtd = int(pos.get("quantidade", 0))
        pm = float(pos.get("preco_medio", 0.0))
        if qtd > 0:
            pnl_aberto = (float(preco_marcacao) - pm) * qtd
        elif qtd < 0:
            pnl_aberto = (pm - float(preco_marcacao)) * abs(qtd)
        else:
            pnl_aberto = 0.0
        pos["pnl_aberto"] = round(pnl_aberto, 2)

        patrimonio = round(float(estado["saldo_atual"]) + pnl_aberto, 2)
        estado["patrimonio_liquido"] = patrimonio
        if patrimonio > float(estado.get("pico_patrimonio", 0.0)):
            estado["pico_patrimonio"] = patrimonio
        pico = float(estado.get("pico_patrimonio", patrimonio))
        if pico > 0:
            dd = ((pico - patrimonio) / pico) * 100.0
            if dd > float(estado.get("drawdown_max_pct", 0.0)):
                estado["drawdown_max_pct"] = round(dd, 4)

    @classmethod
    def _aplicar_execucao(
        cls,
        estado: Dict[str, Any],
        lado: str,
        quantidade: int,
        preco_exec: float,
        timestamp_label: str,
        motivo_saida: str = "manual",
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        ticker: str = "",
        contexto: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Aplica uma execução de compra/venda na posição, retornando trades fechados.

        `contexto` é o retrato point-in-time da decisão/execução (candle,
        book, motivo declarado, cursor, modo). Na abertura ele fica guardado
        na posição; no fechamento ele acompanha o trade para o registro.
        """
        lado_up = lado.strip().upper()
        qtd_exec = int(quantidade)
        if lado_up not in ("BUY", "SELL") or qtd_exec <= 0:
            raise ValueError("Lado deve ser BUY/SELL e quantidade > 0.")

        signed = qtd_exec if lado_up == "BUY" else -qtd_exec
        pos = estado["posicao"]
        qtd_atual = int(pos.get("quantidade", 0))
        pm_atual = float(pos.get("preco_medio", 0.0))
        trades_fechados: List[Dict[str, Any]] = []
        # Corretagem configurada por ordem executada (default zero). É
        # descontada do saldo na execução e rateada no trade fechado.
        corretagem = round(max(0.0, float(estado.get("corretagem_por_ordem", 0.0) or 0.0)), 2)
        if corretagem:
            estado["saldo_atual"] = round(float(estado["saldo_atual"]) - corretagem, 2)

        if qtd_atual == 0:
            taxa = cls._calcular_taxa(preco_exec, qtd_exec)
            estado["saldo_atual"] = round(float(estado["saldo_atual"]) - taxa, 2)
            pos["quantidade"] = signed
            pos["preco_medio"] = float(preco_exec)
            pos["stop_loss"] = float(stop_loss) if stop_loss is not None else None
            pos["take_profit"] = float(take_profit) if take_profit is not None else None
            pos["aberto_em"] = timestamp_label
            pos["contexto_entrada"] = dict(contexto) if contexto else None
            pos["mfe_pct"] = 0.0
            pos["mae_pct"] = 0.0
            pos["corretagem_acumulada"] = corretagem
        elif (qtd_atual > 0 and signed > 0) or (qtd_atual < 0 and signed < 0):
            # Aumento de posição: recalcula preço médio ponderado
            taxa = cls._calcular_taxa(preco_exec, qtd_exec)
            estado["saldo_atual"] = round(float(estado["saldo_atual"]) - taxa, 2)
            nova_qtd = qtd_atual + signed
            pos["preco_medio"] = round(
                (abs(qtd_atual) * pm_atual + qtd_exec * float(preco_exec)) / abs(nova_qtd),
                4,
            )
            pos["quantidade"] = nova_qtd
            if stop_loss is not None:
                pos["stop_loss"] = float(stop_loss)
            if take_profit is not None:
                pos["take_profit"] = float(take_profit)
            if not pos.get("contexto_entrada") and contexto:
                pos["contexto_entrada"] = dict(contexto)
            pos["corretagem_acumulada"] = round(
                float(pos.get("corretagem_acumulada", 0.0) or 0.0) + corretagem, 2
            )
        else:
            # Redução parcial, zeragem ou reversão
            qtd_fechada = min(abs(qtd_atual), qtd_exec)
            qtd_sobra = qtd_exec - qtd_fechada
            lado_pos = "LONG" if qtd_atual > 0 else "SHORT"
            if qtd_atual > 0:
                pnl_bruto = (float(preco_exec) - pm_atual) * qtd_fechada
            else:
                pnl_bruto = (pm_atual - float(preco_exec)) * qtd_fechada

            taxa_saida = cls._calcular_taxa(preco_exec, qtd_fechada)
            taxa_entrada_prop = cls._calcular_taxa(pm_atual, qtd_fechada)
            taxas_totais = round(taxa_entrada_prop + taxa_saida, 2)
            # Corretagem: rateio da acumulada na entrada + a desta ordem.
            # O saldo já descontou cada corretagem na sua execução.
            acumulada = float(pos.get("corretagem_acumulada", 0.0) or 0.0)
            corretagem_entrada = round(acumulada * qtd_fechada / abs(qtd_atual), 2)
            corretagem_total = round(corretagem_entrada + corretagem, 2)
            pos["corretagem_acumulada"] = round(acumulada - corretagem_entrada, 2)
            # Saldo já havia descontado a taxa de entrada na abertura; desconta aqui apenas a saída
            pnl_liquido_saldo = round(pnl_bruto - taxa_saida, 2)
            pnl_liquido_trade = round(pnl_bruto - taxas_totais - corretagem_total, 2)
            estado["saldo_atual"] = round(float(estado["saldo_atual"]) + pnl_liquido_saldo, 2)
            contexto_entrada = dict(pos.get("contexto_entrada") or {})
            contexto_saida = dict(contexto or {})
            # Spread pago estimado contra o meio do book: metade em cada
            # ponta. Já está embutido nos preços executados; é declarado
            # para leitura, nunca descontado de novo do resultado.
            spread_pago = round(
                (float(contexto_entrada.get("spread") or 0.0) / 2.0
                 + float(contexto_saida.get("spread") or 0.0) / 2.0) * qtd_fechada,
                2,
            )

            trades_fechados.append({
                "ticker": ticker,
                "lado": lado_pos,
                "quantidade": qtd_fechada,
                "preco_entrada": round(pm_atual, 4),
                "preco_saida": round(float(preco_exec), 4),
                "pnl_bruto": round(pnl_bruto, 2),
                "taxas": taxas_totais,
                "corretagem": corretagem_total,
                "spread_pago": spread_pago,
                "pnl_liquido": pnl_liquido_trade,
                "motivo_saida": motivo_saida,
                "aberto_em": pos.get("aberto_em") or timestamp_label,
                "fechado_em": timestamp_label,
                "stop_planejado": pos.get("stop_loss"),
                "take_planejado": pos.get("take_profit"),
                "mfe_pct": round(float(pos.get("mfe_pct", 0.0) or 0.0), 4),
                "mae_pct": round(float(pos.get("mae_pct", 0.0) or 0.0), 4),
                "contexto_entrada": contexto_entrada,
                "contexto_saida": contexto_saida,
            })

            if qtd_sobra == 0:
                novo_saldo_qtd = qtd_atual + signed
                if novo_saldo_qtd == 0:
                    pos["quantidade"] = 0
                    pos["preco_medio"] = 0.0
                    pos["stop_loss"] = None
                    pos["take_profit"] = None
                    pos["aberto_em"] = None
                    pos["contexto_entrada"] = None
                    pos["mfe_pct"] = 0.0
                    pos["mae_pct"] = 0.0
                    pos["corretagem_acumulada"] = 0.0
                else:
                    pos["quantidade"] = novo_saldo_qtd
            else:
                # Reversão de mão
                taxa_nova_abertura = cls._calcular_taxa(preco_exec, qtd_sobra)
                estado["saldo_atual"] = round(float(estado["saldo_atual"]) - taxa_nova_abertura, 2)
                pos["quantidade"] = qtd_sobra if signed > 0 else -qtd_sobra
                pos["preco_medio"] = float(preco_exec)
                pos["stop_loss"] = float(stop_loss) if stop_loss is not None else None
                pos["take_profit"] = float(take_profit) if take_profit is not None else None
                pos["aberto_em"] = timestamp_label
                pos["contexto_entrada"] = dict(contexto) if contexto else None
                pos["mfe_pct"] = 0.0
                pos["mae_pct"] = 0.0
                pos["corretagem_acumulada"] = 0.0

        cls._atualizar_metricas_patrimonio(estado, float(preco_exec))
        return trades_fechados

    @classmethod
    def executar_ordem_mercado(
        cls,
        estado: Dict[str, Any],
        lado: str,
        quantidade: int,
        book: Dict[str, Any],
        candle: Dict[str, Any],
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        ticker: str = "",
        contexto_extra: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Executa ordem MARKET imediatamente no best_ask (BUY) ou best_bid (SELL)."""
        lado_up = lado.strip().upper()
        if lado_up == "BUY":
            preco_exec = float(book.get("best_ask") or candle["close"])
        elif lado_up == "SELL":
            preco_exec = float(book.get("best_bid") or candle["close"])
        else:
            raise ValueError("Lado inválido. Use BUY ou SELL.")
        decisao = validar_camada0(
            estado, lado_up, int(quantidade), preco_exec, stop_loss, "MARKET"
        )
        cls.validar_margem(estado, lado_up, int(quantidade), preco_exec)
        contexto_extra = {**(contexto_extra or {}), "camada0": decisao}

        trades = cls._aplicar_execucao(
            estado=estado,
            lado=lado_up,
            quantidade=quantidade,
            preco_exec=preco_exec,
            timestamp_label=str(candle.get("label", "")),
            motivo_saida="mercado",
            stop_loss=stop_loss,
            take_profit=take_profit,
            ticker=ticker,
            contexto=contexto_de_candle_book(candle, book, contexto_extra),
        )
        cls._atualizar_metricas_patrimonio(estado, float(candle["close"]))
        return trades

    @classmethod
    def registrar_ordem_pendente(
        cls,
        estado: Dict[str, Any],
        lado: str,
        tipo: str,
        quantidade: int,
        preco_gatilho: float,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        criado_em: str = "",
        contexto: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Registra ordem LIMIT ou STOP na fila pendente da sessão."""
        lado_up = lado.strip().upper()
        tipo_up = tipo.strip().upper()
        if lado_up not in ("BUY", "SELL"):
            raise ValueError("Lado inválido. Use BUY ou SELL.")
        if tipo_up not in ("LIMIT", "STOP"):
            raise ValueError("Tipo pendente inválido. Use LIMIT ou STOP.")
        if int(quantidade) <= 0:
            raise ValueError("Quantidade deve ser maior que zero.")
        if preco_gatilho is None or float(preco_gatilho) <= 0:
            raise ValueError("Preço gatilho deve ser maior que zero.")
        decisao = validar_camada0(
            estado, lado_up, int(quantidade), float(preco_gatilho), stop_loss, tipo_up
        )
        cls.validar_margem(estado, lado_up, int(quantidade), float(preco_gatilho))
        contexto = {**(contexto or {}), "camada0": decisao}

        ordem = {
            "id": uuid.uuid4().hex[:10],
            "lado": lado_up,
            "tipo": tipo_up,
            "quantidade": int(quantidade),
            "preco_gatilho": round(float(preco_gatilho), 4),
            "stop_loss": float(stop_loss) if stop_loss is not None else None,
            "take_profit": float(take_profit) if take_profit is not None else None,
            "status": "pendente",
            "criado_em": criado_em,
            "contexto": dict(contexto) if contexto else None,
            "camada0": decisao,
        }
        estado.setdefault("ordens_pendentes", []).append(ordem)
        return ordem

    @classmethod
    def processar_candle(
        cls,
        estado: Dict[str, Any],
        candle: Dict[str, Any],
        book: Optional[Dict[str, Any]] = None,
        ticker: str = "",
        contexto_extra: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Processa gatilhos de ordens pendentes e SL/TP para um candle.

        Regra conservadora: se Stop Loss e Take Profit forem atingidos no mesmo
        candle, o Stop Loss é executado primeiro.
        """
        high_p = float(candle["high"])
        low_p = float(candle["low"])
        close_p = float(candle["close"])
        label = str(candle.get("label", ""))
        trades_fechados: List[Dict[str, Any]] = []
        contexto_candle = contexto_de_candle_book(candle, book, contexto_extra)

        # Excursões da posição aberta neste candle (MFE/MAE em % do PM).
        pos_ini = estado["posicao"]
        qtd_ini = int(pos_ini.get("quantidade", 0))
        pm_ini = float(pos_ini.get("preco_medio", 0.0))
        if qtd_ini != 0 and pm_ini > 0:
            if qtd_ini > 0:
                fav = (high_p - pm_ini) / pm_ini * 100.0
                contra = (pm_ini - low_p) / pm_ini * 100.0
            else:
                fav = (pm_ini - low_p) / pm_ini * 100.0
                contra = (high_p - pm_ini) / pm_ini * 100.0
            pos_ini["mfe_pct"] = round(max(float(pos_ini.get("mfe_pct", 0.0) or 0.0), fav), 4)
            pos_ini["mae_pct"] = round(max(float(pos_ini.get("mae_pct", 0.0) or 0.0), contra), 4)

        # 1. Verifica ordens pendentes
        restantes: List[Dict[str, Any]] = []
        for ordem in list(estado.get("ordens_pendentes", [])):
            if ordem.get("status", "pendente") != "pendente":
                continue
            lado = ordem["lado"]
            tipo = ordem["tipo"]
            gatilho = float(ordem["preco_gatilho"])
            acionou = False
            if lado == "BUY" and tipo == "LIMIT" and low_p <= gatilho:
                acionou = True
            elif lado == "SELL" and tipo == "LIMIT" and high_p >= gatilho:
                acionou = True
            elif lado == "BUY" and tipo == "STOP" and high_p >= gatilho:
                acionou = True
            elif lado == "SELL" and tipo == "STOP" and low_p <= gatilho:
                acionou = True

            if acionou:
                try:
                    validar_camada0(
                        estado, lado, int(ordem["quantidade"]), gatilho,
                        ordem.get("stop_loss"), tipo,
                    )
                except RecusaRiscoCamada0 as exc:
                    # Camada 0 no acionamento (ex.: limite de perda atingido
                    # depois do registro): cancela e deixa a recusa registrada.
                    estado.setdefault("recusas_risco", []).append(
                        {**exc.decisao, "preco_gatilho": gatilho}
                    )
                    estado["ultimo_alerta"] = (
                        "Ordem pendente cancelada pela Camada 0: " + str(exc)
                    )
                    continue
                try:
                    cls.validar_margem(estado, lado, int(ordem["quantidade"]), gatilho)
                except ValueError:
                    # Sem margem no acionamento: ordem cancelada, não executa.
                    estado["ultimo_alerta"] = "Ordem pendente cancelada: margem insuficiente no acionamento."
                    continue
                # Contexto da decisão (registro da ordem) + execução neste
                # candle: o motivo declarado não se perde no acionamento.
                ctx_exec = dict(ordem.get("contexto") or {})
                ctx_exec.update(contexto_candle)
                for chave in ("motivo_entrada", "motivo_texto", "camada0"):
                    if (ordem.get("contexto") or {}).get(chave):
                        ctx_exec[chave] = ordem["contexto"][chave]
                ctx_exec["decisao"] = ordem.get("contexto")
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado=estado,
                        lado=lado,
                        quantidade=int(ordem["quantidade"]),
                        preco_exec=gatilho,
                        timestamp_label=label,
                        motivo_saida=f"{tipo.lower()}",
                        stop_loss=ordem.get("stop_loss"),
                        take_profit=ordem.get("take_profit"),
                        ticker=ticker,
                        contexto=ctx_exec,
                    )
                )
            else:
                restantes.append(ordem)
        estado["ordens_pendentes"] = restantes

        # 2. Verifica SL / TP da posição aberta (conservador: SL antes de TP)
        pos = estado["posicao"]
        qtd = int(pos.get("quantidade", 0))
        sl = pos.get("stop_loss")
        tp = pos.get("take_profit")
        if qtd > 0:
            if sl is not None and low_p <= float(sl):
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado, "SELL", qtd, float(sl), label, motivo_saida="stop_loss", ticker=ticker, contexto=contexto_candle
                    )
                )
            elif tp is not None and high_p >= float(tp):
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado, "SELL", qtd, float(tp), label, motivo_saida="take_profit", ticker=ticker, contexto=contexto_candle
                    )
                )
        elif qtd < 0:
            if sl is not None and high_p >= float(sl):
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado, "BUY", abs(qtd), float(sl), label, motivo_saida="stop_loss", ticker=ticker, contexto=contexto_candle
                    )
                )
            elif tp is not None and low_p <= float(tp):
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado, "BUY", abs(qtd), float(tp), label, motivo_saida="take_profit", ticker=ticker, contexto=contexto_candle
                    )
                )

        # 3. Liquidação por margem de manutenção (antes da marcação final):
        # se o candle cruzou o preço de liquidação, zera nele e cancela pendentes.
        pos = estado["posicao"]
        qtd = int(pos.get("quantidade", 0))
        preco_liq = cls._preco_liquidacao(estado)
        if qtd != 0 and preco_liq is not None:
            cruzou = (qtd > 0 and low_p <= preco_liq) or (qtd < 0 and high_p >= preco_liq)
            if cruzou:
                lado_fecho = "SELL" if qtd > 0 else "BUY"
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado, lado_fecho, abs(qtd), round(preco_liq, 4), label,
                        motivo_saida="liquidacao_margem", ticker=ticker, contexto=contexto_candle,
                    )
                )
                estado["ordens_pendentes"] = []
                estado["ultimo_alerta"] = (
                    "Posição liquidada: patrimônio atingiu a margem de manutenção de 20% da exposição."
                )

        # 4. Atualiza marcação a mercado
        cls._atualizar_metricas_patrimonio(estado, close_p)
        return trades_fechados

    @staticmethod
    def calcular_estatisticas(
        saldo_inicial: float,
        saldo_atual: float,
        pnl_aberto: float,
        drawdown_max_pct: float,
        trades: Sequence[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Calcula estatísticas consolidadas da sessão de treino."""
        total = len(trades)
        vencedores = sum(1 for t in trades if float(t.get("pnl_liquido", 0.0)) > 0)
        perdedores = sum(1 for t in trades if float(t.get("pnl_liquido", 0.0)) < 0)
        soma_ganhos = sum(
            float(t["pnl_liquido"]) for t in trades if float(t.get("pnl_liquido", 0.0)) > 0
        )
        soma_perdas = abs(
            sum(float(t["pnl_liquido"]) for t in trades if float(t.get("pnl_liquido", 0.0)) < 0)
        )
        pnl_realizado = round(sum(float(t.get("pnl_liquido", 0.0)) for t in trades), 2)
        taxas_totais = round(sum(float(t.get("taxas", 0.0)) for t in trades), 2)

        win_rate = round((vencedores / total) * 100.0, 1) if total > 0 else 0.0
        media_ganho = (soma_ganhos / vencedores) if vencedores > 0 else 0.0
        media_perda = (soma_perdas / perdedores) if perdedores > 0 else 0.0
        payoff = round(media_ganho / media_perda, 2) if media_perda > 0 else None
        profit_factor = round(soma_ganhos / soma_perdas, 2) if soma_perdas > 0 else None

        patrimonio = round(float(saldo_atual) + float(pnl_aberto), 2)
        retorno_pct = (
            round(((patrimonio - float(saldo_inicial)) / float(saldo_inicial)) * 100.0, 2)
            if saldo_inicial > 0
            else 0.0
        )

        return {
            "total_trades": total,
            "vencedores": vencedores,
            "perdedores": perdedores,
            "win_rate_pct": win_rate,
            "payoff": payoff,
            "profit_factor": profit_factor,
            "pnl_realizado": pnl_realizado,
            "taxas_totais": taxas_totais,
            "patrimonio_liquido": patrimonio,
            "retorno_pct": retorno_pct,
            "drawdown_max_pct": round(float(drawdown_max_pct), 2),
        }
