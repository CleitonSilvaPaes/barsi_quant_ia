"""Treino validado do DSS com dados reais (universo Barsi via yfinance).

Coleta historico de proventos por cota e precos mensais, monta amostras
point-in-time (features so com o passado, rotulo = sustentacao nos 12m
seguintes) e avalia walk-forward contra o baseline trivial. Os pesos so
sao exportados se o modelo superar o baseline fora da amostra; caso
contrario o DSS continua em modo sombra com pesos antigos.

Uso: python -m barsi.training.treino_dss [--saida relatorio.json]
"""
import argparse
import json
from datetime import date
from typing import Any, Dict, List, Tuple

from barsi.training.point_in_time import (
    avaliar_limiares_veto,
    build_samples,
    curva_calibracao_dss,
    estudo_limiar_veto_aninhado,
    evaluate_walk_forward,
)

# Universo perene (B.E.S.T. + FIIs de papel/tijolo acompanhados).
UNIVERSO: Dict[str, float] = {
    # Acoes BR perenes (B.E.S.T. e afins)
    "BBAS3": 0.95, "ITUB4": 0.95, "BBDC4": 0.90, "SANB11": 0.90,
    "BBSE3": 0.92, "PSSA3": 0.88, "TAEE11": 0.92, "CMIG4": 0.85,
    "CPLE6": 0.85, "EGIE3": 0.88, "SAPR4": 0.90, "SBSP3": 0.85,
    "VIVT3": 0.88, "TIMS3": 0.80, "PETR4": 0.75, "VALE3": 0.70,
    "WEGE3": 0.85, "ABEV3": 0.85, "ITSA4": 0.90, "CXSE3": 0.88,
    "BBDC3": 0.90, "ITUB3": 0.95, "ELET3": 0.80, "TRPL4": 0.90,
    "CPFE3": 0.85, "NEOE3": 0.82, "CSMG3": 0.85, "SAPR11": 0.90,
    "KLBN11": 0.78, "SUZB3": 0.72, "GGBR4": 0.72, "CSNA3": 0.65,
    "USIM5": 0.60, "JBSS3": 0.70, "BRFS3": 0.68, "MRFG3": 0.65,
    "RADL3": 0.82, "HYPE3": 0.78, "FLRY3": 0.80, "ODPV3": 0.85,
    "RENT3": 0.78, "LREN3": 0.75, "MGLU3": 0.55, "VIIA3": 0.50,
    # FIIs papel/tijolo
    "MXRF11": 0.80, "KNCR11": 0.82, "HGCR11": 0.80, "XPLG11": 0.80,
    "HGLG11": 0.85, "KNRI11": 0.85, "VISC11": 0.78, "XPML11": 0.78,
    "BTLG11": 0.82, "BRCO11": 0.80, "PVBI11": 0.75, "RBRP11": 0.72,
    "IRDM11": 0.78, "VGIR11": 0.78, "CPTS11": 0.75, "DEVA11": 0.70,
    # Dividend payers americanos (sem sufixo .SA; ver coletar)
    "KO": 0.95, "PEP": 0.93, "PG": 0.94, "JNJ": 0.95, "MMM": 0.85,
    "T": 0.85, "VZ": 0.88, "XOM": 0.88, "CVX": 0.88, "WMT": 0.90,
    "MCD": 0.92, "HD": 0.88, "IBM": 0.85, "CSCO": 0.85, "INTC": 0.75,
    "PFE": 0.85, "MRK": 0.88, "ABT": 0.90, "CL": 0.92, "KMB": 0.90,
    "O": 0.90, "MAIN": 0.82, "ARCC": 0.80, "SCHD": 0.88,
}
# Tickers sem sufixo .SA no yfinance (bolsas americanas).
SEM_SUFIXO_SA = {"KO", "PEP", "PG", "JNJ", "MMM", "T", "VZ", "XOM", "CVX",
                 "WMT", "MCD", "HD", "IBM", "CSCO", "INTC", "PFE", "MRK",
                 "ABT", "CL", "KMB", "O", "MAIN", "ARCC", "SCHD"}


def _coletar_ticker(ticker: str) -> Tuple[List[Dict[str, Any]],
                                           List[Dict[str, Any]]]:
    """Dividendos e snapshots de um ticker; falha isolada por ticker."""
    import calendar

    import yfinance as yf

    dividendos: List[Dict[str, Any]] = []
    fundamentos: List[Dict[str, Any]] = []
    ativo = yf.Ticker(ticker if ticker in SEM_SUFIXO_SA else f"{ticker}.SA")
    try:
        divs = ativo.dividends
    except Exception:
        divs = None
    if divs is not None:
        for data, valor in divs.items():
            if float(valor) > 0:
                dividendos.append({
                    "ticker": ticker,
                    "data": data.date().isoformat(),
                    "valor_por_cota": float(valor),
                })
    try:
        hist = ativo.history(period="max", interval="1mo",
                             auto_adjust=False)
    except Exception:
        hist = None
    if hist is not None and not hist.empty:
        for data, linha in hist.iterrows():
            preco = float(linha.get("Close") or 0.0)
            if preco > 0:
                # A barra mensal vem datada no dia 1, mas o Close e
                # o fechamento do FIM do mes: datar no dia 1 vazava
                # ate 30 dias de futuro para a feature. A data
                # point-in-time honesta e o ultimo dia do mes.
                d = data.date()
                fim_mes = date(d.year, d.month,
                               calendar.monthrange(d.year, d.month)[1])
                fundamentos.append({
                    "ticker": ticker,
                    "data": fim_mes.isoformat(),
                    "preco": preco,
                    "perenidade": UNIVERSO.get(ticker, 0.85),
                })
    return dividendos, fundamentos


def coletar(tickers: List[str],
            max_workers: int = 8) -> Tuple[List[Dict[str, Any]],
                                           List[Dict[str, Any]]]:
    """Dividendos por cota + snapshots mensais de preco (point-in-time).

    Coleta em paralelo (rede e o gargalo: 84 tickers em sequencia),
    achatando na ordem de entrada: mesma saida, so mais rapido.
    """
    from concurrent.futures import ThreadPoolExecutor

    if max_workers <= 1 or len(tickers) <= 1:
        partes = [_coletar_ticker(t) for t in tickers]
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            partes = list(pool.map(_coletar_ticker, tickers))
    dividendos: List[Dict[str, Any]] = []
    fundamentos: List[Dict[str, Any]] = []
    for divs, funds in partes:
        dividendos.extend(divs)
        fundamentos.extend(funds)
    return dividendos, fundamentos

def datas_corte_mensais(inicio: date, fim: date) -> List[date]:
    datas = []
    ano, mes = inicio.year, inicio.month
    while (ano, mes) <= (fim.year, fim.month):
        datas.append(date(ano, mes, 1))
        mes += 1
        if mes > 12:
            ano, mes = ano + 1, 1
    return datas


def criterio_promocao(corrigido: Dict[str, Any],
                      vazado: Dict[str, Any]) -> Dict[str, Any]:
    """Criterio declarado ANTES de ver o numero do retreino corrigido.

    Promove o modelo com a data corrigida somente se, no walk-forward
    nas mesmas amostras: acuracia a no maximo 0,3 p.p. do baseline
    trivial, a no maximo 1,0 p.p. abaixo da variante com vazamento
    (empate honesto favorece o corrigido, porque o atual carrega
    vazamento) e AUC >= 0,70. Fora disso, producao fica como esta.
    """
    acc = float(corrigido.get("gbm_accuracy") or 0.0)
    base = float(corrigido.get("baseline_accuracy") or 1.0)
    acc_vaz = float(vazado.get("gbm_accuracy") or 0.0)
    auc = float(corrigido.get("gbm_auc") or 0.0)
    checagens = {
        "perto_do_baseline": acc >= base - 0.003,
        "nao_pior_que_vazado": acc >= acc_vaz - 0.010,
        "auc_minimo": auc >= 0.70,
    }
    return {"promover": all(checagens.values()), "checagens": checagens}


def criterio_features_diarias(diaria: Dict[str, Any],
                              mensal: Dict[str, Any]) -> Dict[str, Any]:
    """Criterio declarado ANTES de ver o numero das features diarias.

    Promove a variante diaria somente se, no walk-forward nas mesmas
    amostras: acuracia GBM acima do baseline trivial (estrito, sem
    empate), pelo menos 0,3 p.p. acima da variante mensal atual,
    AUC >= 0,70 e a no maximo 0,005 abaixo da AUC mensal. Fora
    disso, modelo, veto, feedback e inferencia mensal ficam como
    estao -- as tentativas anteriores (preco bruto, retreino
    corrigido) nao passaram e a trave nao se move depois do numero.
    """
    acc = float(diaria.get("gbm_accuracy") or 0.0)
    base = float(diaria.get("baseline_accuracy") or 1.0)
    acc_mensal = float(mensal.get("gbm_accuracy") or 0.0)
    auc = float(diaria.get("gbm_auc") or 0.0)
    auc_mensal = float(mensal.get("gbm_auc") or 0.0)
    checagens = {
        "bate_baseline": acc > base,
        "melhora_mensal": acc >= acc_mensal + 0.003,
        "auc_minimo": auc >= 0.70,
        "auc_nao_piora": auc >= auc_mensal - 0.005,
    }
    return {"promover": all(checagens.values()), "checagens": checagens}


def _variante_diaria(amostras_mensais, amostras_diarias):
    """Mesmas amostras mensais, so features 8/9 trocadas pelas diarias.

    Isola o efeito das features de preco: DY, payout, fundamentos e
    rotulo vem da variante mensal nas duas; a diaria so muda
    preco_tendencia/volatilidade (formula canonica, ajuste so por
    desdobramento). Retorna (mensais_comuns, diarias) alinhadas.
    """
    from dataclasses import replace

    diarias_por_chave = {(a.ticker, a.as_of, a.label): a
                         for a in amostras_diarias}
    mensais_comuns, variante = [], []
    for a in amostras_mensais:
        d = diarias_por_chave.get((a.ticker, a.as_of, a.label))
        if d is None:
            continue
        feats = list(a.features)
        feats[8] = d.features[8]
        feats[9] = d.features[9]
        mensais_comuns.append(a)
        variante.append(replace(a, features=feats))
    return mensais_comuns, variante


def _variante_vazada(snapshots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Reproduz o vazamento antigo: snapshot de fim de mes datado dia 1."""
    vazados = []
    for f in snapshots:
        g = dict(f)
        d = date.fromisoformat(g["data"])
        g["data"] = date(d.year, d.month, 1).isoformat()
        vazados.append(g)
    return vazados


def treinar_e_validar(db_bruto: str = None,
                      comparar_vazamento: bool = False,
                      incluir_proventos_bruto: bool = True,
                      avaliar_veto: bool = False,
                      comparar_diarias: bool = False,
                      calibrar_dss: bool = False,
                      comparar_rna: bool = False) -> Dict[str, Any]:
    dividendos, fundamentos = coletar(sorted(UNIVERSO))
    fundamentos_mensais = fundamentos
    eventos_bruto = None
    if db_bruto:
        # Features de preco dos tickers BR vem do bruto oficial tratado
        # (COTAHIST); americanos seguem no snapshot mensal. A fonte de
        # cada feature fica declarada no relatorio.
        from barsi.training.preco_bruto import snapshots_mensais_brutos
        br = sorted(t for t in UNIVERSO if t not in SEM_SUFIXO_SA)
        snaps, eventos_bruto = snapshots_mensais_brutos(
            db_bruto, br, dividendos, UNIVERSO,
            incluir_proventos=incluir_proventos_bruto,
        )
        com_bruto = {s["ticker"] for s in snaps}
        fundamentos = [f for f in fundamentos
                       if f["ticker"] not in com_bruto] + snaps
    from barsi.training.cvm_fundamentos import coletar_fundamentos_cvm
    fundamentos_cvm = coletar_fundamentos_cvm()
    snapshots_preco = fundamentos
    fundamentos = fundamentos + fundamentos_cvm
    cortes = datas_corte_mensais(date(2011, 1, 1), date(2025, 12, 1))
    amostras = build_samples(dividendos, fundamentos, cortes)
    resultado = evaluate_walk_forward(amostras, n_janelas=4)
    if avaliar_veto:
        resultado["avaliacao_veto"] = avaliar_limiares_veto(amostras, n_janelas=4)
        resultado["estudo_limiar_veto"] = estudo_limiar_veto_aninhado(
            amostras, n_janelas=4)
    if calibrar_dss:
        # So leitura do score: nao promove modelo, nao muda veto.
        resultado["calibracao_dss"] = curva_calibracao_dss(
            amostras, n_janelas=4)
    if comparar_rna:
        # Estudo 3.5: RNA "na unha" contra GBM e baseline nas mesmas
        # amostras/janelas. Criterio declarado em rna_na_unha; passar
        # so candidata a shadow, nao troca modelo nem veto aqui.
        from barsi.training.rna_na_unha import comparar_rna_gbm
        resultado["comparacao_rna"] = comparar_rna_gbm(amostras, n_janelas=4)
    if comparar_vazamento:
        # Mesmas amostras, features da variante com a data vazada
        # (snapshot de fim de mes datado no dia 1, como era).
        amostras_vaz = build_samples(
            dividendos, _variante_vazada(snapshots_preco) + fundamentos_cvm,
            cortes)
        comuns = {(a.ticker, a.as_of, a.label) for a in amostras} & \
                 {(a.ticker, a.as_of, a.label) for a in amostras_vaz}
        corr = [a for a in amostras
                if (a.ticker, a.as_of, a.label) in comuns]
        vaz = [a for a in amostras_vaz
               if (a.ticker, a.as_of, a.label) in comuns]
        res_corr = evaluate_walk_forward(corr, n_janelas=4)
        res_vaz = evaluate_walk_forward(vaz, n_janelas=4)
        resultado["comparacao_data"] = {
            "amostras_comuns": len(comuns),
            "corrigido": res_corr,
            "vazado": res_vaz,
            "criterio": criterio_promocao(res_corr, res_vaz),
        }
    if comparar_diarias:
        # Estudo de features diarias: mesmas amostras BR mensais,
        # trocando so preco_tendencia/volatilidade pela formula
        # diaria canonica (COTAHIST, ajuste so por desdobramento --
        # provento no retorno duplicaria a tendencia de proventos).
        if not db_bruto:
            resultado["comparacao_diarias"] = {
                "motivo": "--comparar-features-diarias exige --db-bruto"}
        else:
            from barsi.training.preco_bruto import snapshots_mensais_brutos
            br = sorted(tk for tk in UNIVERSO if tk not in SEM_SUFIXO_SA)
            snaps_d, eventos_d = snapshots_mensais_brutos(
                db_bruto, br, dividendos, UNIVERSO,
                incluir_proventos=False)
            com_bruto_d = {s["ticker"] for s in snaps_d}
            amostras_mensais = [a for a in build_samples(
                dividendos, fundamentos_mensais + fundamentos_cvm, cortes)
                if a.ticker in com_bruto_d]
            amostras_diarias = build_samples(
                dividendos, snaps_d + fundamentos_cvm, cortes)
            mensais_comuns, variante_d = _variante_diaria(
                amostras_mensais, amostras_diarias)
            res_mensal = evaluate_walk_forward(mensais_comuns, n_janelas=4)
            res_diaria = evaluate_walk_forward(variante_d, n_janelas=4)
            resultado["comparacao_diarias"] = {
                "amostras_comuns": len(mensais_comuns),
                "tickers": sorted({a.ticker for a in mensais_comuns}),
                "rotulos_positivos": round(
                    sum(a.label for a in mensais_comuns)
                    / len(mensais_comuns), 4) if mensais_comuns else None,
                "mensal": res_mensal,
                "diaria": res_diaria,
                "criterio": criterio_features_diarias(res_diaria, res_mensal),
                "eventos_corporativos_tratados": eventos_d,
                "fonte_diaria": "cotahist_b3_so_desdobramento_formula_canonica",
            }
    resultado["dividendos_coletados"] = len(dividendos)
    resultado["snapshots_preco"] = len(fundamentos) - len(fundamentos_cvm)
    resultado["fundamentos_cvm"] = len(fundamentos_cvm)
    resultado["fonte_precos_br"] = (
        ("cotahist_b3_bruto_tratado" if incluir_proventos_bruto else "cotahist_b3_so_desdobramento")
        if db_bruto
        else "snapshot_mensal"
    )
    if eventos_bruto is not None:
        resultado["eventos_corporativos_tratados"] = eventos_bruto
    resultado["tickers"] = sorted({a.ticker for a in amostras})
    if amostras:
        resultado["rotulos_positivos"] = round(
            sum(a.label for a in amostras) / len(amostras), 4)
        resultado["periodo"] = [min(a.as_of for a in amostras).isoformat(),
                                max(a.as_of for a in amostras).isoformat()]
    aprovado = (
        resultado.get("janelas", 0) > 0
        and resultado.get("gbm_accuracy", 0) > resultado.get("baseline_accuracy", 1)
    )
    resultado["aprovado_para_producao"] = bool(aprovado)
    if aprovado:
        from sklearn.ensemble import HistGradientBoostingClassifier
        modelo = HistGradientBoostingClassifier(max_iter=200, random_state=42)
        modelo.fit([a.features for a in amostras], [a.label for a in amostras])
        resultado["gbm_modelo"] = exportar_gbm(modelo)
    return resultado


def exportar_gbm(modelo) -> Dict[str, Any]:
    """Serializa as arvores do HistGBM para inferencia sem sklearn."""
    arvores = []
    for preditores in modelo._predictors:
        for preditor in preditores:
            nos = []
            for no in preditor.nodes:
                nos.append({
                    "value": float(no["value"]),
                    "is_leaf": bool(no["is_leaf"]),
                    "feature_idx": int(no["feature_idx"]),
                    "threshold": float(no["num_threshold"]),
                    "left": int(no["left"]),
                    "right": int(no["right"]),
                })
            arvores.append({"nodes": nos})
    return {
        "baseline_prediction": float(modelo._baseline_prediction.ravel()[0]),
        "trees": arvores,
        "features": ["payout", "dy", "divida", "roe", "perenidade",
                     "anos_pagando", "tendencia", "regularidade",
                     "preco_tendencia", "volatilidade", "sem_corte"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--saida", default=None, help="arquivo JSON do relatorio")
    parser.add_argument("--db-bruto", default=None,
                        help="SQLite com precos_brutos_b3 (COTAHIST) para "
                             "features de preco dos tickers BR")
    parser.add_argument("--comparar-vazamento", action="store_true",
                        help="walk-forward da variante com data vazada "
                             "nas mesmas amostras + criterio de promocao")
    parser.add_argument("--so-desdobramento", action="store_true",
                        help="no COTAHIST, ajusta so desdobramentos (sem provento "
                             "no retorno) e calcula metricas em janela diaria")
    parser.add_argument("--avaliar-veto", action="store_true",
                        help="avalia grade de limiares de veto fora da amostra")
    parser.add_argument("--calibrar-dss", action="store_true",
                        help="curva de calibracao do score GBM fora da "
                             "amostra (faixas fixas, sem promover modelo "
                             "nem mudar o veto)")
    parser.add_argument("--comparar-features-diarias", action="store_true",
                        help="compara features diarias canonicas contra "
                             "mensais nas mesmas amostras BR (exige --db-bruto)")
    parser.add_argument("--comparar-rna", action="store_true",
                        help="estudo 3.5: RNA na unha contra GBM e baseline "
                             "nas mesmas amostras/janelas (criterio em "
                             "rna_na_unha; nao promove nem muda o veto)")
    args = parser.parse_args()
    resultado = treinar_e_validar(
        db_bruto=args.db_bruto,
        comparar_vazamento=args.comparar_vazamento,
        incluir_proventos_bruto=not args.so_desdobramento,
        avaliar_veto=args.avaliar_veto,
        calibrar_dss=args.calibrar_dss,
        comparar_diarias=args.comparar_features_diarias,
        comparar_rna=args.comparar_rna,
    )
    texto = json.dumps(resultado, ensure_ascii=False, indent=2)
    print(texto)
    if args.saida:
        with open(args.saida, "w", encoding="utf-8") as f:
            f.write(texto)


if __name__ == "__main__":
    main()
