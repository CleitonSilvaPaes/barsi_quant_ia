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
import os
import sqlite3
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

META_PADRAO = 100_000.0
RENTABILIDADE_PADRAO_PCT = 10.0   # premissa editavel, nao promessa
CRESCIMENTO_APORTE_PADRAO_PCT = 5.38  # reajuste do plano do investidor
REFORCO_DEZEMBRO_PADRAO = 6_167.0     # 13o + ferias, padrao do plano
PRAZO_PADRAO_MESES = 48
HORIZONTE_MESES = 600
DY_MINIMO = 9.0  # mesmo piso da sugestao; nao muda aqui
DY_META_CARTEIRA_PCT = 10.0  # meta de DY da carteira do investidor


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


def _consulta(conn, sql, params=()):
    try:
        return conn.execute(sql, params).fetchone()
    except sqlite3.Error:
        return None


def _meses_fechados(hoje: date, quantidade: int = 3) -> List[str]:
    meses = []
    ano, mes = hoje.year, hoje.month
    for _ in range(quantidade):
        ano, mes = _somar_meses(ano, mes, -1)
        meses.append(f"{ano:04d}-{mes:02d}")
    return list(reversed(meses))


def acompanhamento(repo, posicoes, bolsa: float,
                   patrimonio: Optional[float], hoje: date,
                   agenda: List[Tuple[date, float]], meta: float,
                   rentabilidade_anual_pct: float,
                   crescimento_aporte_pct: float,
                   reforco_dezembro: float) -> Dict[str, Any]:
    """Realizado contra o plano: aporte feito, DY e desvio.

    Somente leitura. Realizado vem de fonte declarada (transacoes
    OFX de investimento, posicoes atuais, snapshots mensais); o
    esperado e simulacao com as premissas editaveis. Ausencia vira
    pendencia declarada, nunca numero inventado.
    """
    pendencias: List[str] = []

    # DY atual da carteira contra a meta de 10%: provento projetado
    # por cota das posicoes sobre o valor de bolsa de hoje.
    renda_anual = round(sum((p.div_proj or 0.0) * (p.qtd_antes or 0)
                            for p in posicoes), 2)
    if bolsa > 0:
        dy_carteira = round(renda_anual / bolsa * 100, 2)
        dy = {
            "dy_carteira_pct": dy_carteira,
            "dy_meta_pct": DY_META_CARTEIRA_PCT,
            "diferenca_pp": round(dy_carteira - DY_META_CARTEIRA_PCT, 2),
            "renda_anual_estimada": renda_anual,
            "fonte": ("provento projetado por cota das posicoes "
                      "atuais sobre o valor de bolsa de hoje; "
                      "estimativa, nao provento recebido"),
        }
    else:
        dy = None
        pendencias.append("DY da carteira: sem posicao em bolsa hoje")

    aporte_realizado = None
    desvio = None
    db_path = getattr(repo, "db_path", None)
    user_id = getattr(repo, "user_id", 1)
    if not db_path or not os.path.exists(db_path):
        pendencias.append(
            "aporte realizado e desvio: banco nao encontrado")
        return {"dy": dy, "aporte_realizado": None, "desvio": None,
                "pendencias": pendencias}

    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
        # Aporte realizado: transacoes OFX de investimento (DEBIT)
        # nos ultimos 3 meses fechados, contra o configurado vigente
        # em cada mes. Mes corrente a parte, pois o salario so cai
        # dia 5 ou 8.
        meses = _meses_fechados(hoje)
        por_mes = []
        total_realizado = 0.0
        total_planejado = 0.0
        planejado_completo = True
        for mes in meses:
            linha = _consulta(
                conn,
                "SELECT COUNT(*), COALESCE(SUM(-t.valor), 0)"
                " FROM transacoes t"
                " WHERE t.categoria = 'Aporte Ações/FIIs'"
                " AND t.mes_ano = ?"
                " AND (t.user_id = ? OR (t.user_id IS NULL AND ? = 1))",
                (mes, user_id, user_id))
            realizado = round(float(linha[1]), 2) if linha else 0.0
            config = _consulta(
                conn,
                "SELECT valor FROM aporte_mensal_config"
                " WHERE user_id = ? AND substr(vigencia_inicio, 1, 7)"
                " <= ? ORDER BY vigencia_inicio DESC, id DESC LIMIT 1",
                (user_id, mes))
            planejado = round(float(config[0]), 2) if config else None
            if planejado is None:
                planejado_completo = False
            else:
                total_planejado += planejado
            total_realizado += realizado
            por_mes.append({
                "mes": mes, "realizado": realizado,
                "transacoes": int(linha[0]) if linha else 0,
                "planejado": planejado,
            })
        linha = _consulta(
            conn,
            "SELECT COUNT(*), COALESCE(SUM(-t.valor), 0)"
            " FROM transacoes t"
            " WHERE t.categoria = 'Aporte Ações/FIIs'"
            " AND t.mes_ano = ?"
            " AND (t.user_id = ? OR (t.user_id IS NULL AND ? = 1))",
            (f"{hoje.year:04d}-{hoje.month:02d}", user_id, user_id))
        aporte_realizado = {
            "meses_fechados": por_mes,
            "total_realizado": round(total_realizado, 2),
            "total_planejado": (round(total_planejado, 2)
                                if planejado_completo else None),
            "diferenca": (round(total_realizado - total_planejado, 2)
                          if planejado_completo else None),
            "mes_corrente": {
                "mes": f"{hoje.year:04d}-{hoje.month:02d}",
                "realizado": round(float(linha[1]), 2) if linha else 0.0,
                "transacoes": int(linha[0]) if linha else 0,
                "nota": ("mes em andamento; o dinheiro do aporte "
                         "existe depois do salario, dia 5 ou 8"),
            },
            "fonte": ("transacoes OFX da categoria Aporte "
                      "Acoes/FIIs, liquido de compras menos "
                      "creditos; planejado e o aporte "
                      "configurado vigente em cada mes"),
        }
        if not planejado_completo:
            pendencias.append(
                "aporte planejado: sem configuracao vigente em "
                "algum mes do periodo")

        # Desvio de patrimonio: snapshot mensal mais antigo dos
        # ultimos 12 meses (com pelo menos 1 mes) e a base; o
        # esperado hoje e a trajetoria simulada a partir dela com
        # as premissas editaveis. Caixa da base = ancora ate a data
        # do snapshot + movimentos RDB do OFX entre ancora e base.
        if patrimonio is None:
            pendencias.append(
                "desvio de patrimonio: sem caixa confirmado hoje")
        else:
            limite = _somar_meses(hoje.year, hoje.month, -12)
            base = _consulta(
                conn,
                "SELECT data_snapshot, patrimonio_total"
                " FROM portfolio_snapshots WHERE user_id = ?"
                " AND substr(data_snapshot, 1, 7) >= ?"
                " AND substr(data_snapshot, 1, 7) < ?"
                " AND EXISTS (SELECT 1 FROM saldo_caixa_registros s"
                " WHERE s.user_id = portfolio_snapshots.user_id"
                " AND s.data <= portfolio_snapshots.data_snapshot)"
                " ORDER BY data_snapshot ASC LIMIT 1",
                (user_id, f"{limite[0]:04d}-{limite[1]:02d}",
                 f"{hoje.year:04d}-{hoje.month:02d}"))
            if not base:
                pendencias.append(
                    "desvio de patrimonio: nenhum snapshot mensal "
                    "anterior com ancora de caixa nos ultimos "
                    "12 meses")
            else:
                data_base = date.fromisoformat(str(base[0])[:10])
                ancora = _consulta(
                    conn,
                    "SELECT data, valor FROM saldo_caixa_registros"
                    " WHERE user_id = ? AND data <= ?"
                    " ORDER BY data DESC, id DESC LIMIT 1",
                    (user_id, data_base.isoformat()))
                if not ancora:
                    pendencias.append(
                        "desvio de patrimonio: sem ancora de caixa "
                        f"ate {data_base.isoformat()}")
                else:
                    mov = _consulta(
                        conn,
                        "SELECT COALESCE(SUM(-valor), 0)"
                        " FROM transacoes"
                        " WHERE (user_id = ?"
                        " OR (user_id IS NULL AND ? = 1))"
                        " AND categoria = 'Reserva / RDB'"
                        " AND data > ? AND data <= ?",
                        (user_id, user_id, ancora[0],
                         data_base.isoformat()))
                    caixa_base = round(
                        float(ancora[1])
                        + (float(mov[0]) if mov else 0.0), 2)
                    patrimonio_base = round(
                        float(base[1]) + caixa_base, 2)
                    # So meses inteiros decorridos: no comeco do
                    # mes o aporte ainda nao caiu (salario dia 5
                    # ou 8) e nao vira desvio falso.
                    meses_decorridos = (
                        (hoje.year - data_base.year) * 12
                        + (hoje.month - data_base.month)
                        - (1 if hoje.day < data_base.day else 0))
                    meses_decorridos = max(0, meses_decorridos)
                    esperado = _trajetoria(
                        patrimonio_base, 0.0, data_base, agenda, meta,
                        rentabilidade_anual_pct, crescimento_aporte_pct,
                        reforco_dezembro, meses_decorridos,
                        horizonte=meses_decorridos)
                    esperado_hoje = esperado["saldo_prazo"]
                    chegada_esperada = _trajetoria(
                        patrimonio_base, 0.0, data_base, agenda, meta,
                        rentabilidade_anual_pct, crescimento_aporte_pct,
                        reforco_dezembro, 0)["chegada"]
                    chegada_atual = _trajetoria(
                        patrimonio, 0.0, hoje, agenda, meta,
                        rentabilidade_anual_pct, crescimento_aporte_pct,
                        reforco_dezembro, 0)["chegada"]
                    desvio_meses = None
                    if chegada_esperada and chegada_atual:
                        # Meses absolutos de chegada: positivo = a
                        # chegada escorregou para depois do esperado
                        # a partir da base.
                        def _abs(chegada, ref):
                            ano, mes = _somar_meses(
                                ref.year, ref.month, chegada["meses"])
                            return ano * 12 + mes
                        desvio_meses = (_abs(chegada_atual, hoje)
                                        - _abs(chegada_esperada,
                                               data_base))
                    desvio = {
                        "data_base": data_base.isoformat(),
                        "bolsa_base": round(float(base[1]), 2),
                        "caixa_base": caixa_base,
                        "patrimonio_base": patrimonio_base,
                        "meses_decorridos": meses_decorridos,
                        "esperado_hoje_simulado": esperado_hoje,
                        "patrimonio_hoje": patrimonio,
                        "desvio_valor": round(
                            patrimonio - esperado_hoje, 2),
                        "chegada_esperada_da_base": chegada_esperada,
                        "chegada_atual": chegada_atual,
                        "desvio_meses": desvio_meses,
                        "fonte": (
                            "base e snapshot mensal de bolsa mais "
                            "caixa canonico na data; esperado e "
                            "simulacao com as premissas editaveis, "
                            "nao promessa"),
                    }

    return {"dy": dy, "aporte_realizado": aporte_realizado,
            "desvio": desvio, "pendencias": pendencias}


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
    agenda: List[Tuple[date, float]] = []
    vigencia = aporte["vigencia_inicio"]
    agenda.append((date.fromisoformat(vigencia) if vigencia else hoje,
                   aporte_mes))
    if aporte["programado"]:
        agenda.append((date.fromisoformat(
            aporte["programado"]["vigencia_inicio"]),
            float(aporte["programado"]["valor"])))
    patrimonio = (round(bolsa + float(caixa["caixa"]), 2)
                  if caixa["caixa"] is not None else None)
    plano["acompanhamento"] = acompanhamento(
        repo, posicoes, bolsa, patrimonio, hoje, agenda, meta,
        rentabilidade_anual_pct, crescimento_aporte_pct,
        reforco_dezembro)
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
