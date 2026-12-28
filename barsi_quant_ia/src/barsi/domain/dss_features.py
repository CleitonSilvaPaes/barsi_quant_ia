"""Features reais de inferencia do DSS a partir do historico local.

O GBM em producao foi treinado (walk-forward) com 11 features, mas na
inferencia varias entravam neutras (tendencia, regularidade,
anos_pagando, preco_tendencia, volatilidade, sem_corte), deixando os
scores parecidos entre ativos. Este modulo calcula essas features dos
dados reais ja gravados na TV Box:

- dividends_received (proventos B3, valor POR COTA -- o valor total
  depende da quantidade em carteira e distorceria a tendencia);
- price_history (pregoes diarios, reamostrados para fechamento mensal
  para casar com a escala dos snapshots mensais do treino).

As definicoes espelham training/point_in_time.py. Feature sem dado
suficiente e OMITIDA do dict (o scorer usa o neutro declarado), nunca
inventada. Payout/ROE/divida-EBITDA vem de fundamentos_cvm (CVM
point-in-time persistida localmente), campo a campo: o ITR trimestral
traz ROE/LPA frescos, o DFP anual traz divida/EBITDA -- o merge pega o
valor nao-nulo mais recente de cada campo, como no treino.
"""
import sqlite3
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

Registro = Tuple[date, float]  # (data, valor_por_cota ou preco)


def _soma(registros: Sequence[Registro], inicio: date, fim: date) -> float:
    return sum(v for d, v in registros if inicio < d <= fim)


# Coeficiente da volatilidade diaria casado com a escala mensal do
# treino atual: la, f_vol = 1/(1 + 10*sd_mensal) e sd_mensal ~=
# vol_anual/sqrt(12), logo o equivalente diario e 10/sqrt(12) sobre a
# volatilidade anualizada. A formula anterior do treino diario usava
# 4,0 -- escala ~38% mais punitiva que a da inferencia mensal, ou
# seja, treino e inferencia mediam coisas diferentes.
COEF_VOL_DIARIA = 10.0 / (12.0 ** 0.5)


def metricas_preco_diarias(
    fechamentos: Sequence[float],
    janela_pregoes: int = 252,
) -> Tuple[Optional[float], Optional[float]]:
    """Tendencia 12m e volatilidade em janela diaria (formula canonica).

    Unica definicao para treino (snapshots COTAHIST) e inferencia
    (price_history diario): mesma serie de fechamentos ajustados so
    por desdobramento entra, mesmos numeros saem. Exige ao menos 60
    pregoes; sem isso retorna (None, None) -- neutro declarado, nunca
    inventado. Tendencia = razao para ~252 pregoes atras, teto 2,
    dividida por 2, como a mensal. Volatilidade = desvio dos retornos
    diarios da janela, anualizado por sqrt(252), mapeado por
    1/(1 + COEF_VOL_DIARIA * vol_anual).
    """
    serie = [float(p) for p in fechamentos if p and float(p) > 0]
    if len(serie) < 60:
        return None, None
    janela = serie[-(janela_pregoes + 1):]
    p_atual, p_inicio = janela[-1], janela[0]
    if p_inicio <= 0:
        return None, None
    tendencia = min(max(p_atual / p_inicio, 0.0), 2.0) / 2.0
    retornos = [janela[i] / janela[i - 1] - 1.0
                for i in range(1, len(janela)) if janela[i - 1] > 0]
    if not retornos:
        return round(tendencia, 4), None
    media = sum(retornos) / len(retornos)
    var = sum((r - media) ** 2 for r in retornos) / len(retornos)
    vol_anual = (var ** 0.5) * (252.0 ** 0.5)
    f_vol = 1.0 / (1.0 + COEF_VOL_DIARIA * vol_anual)
    return round(tendencia, 4), round(f_vol, 4)


def extras_de_historico(
    proventos: Sequence[Registro],
    precos: Sequence[Registro],
    hoje: date,
    usar_preco_diario: bool = False,
) -> Dict[str, float]:
    """Extras do DSS calculados do historico real ate `hoje` (puro).

    `usar_preco_diario` troca tendencia/volatilidade mensais pela
    formula diaria canonica (`metricas_preco_diarias`, a mesma do
    treino). Padrao False: o modelo em producao foi treinado na
    escala mensal e a inferencia nao muda de escala sem promocao
    aprovada no criterio do estudo de features diarias.
    """
    extras: Dict[str, float] = {}
    divs = sorted((d, v) for d, v in proventos if d <= hoje and v > 0)
    ano = timedelta(days=365)

    if divs:
        passado = _soma(divs, hoje - ano, hoje)
        anterior = _soma(divs, hoje - 2 * ano, hoje - ano)
        if anterior > 0 and passado > 0:
            extras["tendencia"] = min(max(passado / anterior, 0.0), 2.0) / 2.0
        meses = {(d.year, d.month) for d, _ in divs if hoje - ano < d <= hoje}
        if meses:
            extras["regularidade"] = min(len(meses) / 12.0, 1.0)
        extras["anos_pagando"] = float(len({d.year for d, _ in divs}))
        # Corte historico: alguma janela de 12m caiu >20% vs a anterior?
        # Janela sem registro (ativo nao detido) nao conta como corte.
        sem_corte = 1.0
        for offset in range(1, 6):
            fim = hoje - ano * (offset - 1)
            soma = _soma(divs, fim - ano, fim)
            soma_ant = _soma(divs, fim - 2 * ano, fim - ano)
            if soma_ant > 0 and soma > 0 and soma < 0.8 * soma_ant:
                sem_corte = 0.0
                break
        extras["sem_corte"] = sem_corte

    if usar_preco_diario:
        diarios = [p for d, p in sorted(precos) if d <= hoje and p > 0]
        tend_d, vol_d = metricas_preco_diarias(diarios)
        if tend_d is not None and vol_d is not None:
            extras["preco_tendencia"] = tend_d
            extras["volatilidade"] = vol_d
            return extras
        # Sem pregoes suficientes cai para a mensal abaixo, declarada
        # pela ausencia da diaria -- nunca numero inventado.

    # Preco: fechamento mensal (ultimo pregao de cada mes), como no treino.
    mensais: Dict[Tuple[int, int], Registro] = {}
    for d, p in sorted(precos):
        if d <= hoje and p > 0:
            mensais[(d.year, d.month)] = (d, p)
    serie = [mensais[k] for k in sorted(mensais)]
    if len(serie) >= 13:
        p_atual, p_12m = serie[-1][1], serie[-13][1]
        if p_12m > 0:
            extras["preco_tendencia"] = min(max(p_atual / p_12m, 0.0), 2.0) / 2.0
        retornos = [
            serie[i][1] / serie[i - 1][1] - 1.0
            for i in range(len(serie) - 12, len(serie))
            if serie[i - 1][1] > 0
        ]
        if retornos:
            media = sum(retornos) / len(retornos)
            var = sum((r - media) ** 2 for r in retornos) / len(retornos)
            extras["volatilidade"] = 1.0 / (1.0 + (var ** 0.5) * 10.0)
    return extras


def extras_de_fundamentos(
    registros: Sequence[Tuple[str, Any, Any, Any]], hoje: date
) -> Dict[str, float]:
    """Extras payout/ROE/divida dos fundamentos CVM ate `hoje` (puro).

    registros: (data_publicacao, roe, lucro_por_acao, deb_ebitda).
    Campo a campo, vale o nao-nulo mais recente ja publicado; registro
    com data futura (ainda nao publico) e ignorado -- point-in-time.
    """
    extras: Dict[str, float] = {}
    for data_pub, roe, lucro, deb in sorted(registros):
        if date.fromisoformat(str(data_pub)[:10]) > hoje:
            continue
        if roe is not None:
            extras["roe"] = float(roe)
        # Guarda de sanidade: LPA absurdo (ex.: acoes em milhar na fonte,
        # caso real de 1000x) e omitido -- neutro declarado, nao distorce.
        if lucro and abs(float(lucro)) <= 100.0:
            extras["lucro_estimado"] = float(lucro)
        if deb is not None:
            extras["deb_ebitda"] = float(deb)
    return extras


def carregar_extras(db_path: str, ticker: str) -> Dict[str, float]:
    """Le historico local + fundamentos CVM do SQLite.

    Qualquer falha (banco/tabela ausente, ex.: testes) retorna o que
    conseguiu ler -- na pior hipotese {} -- e o scorer segue com os
    neutros declarados para o que faltar.
    """
    extras: Dict[str, float] = {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            proventos: List[Registro] = [
                (date.fromisoformat(str(d)[:10]), float(v or 0.0))
                for d, v in conn.execute(
                    "SELECT data_pagamento, valor_por_cota"
                    " FROM dividends_received WHERE ticker = ?",
                    (ticker.upper(),),
                )
            ]
            precos: List[Registro] = [
                (date.fromisoformat(str(d)[:10]), float(p))
                for d, p in conn.execute(
                    "SELECT data_pregao, preco_fechamento"
                    " FROM price_history WHERE ticker = ?"
                    " ORDER BY data_pregao",
                    (ticker.upper(),),
                )
            ]
            try:
                fundamentos = conn.execute(
                    "SELECT data_publicacao, roe, lucro_por_acao, deb_ebitda"
                    " FROM fundamentos_cvm WHERE ticker = ?"
                    " ORDER BY data_publicacao",
                    (ticker.upper(),),
                ).fetchall()
            except Exception:
                fundamentos = []  # tabela ainda nao criada (deploy parcial)
        finally:
            conn.close()
    except Exception:
        return {}
    hoje = date.today()
    extras.update(extras_de_historico(proventos, precos, hoje))
    extras.update(extras_de_fundamentos(fundamentos, hoje))
    return extras
