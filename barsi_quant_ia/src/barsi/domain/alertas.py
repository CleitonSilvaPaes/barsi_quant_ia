"""Alertas inteligentes de tese e preco-teto (regras puras, testaveis).

Complementa o early_warning (noticias) com sinais da propria carteira:
- cruzou o preco-teto (margem ficou negativa) ou margem muito atrativa
- DY projetado abaixo do minimo Barsi (6%)
- concentracao excessiva num ativo
- FII sem rendimento ha mais de 45 dias (provento atrasado)
- queda de proventos recebidos nos ultimos 12m vs 12m anteriores
- data-com / pagamento de provento anunciado chegando: o scan das 9h
  avisa com antecedencia (janela de 7 dias), nao depois do ex
- FII: data-com esperada no ultimo pregao do mes (a deliberacao do
  rendimento cai no proprio dia, sem anuncio futuro com valor)
"""
import calendar
from dataclasses import dataclass
from datetime import date, timedelta

from barsi.domain.calendario_b3 import eh_dia_pregao
from typing import Any, Dict, List, Sequence


@dataclass
class Alerta:
    ticker: str
    tipo: str
    severidade: str  # INFO | ATENCAO | GRAVE
    mensagem: str


def avaliar_alertas(
    posicoes: Sequence[Dict[str, Any]],
    proventos: Sequence[Dict[str, Any]],
    hoje: date,
    anunciados: Sequence[Dict[str, Any]] = (),
) -> List[Alerta]:
    alertas: List[Alerta] = []
    patrimonio = sum(
        float(p.get("qtd") or 0) * float(p.get("preco") or 0.0) for p in posicoes)

    por_ticker: Dict[str, List[Dict[str, Any]]] = {}
    for d in proventos:
        por_ticker.setdefault(str(d["ticker"]).upper(), []).append(d)

    for p in posicoes:
        ticker = str(p["ticker"]).upper()
        preco = float(p.get("preco") or 0.0)
        margem = p.get("margem")
        div_proj = float(p.get("div_proj") or 0.0)
        qtd = float(p.get("qtd") or 0)

        if margem is not None and margem < 0:
            alertas.append(Alerta(
                ticker, "acima_do_teto", "ATENCAO",
                f"{ticker} acima do preco-teto (margem {margem:.1f}%): "
                "pausar aportes neste ativo."))
        elif margem is not None and margem >= 15:
            alertas.append(Alerta(
                ticker, "margem_atrativa", "INFO",
                f"{ticker} com margem de seguranca de {margem:.1f}%: "
                "janela atrativa para aporte."))
        if preco > 0 and div_proj > 0 and (div_proj / preco * 100) < 6.0:
            alertas.append(Alerta(
                ticker, "dy_abaixo_minimo", "ATENCAO",
                f"{ticker} com DY projetado de {div_proj / preco * 100:.1f}% "
                "(abaixo dos 6% do metodo): revisar tese."))
        if patrimonio > 0 and qtd * preco / patrimonio > 0.35:
            alertas.append(Alerta(
                ticker, "concentracao", "ATENCAO",
                f"{ticker} concentra {qtd * preco / patrimonio:.0%} da carteira: "
                "diversificar proximos aportes."))

        recebidos = por_ticker.get(ticker, [])
        if ticker.endswith("11") and recebidos:
            ultimo = max(date.fromisoformat(str(d["data"])[:10]) for d in recebidos)
            if hoje - ultimo > timedelta(days=45):
                alertas.append(Alerta(
                    ticker, "provento_atrasado", "GRAVE",
                    f"{ticker} sem rendimento ha {(hoje - ultimo).days} dias "
                    f"(ultimo em {ultimo.isoformat()}): verificar o fundo."))
        if recebidos:
            def soma(inicio: date, fim: date) -> float:
                return sum(float(d.get("valor") or 0.0) for d in recebidos
                           if inicio < date.fromisoformat(str(d["data"])[:10]) <= fim)
            ultimos = soma(hoje - timedelta(days=365), hoje)
            anteriores = soma(hoje - timedelta(days=730), hoje - timedelta(days=365))
            if anteriores >= 10.0 and ultimos < 0.8 * anteriores:
                alertas.append(Alerta(
                    ticker, "queda_proventos", "GRAVE",
                    f"Proventos de {ticker} cairam de R$ {anteriores:.2f} para "
                    f"R$ {ultimos:.2f} em 12m: possivel quebra de tese."))

    # Proventos anunciados: so tickers da carteira, janela curta.
    # tipo carrega a data para o dedupe (ticker+tipo) nao engolir o
    # proximo anuncio do mesmo ativo.
    qtd_por_ticker = {str(p["ticker"]).upper(): float(p.get("qtd") or 0)
                      for p in posicoes}
    for a in anunciados:
        ticker = str(a["ticker"]).upper()
        if ticker not in qtd_por_ticker:
            continue
        valor = float(a.get("valor_por_acao") or 0.0)
        tipo_prov = str(a.get("tipo") or "provento")
        estimado = qtd_por_ticker[ticker] * valor
        detalhe = f"R$ {valor:.4f}/acao"
        if estimado > 0:
            detalhe += f" (~R$ {estimado:.2f} na posicao atual)"
        data_com = a.get("data_com")
        if data_com:
            dc = date.fromisoformat(str(data_com)[:10])
            if hoje <= dc <= hoje + timedelta(days=7):
                dias = (dc - hoje).days
                quando = ("hoje" if dias == 0 else
                          f"em {dias} dia{'s' if dias > 1 else ''} "
                          f"({dc.isoformat()})")
                pagamento = a.get("data_pagamento")
                texto_pag = (f"pagamento em {pagamento}" if pagamento
                             else "pagamento ainda nao definido no anuncio")
                alertas.append(Alerta(
                    ticker, f"data_com_{dc.isoformat()}", "ATENCAO",
                    f"{ticker}: data-com {quando} para {tipo_prov} de "
                    f"{detalhe}, {texto_pag}. "
                    "Comprar so pelo provento nao cria valor: o preco "
                    "ajusta no ex."))
        data_pag = a.get("data_pagamento")
        if data_pag:
            dp = date.fromisoformat(str(data_pag)[:10])
            if hoje <= dp <= hoje + timedelta(days=2):
                quando = "hoje" if dp == hoje else f"em {dp.isoformat()}"
                alertas.append(Alerta(
                    ticker, f"pagamento_provento_{dp.isoformat()}", "INFO",
                    f"{ticker}: pagamento de {tipo_prov} {quando}, "
                    f"{detalhe}."))
    # FII: sem anuncio futuro com valor (deliberacao no dia), o aviso
    # e a data-com esperada no ultimo pregao do mes, declarada como
    # esperada -- nao e anuncio oficial.
    ultimo_dia = date(hoje.year, hoje.month,
                      calendar.monthrange(hoje.year, hoje.month)[1])
    while not eh_dia_pregao(ultimo_dia):
        ultimo_dia -= timedelta(days=1)
    if hoje <= ultimo_dia <= hoje + timedelta(days=7):
        com_anuncio = {str(a["ticker"]).upper() for a in anunciados
                       if str(a.get("data_com") or "")[:10]
                       == ultimo_dia.isoformat()}
        for ticker in qtd_por_ticker:
            if ticker.endswith("11") and ticker not in com_anuncio:
                dias = (ultimo_dia - hoje).days
                quando = ("hoje" if dias == 0 else
                          f"em {dias} dia{'s' if dias > 1 else ''} "
                          f"({ultimo_dia.isoformat()})")
                alertas.append(Alerta(
                    ticker, f"data_com_esperada_{ultimo_dia.isoformat()}",
                    "INFO",
                    f"{ticker}: data-com esperada {quando} (ultimo pregao "
                    "do mes, padrao mensal do fundo; valor so sai na "
                    "deliberacao do dia)."))
    return alertas
