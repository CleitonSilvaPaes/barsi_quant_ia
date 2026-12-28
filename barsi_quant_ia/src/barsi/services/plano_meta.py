"""Alocacao ligada ao caixa real e a meta (roadmap 3.3).

Liga a sugestao de aporte do mes ao plano do investidor: patrimonio
solo = bolsa + caixa canonico (ancora manual + movimentos OFX RDB
posteriores), aporte mensal configurado com vigencia (e o programado,
quando houver) e a trajetoria ate a meta com e sem o aporte sugerido
deste mes.

Regras declaradas da simulacao (sem ordem e sem promessa):
- O aporte deste mes entra hoje: a parte alocada pela sugestao vira
  bolsa e a sobra fica em caixa; o total que entra e o aporte
  configurado vigente. A regra de alocacao e o piso de DY nao mudam.
- Nos meses seguintes o aporte segue a agenda configurada (vigente e
  programado) e cresce a premissa anual a cada 12 meses contados do
  mes da vigencia que estiver valendo.
- Reforco de dezembro entra todo dezembro; rendimento mensal e a
  premissa anual convertida, aplicado sobre o saldo do inicio do mes,
  com o aporte entrando no fim do mes.
- Sem caixa confirmado nao ha patrimonio total: a trajetoria nao e
  calculada sobre a bolsa fingindo ser o total; a ausencia e
  declarada. Conta conjunta fora do plano nao entra em nada aqui.
"""
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

META_PADRAO = 100_000.0
RENTABILIDADE_PADRAO_PCT = 10.0   # premissa editavel, nao promessa
CRESCIMENTO_APORTE_PADRAO_PCT = 5.38  # reajuste do plano do investidor
REFORCO_DEZEMBRO_PADRAO = 6_167.0     # 13o + ferias, padrao do plano
PRAZO_PADRAO_MESES = 48
HORIZONTE_MESES = 600
DY_MINIMO = 9.0  # mesmo piso da sugestao; nao muda aqui


def _somar_meses(ano: int, mes: int, delta: int) -> Tuple[int, int]:
    total = (ano * 12 + (mes - 1)) + delta
    return total // 12, total % 12 + 1


def _aporte_no_mes(agenda: List[Tuple[date, float]],
                   crescimento_pct: float, ano: int, mes: int) -> float:
    """Aporte da agenda para um mes, com crescimento a cada 12 meses
    contados do mes da vigencia em vigor naquele mes."""
    vigencia, valor = agenda[0]
    for vig, val in agenda:
        if (vig.year, vig.month) <= (ano, mes):
            vigencia, valor = vig, val
    meses = (ano - vigencia.year) * 12 + (mes - vigencia.month)
    anos = max(0, meses // 12)
    return valor * (1.0 + crescimento_pct / 100.0) ** anos


def _trajetoria(patrimonio: float, aporte_inicial: float, hoje: date,
                agenda: List[Tuple[date, float]], meta: float,
                rentabilidade_anual_pct: float,
                crescimento_aporte_pct: float, reforco_dezembro: float,
                prazo_meses: int, extra_mensal: float = 0.0,
                horizonte: int = HORIZONTE_MESES) -> Dict[str, Any]:
    taxa_mensal = (1.0 + rentabilidade_anual_pct / 100.0) ** (1.0 / 12.0) - 1.0
    saldo = patrimonio + aporte_inicial
    chegada = None
    if saldo >= meta:
        chegada = {"meses": 0, "ano_mes": f"{hoje.year:04d}-{hoje.month:02d}"}
    saldo_prazo = saldo if prazo_meses == 0 else None
    marcos: Dict[int, float] = {}
    for i in range(1, horizonte + 1):
        ano, mes = _somar_meses(hoje.year, hoje.month, i)
        saldo *= (1.0 + taxa_mensal)
        saldo += _aporte_no_mes(agenda, crescimento_aporte_pct, ano, mes)
        saldo += extra_mensal
        if mes == 12:
            saldo += reforco_dezembro
        if i == prazo_meses:
            saldo_prazo = saldo
        if i in (12, 24, 36, 48, 60):
            marcos[i] = round(saldo, 2)
        if chegada is None and saldo >= meta:
            chegada = {"meses": i, "ano_mes": f"{ano:04d}-{mes:02d}"}
        if chegada is not None and i >= prazo_meses and i >= 60:
            break
    if saldo_prazo is None:
        saldo_prazo = saldo
    return {"chegada": chegada, "saldo_prazo": round(saldo_prazo, 2),
            "marcos": marcos, "taxa_mensal": taxa_mensal}


def _extra_necessario(patrimonio: float, aporte_inicial: float, hoje: date,
                      agenda: List[Tuple[date, float]], meta: float,
                      rentabilidade_anual_pct: float,
                      crescimento_aporte_pct: float,
                      reforco_dezembro: float, prazo_meses: int) -> float:
    """Aporte extra mensal constante que fecha a meta no prazo."""
    base = _trajetoria(patrimonio, aporte_inicial, hoje, agenda, meta,
                       rentabilidade_anual_pct, crescimento_aporte_pct,
                       reforco_dezembro, prazo_meses,
                       horizonte=prazo_meses)
    if base["saldo_prazo"] >= meta:
        return 0.0
    baixo, alto = 0.0, float(meta)
    for _ in range(60):
        meio = (baixo + alto) / 2.0
        saldo = _trajetoria(
            patrimonio, aporte_inicial, hoje, agenda, meta,
            rentabilidade_anual_pct, crescimento_aporte_pct,
            reforco_dezembro, prazo_meses, extra_mensal=meio,
            horizonte=prazo_meses)["saldo_prazo"]
        if saldo >= meta:
            alto = meio
        else:
            baixo = meio
    return round(alto, 2)


def simular(patrimonio: float, aporte_mes: float, hoje: date,
            agenda: List[Tuple[date, float]], meta: float = META_PADRAO,
            rentabilidade_anual_pct: float = RENTABILIDADE_PADRAO_PCT,
            crescimento_aporte_pct: float = CRESCIMENTO_APORTE_PADRAO_PCT,
            reforco_dezembro: float = REFORCO_DEZEMBRO_PADRAO,
            prazo_meses: int = PRAZO_PADRAO_MESES) -> Dict[str, Any]:
    """Trajetoria com e sem o aporte deste mes, mais o reforco que
    faltaria para fechar a meta no prazo (com o aporte)."""
    com = _trajetoria(patrimonio, aporte_mes, hoje, agenda, meta,
                      rentabilidade_anual_pct, crescimento_aporte_pct,
                      reforco_dezembro, prazo_meses)
    sem = _trajetoria(patrimonio, 0.0, hoje, agenda, meta,
                      rentabilidade_anual_pct, crescimento_aporte_pct,
                      reforco_dezembro, prazo_meses)
    extra = _extra_necessario(patrimonio, aporte_mes, hoje, agenda, meta,
                              rentabilidade_anual_pct,
                              crescimento_aporte_pct, reforco_dezembro,
                              prazo_meses)
    deficit_prazo = max(0.0, meta - com["saldo_prazo"])
    reforco_unico = round(
        deficit_prazo / (1.0 + com["taxa_mensal"]) ** prazo_meses, 2)
    diferenca = None
    if com["chegada"] and sem["chegada"]:
        diferenca = sem["chegada"]["meses"] - com["chegada"]["meses"]
    serie = [{"meses": m, "com_aporte": com["marcos"].get(m),
              "sem_aporte": sem["marcos"].get(m)}
             for m in (12, 24, 36, 48, 60)]
    return {
        "chegada_com_aporte": com["chegada"],
        "chegada_sem_aporte": sem["chegada"],
        "diferenca_meses": diferenca,
        "patrimonio_no_prazo_com_aporte": com["saldo_prazo"],
        "patrimonio_no_prazo_sem_aporte": sem["saldo_prazo"],
        "fecha_no_prazo": com["saldo_prazo"] >= meta,
        "aporte_extra_mensal_necessario": extra,
        "reforco_unico_hoje_necessario": reforco_unico,
        "serie": serie,
        "horizonte_meses": HORIZONTE_MESES,
    }


def montar_plano(repo, meta: float = META_PADRAO,
                 rentabilidade_anual_pct: float = RENTABILIDADE_PADRAO_PCT,
                 crescimento_aporte_pct: float = CRESCIMENTO_APORTE_PADRAO_PCT,
                 reforco_dezembro: float = REFORCO_DEZEMBRO_PADRAO,
                 prazo_meses: int = PRAZO_PADRAO_MESES,
                 hoje: Optional[date] = None) -> Dict[str, Any]:
    """Plano completo a partir do repositorio canonico do investidor."""
    from barsi.domain.allocation import sugerir_alocacao

    hoje = hoje or date.today()
    posicoes = repo.load_positions()
    bolsa = round(sum((p.qtd_antes or 0) * (p.preco_atual or 0.0)
                      for p in posicoes), 2)
    caixa = repo.saldo_caixa()
    aporte = repo.aporte_mensal(hoje=hoje.isoformat())
    aporte_mes = float(aporte["valor"])

    candidatos = [{
        "ticker": p.ticker, "setor": p.setor, "preco": p.preco_atual,
        "dy": round((p.div_proj or 0.0) / p.preco_atual * 100, 2)
              if p.preco_atual else 0.0,
        "margem_seguranca": p.margem_seguranca,
        "valor_atual": (p.qtd_antes or 0) * (p.preco_atual or 0.0),
    } for p in posicoes]
    sugestao = sugerir_alocacao(aporte_mes, candidatos, bolsa,
                                 dy_minimo=DY_MINIMO)
    total_alocado = round(float(sugestao.get("total_alocado") or 0.0), 2)
    caixa_restante = round(float(sugestao.get("caixa_restante") or 0.0), 2)

    premissas = {
        "meta": meta,
        "rentabilidade_anual_pct": rentabilidade_anual_pct,
        "crescimento_aporte_anual_pct": crescimento_aporte_pct,
        "reforco_dezembro": reforco_dezembro,
        "prazo_meses": prazo_meses,
        "dy_minimo_pct": DY_MINIMO,
        "declaracao": (
            "Premissas editaveis da simulacao: rentabilidade e premissa, "
            "nao promessa; aporte cresce a taxa declarada a cada 12 "
            "meses da vigencia em vigor; reforco entra todo dezembro; "
            "aporte do mes entra hoje e os seguintes no fim de cada mes."),
    }
    plano: Dict[str, Any] = {
        "bolsa": bolsa,
        "caixa": caixa["caixa"],
        "caixa_origem": caixa["origem"],
        "caixa_data_base": caixa["data_base"],
        "caixa_nota": caixa.get("nota"),
        "patrimonio_total": None,
        "aporte_mensal": aporte_mes,
        "aporte_vigencia_inicio": aporte["vigencia_inicio"],
        "aporte_origem": aporte["origem"],
        "aporte_programado": aporte["programado"],
        "sugestao": {
            "total_alocado": total_alocado,
            "caixa_restante": caixa_restante,
            "dy_medio_ponderado_aporte":
                sugestao.get("dy_medio_ponderado_aporte"),
            "renda_anual_estimada_aporte":
                sugestao.get("renda_anual_estimada_aporte"),
            "sugestoes": sugestao.get("sugestoes") or [],
            "motivo": sugestao.get("motivo"),
        },
        "premissas": premissas,
        "aviso": ("Simulacao declarada, sem ordem e sem promessa: "
                  "confira antes de aportar."),
    }
    if caixa["caixa"] is None:
        plano.update({
            "disponivel": False,
            "motivo": ("Sem caixa confirmado nao ha patrimonio total: "
                       "registre o saldo de caixa para ver a trajetoria. "
                       "Nada foi estimado no lugar."),
            "trajetoria": None,
            "caixa_apos_aporte": None,
            "bolsa_apos_aporte": round(bolsa + total_alocado, 2),
            "patrimonio_apos_aporte": None,
        })
        return plano

    patrimonio = round(bolsa + float(caixa["caixa"]), 2)
    agenda: List[Tuple[date, float]] = []
    vigencia = aporte["vigencia_inicio"]
    agenda.append((date.fromisoformat(vigencia) if vigencia else hoje,
                   aporte_mes))
    if aporte["programado"]:
        agenda.append((date.fromisoformat(
            aporte["programado"]["vigencia_inicio"]),
            float(aporte["programado"]["valor"])))
    plano.update({
        "disponivel": True,
        "motivo": None,
        "patrimonio_total": patrimonio,
        "caixa_apos_aporte": round(float(caixa["caixa"]) + caixa_restante, 2),
        "bolsa_apos_aporte": round(bolsa + total_alocado, 2),
        "patrimonio_apos_aporte": round(patrimonio + aporte_mes, 2),
        "trajetoria": simular(
            patrimonio, aporte_mes, hoje, agenda, meta=meta,
            rentabilidade_anual_pct=rentabilidade_anual_pct,
            crescimento_aporte_pct=crescimento_aporte_pct,
            reforco_dezembro=reforco_dezembro, prazo_meses=prazo_meses),
    })
    return plano
