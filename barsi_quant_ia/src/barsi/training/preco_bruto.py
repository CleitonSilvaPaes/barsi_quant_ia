"""Tratamento de eventos corporativos no preco bruto do COTAHIST.

O preco bruto oficial nao e ajustado: no dia ex-provento ele cai pelo
valor do provento e no desdobramento cai na proporcao do desdobramento,
sem perda real de valor. Tendencia e volatilidade calculadas direto
dele mentem. Este modulo constroi, a partir dos fechamentos brutos
diarios, uma serie ajustada retroativamente, so para features de
retorno (tendencia/volatilidade). O nivel de preco para DY continua
sendo o bruto do dia -- misturar os dois sem declarar e o erro que
este modulo existe para nao cometer.

Metodo (conservador, declarado):
- Provento conhecido (data ex + valor por cota): precos anteriores a
  data ex sao multiplicados por (preco_anterior - provento) /
  preco_anterior, o ajuste padrao de retorno total.
- Desdobramento/grupamento detectado: salto diario grande (queda
  maior que 32% ou alta maior que 55% -- alem do circuit breaker da
  B3) compativel com razao simples (2:1, 3:2, 10:1, grupamento
  inverso etc., residuo de mercado ate 12%). Precos anteriores sao
  escalados pela razao. Salto grande sem razao simples compativel
  NAO e ajustado: fica como retorno real (crise, fato relevante).
- Sem vazamento para features de razao: um evento posterior a data
  de corte multiplica numerador e denominador da razao pelo mesmo
  fator, entao tendencia/volatilidade em `as_of` so dependem de
  eventos ate `as_of`.

Limites honestos: provento sem registro nao ajusta (a queda ex fica
no retorno, como no preco de mercado); desdobramento com razao
exotica pode escapar da deteccao; bonificacao em acoes aparece como
desdobramento e e tratada como tal, o que e correto para retorno.
"""
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Salto diario alem disto nao e mercado normal na B3 (circuit breaker
# em 10/15/20%): e evento corporativo ou fato extremo.
LIMIAR_QUEDA = 0.68
LIMIAR_ALTA = 1.55
# Residuo de mercado aceito apos aplicar a razao do desdobramento.
RESIDUO_MAX = 0.12


def _razao_desdobramento(r: float) -> float:
    """Multiplicador que normaliza o salto r, ou 1.0 se nao houver.

    Procura razao simples k (inteiro ou meio-inteiro ate 20) tal que
    r*k (desdobramento) ou r/k (grupamento) caia perto de 1.
    """
    melhor_erro = None
    melhor_mult = 1.0
    for k2 in range(2, 41):
        for k in (float(k2), k2 / 2.0):
            for cand, mult in ((r * k, k), (r / k, 1.0 / k)):
                if 1.0 - RESIDUO_MAX <= cand <= 1.0 + RESIDUO_MAX:
                    erro = abs(cand - 1.0)
                    if melhor_erro is None or erro < melhor_erro:
                        melhor_erro = erro
                        melhor_mult = mult
    return melhor_mult


def ajustar_fechamentos(
    diarios: Sequence[Tuple[str, float]],
    proventos: Sequence[Tuple[str, float]],
    incluir_proventos: bool = True,
) -> Tuple[List[Tuple[str, float]], List[Dict[str, Any]]]:
    """Serie ajustada retroativa + lista de eventos tratados.

    diarios: [(data_iso, fechamento_bruto)] ordenado.
    proventos: [(data_ex_iso, valor_por_cota)] conhecidos.
    incluir_proventos: se False, ajusta apenas desdobramentos/grupamentos
      (evita duplicar tendencia de proventos em features de retorno).
    Retorna ([(data, preco_ajustado)], eventos) onde cada evento e
    {"data", "tipo": "provento"|"desdobramento", "fator"} e fator e
    o multiplicador aplicado aos precos anteriores ao evento.
    """
    div_por_data: Dict[str, float] = {}
    if incluir_proventos:
        for data, valor in proventos:
            if valor and float(valor) > 0:
                div_por_data[str(data)[:10]] = (
                    div_por_data.get(str(data)[:10], 0.0) + float(valor))

    fatores = [1.0] * len(diarios)
    eventos: List[Dict[str, Any]] = []
    for i in range(1, len(diarios)):
        data_ant, p_ant = diarios[i - 1]
        data, p = diarios[i]
        if p_ant <= 0 or p <= 0:
            continue
        r = p / p_ant
        fator = 1.0
        tipo = None
        if r <= LIMIAR_QUEDA or r >= LIMIAR_ALTA:
            mult = _razao_desdobramento(r)
            if mult != 1.0:
                fator = 1.0 / mult
                tipo = "desdobramento"
        if tipo is None and incluir_proventos:
            div = sum(v for d, v in div_por_data.items()
                      if data_ant < d <= data)
            if 0 < div < p_ant:
                fator = (p_ant - div) / p_ant
                tipo = "provento"
        if tipo is not None and fator != 1.0:
            for j in range(i):
                fatores[j] *= fator
            eventos.append({"data": data, "tipo": tipo,
                            "fator": round(fator, 6)})
    ajustados = [(diarios[i][0], diarios[i][1] * fatores[i])
                 for i in range(len(diarios))]
    return ajustados, eventos


def metricas_janela_diaria(
    ajustados: Sequence[Tuple[str, float]],
    idx_fim: int,
    janela_pregoes: int = 252,
) -> Tuple[Optional[float], Optional[float]]:
    """Tendencia 12m e volatilidade anualizada em janela diaria ate idx_fim (inclusive).

    Usa somente pregoes <= idx_fim (sem look-ahead). Exige ao menos 60 pregoes
    para volatilidade/tendencia minimamente estaveis; caso contrario retorna (None, None).
    """
    if idx_fim < 59 or idx_fim >= len(ajustados):
        return None, None
    inicio = max(0, idx_fim - janela_pregoes)
    p_atual = ajustados[idx_fim][1]
    p_inicio = ajustados[inicio][1]
    if p_atual <= 0 or p_inicio <= 0:
        return None, None
    tendencia = min(max(p_atual / p_inicio, 0.0), 2.0) / 2.0
    retornos = [
        ajustados[k][1] / ajustados[k - 1][1] - 1.0
        for k in range(inicio + 1, idx_fim + 1)
        if ajustados[k - 1][1] > 0
    ]
    if not retornos:
        return tendencia, None
    media = sum(retornos) / len(retornos)
    var = sum((r - media) ** 2 for r in retornos) / len(retornos)
    vol_anual = (var ** 0.5) * (252.0 ** 0.5)
    f_vol = 1.0 / (1.0 + vol_anual * 4.0)
    return round(tendencia, 4), round(f_vol, 4)


def snapshots_mensais_brutos(
    db_path: str,
    tickers: Sequence[str],
    dividendos: Sequence[Dict[str, Any]],
    perenidades: Dict[str, float],
    incluir_proventos: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """Snapshots mensais do COTAHIST no formato de fundamentos.

    Cada snapshot carrega `preco` (bruto do ultimo pregao do mes, o
    nivel real para DY), `preco_ajustado` (serie tratada, so para
    tendencia/volatilidade) e metricas diarias point-in-time
    (`preco_tendencia_diaria`, `volatilidade_diaria`). Ticker sem dado
    no banco fica fora -- ausencia declarada, nunca preco inventado.
    """
    div_por_ticker: Dict[str, List[Tuple[str, float]]] = {}
    for d in dividendos:
        div_por_ticker.setdefault(str(d["ticker"]).upper(), []).append(
            (str(d["data"])[:10], float(d.get("valor_por_cota") or 0.0)))

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    snapshots: List[Dict[str, Any]] = []
    eventos_total = {"provento": 0, "desdobramento": 0}
    fonte_nome = (
        "cotahist_b3_bruto_tratado"
        if incluir_proventos
        else "cotahist_b3_so_desdobramento"
    )
    try:
        for ticker in tickers:
            linhas = conn.execute(
                "SELECT data_pregao, fechamento FROM precos_brutos_b3 "
                "WHERE ticker = ? ORDER BY data_pregao",
                (ticker.upper(),)).fetchall()
            if not linhas:
                continue
            ajustados, eventos = ajustar_fechamentos(
                [(str(d), float(p)) for d, p in linhas],
                div_por_ticker.get(ticker.upper(), []),
                incluir_proventos=incluir_proventos,
            )
            for e in eventos:
                eventos_total[e["tipo"]] += 1
            por_mes: Dict[str, Tuple[str, float, float, int]] = {}
            for idx, ((data, bruto), (_, ajustado)) in enumerate(zip(linhas, ajustados)):
                por_mes[str(data)[:7]] = (str(data), float(bruto), ajustado, idx)
            for mes in sorted(por_mes):
                data, bruto, ajustado, idx = por_mes[mes]
                tend_d, vol_d = metricas_janela_diaria(ajustados, idx)
                snap: Dict[str, Any] = {
                    "ticker": ticker.upper(),
                    "data": data,
                    "preco": bruto,
                    "preco_ajustado": ajustado,
                    "perenidade": perenidades.get(ticker.upper(), 0.85),
                    "fonte_preco": fonte_nome,
                }
                if tend_d is not None and vol_d is not None:
                    snap["preco_tendencia_diaria"] = tend_d
                    snap["volatilidade_diaria"] = vol_d
                snapshots.append(snap)
    finally:
        conn.close()
    return snapshots, eventos_total
