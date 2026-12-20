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
inventada. Payout/ROE/divida-EBITDA seguem neutros: dependem de
fundamentos CVM que ainda nao sao persistidos localmente.
"""
import sqlite3
from datetime import date, timedelta
from typing import Any, Dict, List, Sequence, Tuple

Registro = Tuple[date, float]  # (data, valor_por_cota ou preco)


def _soma(registros: Sequence[Registro], inicio: date, fim: date) -> float:
    return sum(v for d, v in registros if inicio < d <= fim)


def extras_de_historico(
    proventos: Sequence[Registro],
    precos: Sequence[Registro],
    hoje: date,
) -> Dict[str, float]:
    """Extras do DSS calculados do historico real ate `hoje` (puro)."""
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


def carregar_extras(db_path: str, ticker: str) -> Dict[str, float]:
    """Le dividends_received + price_history do SQLite local.

    Qualquer falha (banco/tabela ausente, ex.: testes) retorna {} e o
    scorer segue com os neutros declarados.
    """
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
        finally:
            conn.close()
    except Exception:
        return {}
    return extras_de_historico(proventos, precos, date.today())
