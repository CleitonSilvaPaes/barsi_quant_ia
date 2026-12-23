"""Sugestao de alocacao de aportes com restricoes (etapa 5 da auditoria).

Substitui a Q-table manual por otimizacao explicavel e deterministica:
- So entram candidatos que passam nas regras Barsi (margem >= 0) e nao
  foram vetados pelo DSS. O piso de DY do aporte novo e configuravel
  (padrao 9%: puxar o DY medio da carteira rumo a 10% sem caca a DY;
  o piso classico de 6% continua disponivel via dy_minimo=6.0).
- Score combina margem de seguranca, DY, sustentabilidade (DSS) e
  subponderacao na carteira (quem esta abaixo do peso-alvo recebe mais).
- Restricoes duras: teto por ativo e por setor sobre o aporte; compras
  em cotas inteiras; sobra fica em caixa, nunca forca compra ruim.
- Cada sugestao carrega o motivo. Nenhuma ordem e executada: e sugestao
  para o investidor decidir.
"""
from typing import Any, Dict, List, Optional, Sequence

MAX_POR_ATIVO = 0.40   # no maximo 40% do aporte num ativo
MAX_POR_SETOR = 0.50   # no maximo 50% do aporte num setor
DY_MINIMO_APORTE = 9.0  # piso de DY (%) para aporte novo; meta: DY medio >= 10%


def _score(c: Dict[str, Any], peso_atual: float, peso_alvo: float) -> float:
    margem = min(max(float(c.get("margem_seguranca", 0.0)), 0.0), 100.0) / 100.0
    dy = min(max(float(c.get("dy", 0.0)), 0.0), 15.0) / 15.0
    dss = min(max(float(c.get("dss_score", 0.5)), 0.0), 1.0)
    subponderacao = min(max(peso_alvo - peso_atual, 0.0), 0.30) / 0.30
    return round(0.35 * margem + 0.25 * dy + 0.25 * dss + 0.15 * subponderacao, 4)


def sugerir_alocacao(
    orcamento: float,
    candidatos: Sequence[Dict[str, Any]],
    patrimonio_total: float = 0.0,
    max_por_ativo: float = MAX_POR_ATIVO,
    max_por_setor: float = MAX_POR_SETOR,
    dy_minimo: float = DY_MINIMO_APORTE,
) -> Dict[str, Any]:
    """candidatos: dicts com ticker, setor, preco, dy, margem_seguranca,
    dss_score (opcional), valor_atual (posicao atual em R$), peso_alvo
    (fracao, opcional; padrao igualitario entre elegiveis)."""
    if orcamento <= 0:
        return {"sugestoes": [], "caixa_restante": round(orcamento, 2),
                "motivo": "orcamento zerado"}

    elegiveis = []
    excluidos = []
    for c in candidatos:
        motivos = []
        if float(c.get("dy", 0.0)) < dy_minimo:
            motivos.append(f"DY < {dy_minimo:g}% (piso do aporte)")
        if float(c.get("margem_seguranca", 0.0)) < 0:
            motivos.append("acima do preco teto")
        if c.get("dss_veto"):
            motivos.append("veto DSS")
        if float(c.get("preco", 0.0)) <= 0:
            motivos.append("sem preco")
        if motivos:
            excluidos.append({"ticker": c.get("ticker"), "motivos": motivos})
        else:
            elegiveis.append(c)

    if not elegiveis:
        return {"sugestoes": [], "excluidos": excluidos,
                "caixa_restante": round(orcamento, 2),
                "dy_minimo": dy_minimo,
                "motivo": "nenhum candidato passa nas regras Barsi/DSS"}

    peso_padrao = 1.0 / len(elegiveis)
    ranqueados = []
    for c in elegiveis:
        peso_atual = (float(c.get("valor_atual", 0.0)) / patrimonio_total
                      if patrimonio_total > 0 else 0.0)
        peso_alvo = float(c.get("peso_alvo", peso_padrao))
        ranqueados.append({**c, "_score": _score(c, peso_atual, peso_alvo),
                           "_peso_atual": peso_atual})
    ranqueados.sort(key=lambda c: -c["_score"])

    restante = float(orcamento)
    gasto_setor: Dict[str, float] = {}
    sugestoes: List[Dict[str, Any]] = []
    # Alvo proporcional ao score (com tetos), nao guloso: o guloso enchia
    # os primeiros ate o teto e deixava elegiveis bons com zero.
    soma_scores = sum(c["_score"] for c in ranqueados) or 1.0
    for c in ranqueados:
        c["_alvo"] = min(orcamento * c["_score"] / soma_scores,
                         orcamento * max_por_ativo)
    # Passadas: 1) alvo proporcional; 2) redistribui sobras de cotas
    # inteiras/tetos entre quem ainda cabe.
    for passada in range(2):
        for c in ranqueados:
            if restante <= 0:
                break
            preco = float(c["preco"])
            setor = str(c.get("setor") or "sem_setor")
            teto_ativo = orcamento * max_por_ativo
            teto_setor = orcamento * max_por_setor - gasto_setor.get(setor, 0.0)
            ja = next((s for s in sugestoes if s["ticker"] == c["ticker"]), None)
            ja_gasto = ja["valor"] if ja else 0.0
            limite = c["_alvo"] if passada == 0 else teto_ativo
            disponivel = min(restante, limite - ja_gasto, teto_setor)
            cotas = int(disponivel // preco)
            if cotas <= 0:
                continue
            valor = round(cotas * preco, 2)
            restante = round(restante - valor, 2)
            gasto_setor[setor] = gasto_setor.get(setor, 0.0) + valor
            if ja:
                ja["cotas"] += cotas
                ja["valor"] = round(ja["valor"] + valor, 2)
            else:
                sugestoes.append({
                    "ticker": c["ticker"], "setor": setor, "cotas": cotas,
                    "preco": preco, "valor": valor, "score": c["_score"],
                    "dy": float(c.get("dy", 0.0)),
                    "motivo": (f"margem {float(c.get('margem_seguranca', 0)):.0f}%, "
                               f"DY {float(c.get('dy', 0)):.1f}%, "
                               f"DSS {float(c.get('dss_score', 0.5)):.0%}, "
                               f"peso atual {c['_peso_atual']:.0%}"),
                })

    sugestoes.sort(key=lambda s: -s["valor"])
    total_alocado = round(orcamento - restante, 2)
    # DY medio ponderado do aporte: e ele que puxa (ou nao) o DY da
    # carteira rumo a meta de 10%. Renda estimada usa o DY atual de
    # cada ativo, sem promessa: dividendo pode ser cortado.
    dy_medio = (round(sum(s["valor"] * s["dy"] for s in sugestoes)
                      / total_alocado, 2) if total_alocado > 0 else 0.0)
    return {
        "sugestoes": sugestoes,
        "excluidos": excluidos,
        "total_alocado": total_alocado,
        "caixa_restante": round(restante, 2),
        "dy_minimo": dy_minimo,
        "dy_medio_ponderado_aporte": dy_medio,
        "renda_anual_estimada_aporte": round(total_alocado * dy_medio / 100.0, 2),
        "aviso": "Sugestao explicavel, nao e ordem: confira antes de aportar.",
    }
