"""Dataset point-in-time + validacao walk-forward (PR 4 da auditoria).

Substitui as amostras inventadas por amostras construidas de registros
reais com disciplina temporal:

- Cada amostra tem uma data de corte (`as_of`). As features usam SOMENTE
  informacao conhecida ate essa data (sem vazamento do futuro).
- O rotulo olha os 12 meses SEGUINTES: o dividendo se sustentou?
  (soma dos proventos nos 12m seguintes >= 80% da soma dos 12m anteriores)
- A validacao e walk-forward: treina no passado, testa no futuro, em
  janelas moveis. Nada de acuracia medida nos dados de treino.

Os registros de entrada sao dicts simples, vindos do SQLite/OFX/B3:
  dividendos: [{"ticker": str, "data": "YYYY-MM-DD", "valor_por_cota": float}]
  fundamentos: [{"ticker": str, "data": "YYYY-MM-DD", "roe": float|None,
                 "deb_ebitda": float|None, "lucro_por_acao": float|None,
                 "preco": float|None, "perenidade": float}]
"""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from barsi.domain.payout_scorer import payout_feature


def _parse(d: str) -> date:
    return date.fromisoformat(str(d)[:10])


@dataclass
class Sample:
    ticker: str
    as_of: date
    features: List[float]
    label: int  # 1 = dividendo sustentado nos 12m seguintes
    missing: List[str]


def _soma_proventos(divs: Sequence[Dict[str, Any]], inicio: date, fim: date) -> float:
    return sum(
        float(d.get("valor_por_cota") or 0.0)
        for d in divs
        if inicio < _parse(d["data"]) <= fim
    )


def _fundamento_em(
    fundamentos: Sequence[Dict[str, Any]], as_of: date
) -> Optional[Dict[str, Any]]:
    """Ultimo fundamento conhecido ate as_of (point-in-time, sem futuro)."""
    candidatos = sorted(
        (f for f in fundamentos if _parse(f["data"]) <= as_of),
        key=lambda f: _parse(f["data"]))
    if not candidatos:
        return None
    # Mescla campo a campo: preco vem de snapshot mensal, ROE/LPA do DFP
    # anual; o mais recente de cada campo vence, sem usar o futuro.
    mesclado: Dict[str, Any] = {}
    for f in candidatos:
        for chave, valor in f.items():
            if valor is not None:
                mesclado[chave] = valor
    return mesclado


def build_samples(
    dividendos: Sequence[Dict[str, Any]],
    fundamentos: Sequence[Dict[str, Any]],
    datas_corte: Sequence[date],
    horizonte_dias: int = 365,
    limiar_sustentacao: float = 0.80,
) -> List[Sample]:
    """Constroi amostras (features em as_of, rotulo nos 12m seguintes).

    Amostras sem historico anterior de proventos ou sem janela futura
    completa nos registros sao descartadas -- nunca rotuladas no chute.

    Otimizacao (2027-01-01): datas parseadas uma vez, somas de janela
    por bisect na fatia e fundamento mesclado incrementalmente,
    em vez de reescanear e reparsear tudo a cada corte (11,8 s para
    14 mil amostras no host; na caixa era multiplo disso). Mesmas
    formulas, ordem de soma e arredondamento: amostras identicas
    as da versao sequencial.
    """
    por_ticker_div: Dict[str, List[Dict[str, Any]]] = {}
    for d in dividendos:
        por_ticker_div.setdefault(str(d["ticker"]).upper(), []).append(d)
    por_ticker_fund: Dict[str, List[Dict[str, Any]]] = {}
    for f in fundamentos:
        por_ticker_fund.setdefault(str(f["ticker"]).upper(), []).append(f)

    cortes = sorted(datas_corte)
    amostras: List[Sample] = []
    for ticker, divs in sorted(por_ticker_div.items()):
        if not divs:
            continue
        # Proventos ordenados uma vez: datas, valores e prefixo.
        pares = sorted((_parse(d["data"]),
                        float(d.get("valor_por_cota") or 0.0))
                       for d in divs)
        datas_div = [d for d, _ in pares]
        valores_div = [v for _, v in pares]
        ultima_data = datas_div[-1]
        # Primeiro provento de cada ano (feature anos_pagando).
        anos_inicio: List[date] = []
        anos_vistos = set()
        for d in datas_div:
            if d.year not in anos_vistos:
                anos_vistos.add(d.year)
                anos_inicio.append(d)

        def soma(inicio: date, fim: date) -> float:
            """Soma em (inicio, fim], mesma janela e ordem de
            _soma_proventos: fatia somada na ordem cronologica,
            resultado identico bit a bit ao sequencial."""
            return sum(valores_div[bisect_right(datas_div, inicio):
                                   bisect_right(datas_div, fim)])

        # Fundamentos ordenados uma vez; mescla campo a campo avanca
        # com o corte (cortes crescentes), sem futuro.
        funds = sorted(por_ticker_fund.get(ticker, []),
                       key=lambda f: _parse(f["data"]))
        datas_fund = [_parse(f["data"]) for f in funds]
        precos = sorted(
            (_parse(f["data"]),
             float(f.get("preco_ajustado") or f["preco"]))
            for f in funds if f.get("preco"))
        datas_preco = [d for d, _ in precos]
        fund_mesclado: Dict[str, Any] = {}
        idx_fund = 0

        for as_of in cortes:
            # Janela futura precisa estar coberta pelos registros.
            if as_of + timedelta(days=horizonte_dias) > ultima_data + timedelta(days=31):
                continue
            passado = soma(as_of - timedelta(days=horizonte_dias), as_of)
            if passado <= 0:
                continue
            futuro = soma(as_of, as_of + timedelta(days=horizonte_dias))
            label = 1 if futuro >= limiar_sustentacao * passado else 0

            while idx_fund < len(funds) and datas_fund[idx_fund] <= as_of:
                for chave, valor in funds[idx_fund].items():
                    if valor is not None:
                        fund_mesclado[chave] = valor
                idx_fund += 1
            fund = fund_mesclado
            missing: List[str] = []

            lucro = fund.get("lucro_por_acao")
            if lucro:
                f_payout = payout_feature(passado / float(lucro))
            else:
                f_payout = 0.5
                missing.append("lucro_por_acao")

            preco = fund.get("preco")
            if preco:
                f_dy = min(passado / float(preco), 0.15) / 0.15
            else:
                f_dy = 0.5
                missing.append("preco")

            deb = fund.get("deb_ebitda")
            if deb is not None:
                f_debt = 1.0 / (1.0 + max(float(deb), 0.0))
            else:
                f_debt = 0.5
                missing.append("deb_ebitda")

            roe = fund.get("roe")
            if roe is not None:
                f_roe = min(max(float(roe), 0.0), 0.30) / 0.30
            else:
                f_roe = 0.5
                missing.append("roe")

            f_perenidade = float(fund.get("perenidade", 0.85))
            anos = bisect_right(anos_inicio, as_of)
            f_anos = min(anos / 10.0, 1.0)

            anterior = soma(
                as_of - timedelta(days=2 * horizonte_dias),
                as_of - timedelta(days=horizonte_dias))
            if anterior > 0:
                f_tendencia = min(max(passado / anterior, 0.0), 2.0) / 2.0
            else:
                f_tendencia = 0.5
            ini_mes = bisect_right(
                datas_div, as_of - timedelta(days=horizonte_dias))
            fim_mes = bisect_right(datas_div, as_of)
            meses = {(d.year, d.month)
                     for d in datas_div[ini_mes:fim_mes]}
            f_regularidade = min(len(meses) / 12.0, 1.0)

            if (
                fund.get("preco_tendencia_diaria") is not None
                and fund.get("volatilidade_diaria") is not None
            ):
                f_preco_tendencia = float(fund["preco_tendencia_diaria"])
                f_volatilidade = float(fund["volatilidade_diaria"])
            else:
                n_precos = bisect_right(datas_preco, as_of)
                if n_precos >= 13:
                    p_atual = precos[n_precos - 1][1]
                    p_12m = precos[n_precos - 13][1]
                    f_preco_tendencia = min(max(p_atual / p_12m, 0.0), 2.0) / 2.0 if p_12m else 0.5
                    retornos = [precos[i][1] / precos[i - 1][1] - 1.0
                                for i in range(max(1, n_precos - 12), n_precos)
                                if precos[i - 1][1] > 0]
                    if retornos:
                        media = sum(retornos) / len(retornos)
                        var = sum((r - media) ** 2 for r in retornos) / len(retornos)
                        f_volatilidade = 1.0 / (1.0 + (var ** 0.5) * 10.0)
                    else:
                        f_volatilidade = 0.5
                else:
                    f_preco_tendencia = 0.5
                    f_volatilidade = 0.5

            f_sem_corte = 1.0
            for ano_offset in range(1, 6):
                fim_janela = as_of - timedelta(days=horizonte_dias * (ano_offset - 1))
                soma_j = soma(fim_janela - timedelta(days=horizonte_dias), fim_janela)
                soma_ant = soma(
                    fim_janela - timedelta(days=2 * horizonte_dias),
                    fim_janela - timedelta(days=horizonte_dias))
                if soma_ant > 0 and soma_j < 0.8 * soma_ant:
                    f_sem_corte = 0.0
                    break

            amostras.append(Sample(
                ticker=ticker,
                as_of=as_of,
                features=[round(f, 4) for f in
                          (f_payout, f_dy, f_debt, f_roe, f_perenidade, f_anos,
                           f_tendencia, f_regularidade,
                           f_preco_tendencia, f_volatilidade, f_sem_corte)],
                label=label,
                missing=missing,
            ))
    return amostras

def walk_forward_splits(
    samples: Sequence[Sample], n_janelas: int = 3
) -> List[Tuple[List[Sample], List[Sample]]]:
    """Janelas moveis: treina em tudo antes da janela, testa na janela.

    As amostras sao ordenadas por as_of; cada janela de teste e um bloco
    contiguo no futuro do treino correspondente. Sem embaralhar: tempo
    nao se embaralha.
    """
    ordenadas = sorted(samples, key=lambda s: (s.as_of, s.ticker))
    if len(ordenadas) < n_janelas + 1:
        return []
    tamanho = len(ordenadas) // (n_janelas + 1)
    splits = []
    for i in range(n_janelas):
        corte = tamanho * (i + 1)
        treino = ordenadas[:corte]
        teste = ordenadas[corte:corte + tamanho] if i < n_janelas - 1 else ordenadas[corte:]
        if treino and teste and max(s.as_of for s in treino) <= min(s.as_of for s in teste):
            splits.append((treino, teste))
    return splits


def evaluate_walk_forward(samples: Sequence[Sample], n_janelas: int = 3) -> Dict[str, Any]:
    """Avalia regressao logistica fora da amostra, janela a janela.

    Retorna acuracia/log-loss MEDIOS de teste e o baseline trivial
    (prever sempre a classe majoritaria do treino). Se o modelo nao
    supera o baseline, ele nao aprendeu nada -- e isso fica visivel.
    """
    import math

    splits = walk_forward_splits(samples, n_janelas=n_janelas)
    if not splits:
        return {"janelas": 0, "motivo": "amostras insuficientes para walk-forward"}

    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score

    accs, losses, base_accs, aucs = [], [], [], []
    accs_gbm, aucs_gbm = [], []
    for treino, teste in splits:
        X_tr = [s.features for s in treino]
        y_tr = [s.label for s in treino]
        X_te = [s.features for s in teste]
        y_te = [s.label for s in teste]
        if len(set(y_tr)) < 2:
            continue
        modelo = LogisticRegression(max_iter=1000, C=1.0, class_weight="balanced")
        modelo.fit(X_tr, y_tr)
        probs = modelo.predict_proba(X_te)[:, list(modelo.classes_).index(1)]
        if len(set(y_te)) == 2:
            aucs.append(roc_auc_score(y_te, probs))
        gbm = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05,
                                             max_depth=3, random_state=42)
        gbm.fit(X_tr, y_tr)
        probs_gbm = gbm.predict_proba(X_te)[:, list(gbm.classes_).index(1)]
        accs_gbm.append(sum((p >= 0.5) == y for p, y in zip(probs_gbm, y_te)) / len(y_te))
        if len(set(y_te)) == 2:
            aucs_gbm.append(roc_auc_score(y_te, probs_gbm))
        accs.append(sum((p >= 0.5) == y for p, y in zip(probs, y_te)) / len(y_te))
        eps = 1e-12
        losses.append(-sum(
            y * math.log(max(p, eps)) + (1 - y) * math.log(max(1 - p, eps))
            for p, y in zip(probs, y_te)) / len(y_te))
        maioria = 1 if sum(y_tr) * 2 >= len(y_tr) else 0
        base_accs.append(sum(y == maioria for y in y_te) / len(y_te))

    if not accs:
        return {"janelas": 0, "motivo": "treino com uma classe so em todas as janelas"}
    return {
        "janelas": len(accs),
        "amostras": len(samples),
        "test_accuracy": round(sum(accs) / len(accs), 4),
        "test_log_loss": round(sum(losses) / len(losses), 4),
        "baseline_accuracy": round(sum(base_accs) / len(base_accs), 4),
        "test_auc": round(sum(aucs) / len(aucs), 4) if aucs else None,
        "gbm_accuracy": round(sum(accs_gbm) / len(accs_gbm), 4) if accs_gbm else None,
        "gbm_auc": round(sum(aucs_gbm) / len(aucs_gbm), 4) if aucs_gbm else None,
        "evaluation_scope": "walk_forward_out_of_sample",
    }


def _probs_gbm_walk_forward(
    samples: Sequence[Sample], n_janelas: int = 4
) -> Tuple[List[float], List[int], int]:
    """Probabilidades GBM fora da amostra, janela a janela.

    Mesma configuracao da avaliacao walk-forward (200 arvores,
    learning_rate 0,05, profundidade 3, semente 42): treina no passado,
    pontua so a janela futura. Retorna (probs, rotulos, janelas validas).
    """
    splits = walk_forward_splits(samples, n_janelas=n_janelas)
    if not splits:
        return [], [], 0
    from sklearn.ensemble import HistGradientBoostingClassifier

    probs_all: List[float] = []
    y_all: List[int] = []
    janelas_validas = 0
    for treino, teste in splits:
        y_tr = [s.label for s in treino]
        if len(set(y_tr)) < 2:
            continue
        gbm = HistGradientBoostingClassifier(
            max_iter=200, learning_rate=0.05, max_depth=3, random_state=42
        )
        gbm.fit([s.features for s in treino], y_tr)
        probs = gbm.predict_proba([s.features for s in teste])[
            :, list(gbm.classes_).index(1)]
        probs_all.extend(float(p) for p in probs)
        y_all.extend(int(s.label) for s in teste)
        janelas_validas += 1
    return probs_all, y_all, janelas_validas


def avaliar_limiares_veto(
    samples: Sequence[Sample],
    limiares: Sequence[float] = (0.30, 0.35, 0.40, 0.45, 0.50),
    n_janelas: int = 3,
) -> Dict[str, Any]:
    """Avalia limiares de veto fora da amostra (custo de veto falso vs cortes evitados).

    Mede, para cada limiar t em `limiares` sobre a probabilidade GBM de
    sustentacao: quantos ativos seriam vetados (p < t), quantos cortes reais
    (label == 0) seriam evitados, quantos bons pagadores (label == 1) sofreriam
    veto falso e a precisao/recall da deteccao de cortes.
    """
    probs_all, y_all, janelas_validas = _probs_gbm_walk_forward(
        samples, n_janelas=n_janelas)

    if not probs_all:
        return {"janelas": 0, "limiares": []}

    total = len(y_all)
    total_cortes = sum(1 for y in y_all if y == 0)
    total_sustentou = total - total_cortes
    tabela: List[Dict[str, Any]] = []
    for t in limiares:
        vetados = sum(1 for p in probs_all if p < t)
        cortes_evitados = sum(1 for p, y in zip(probs_all, y_all) if p < t and y == 0)
        vetos_falsos = vetados - cortes_evitados
        acertos = sum(1 for p, y in zip(probs_all, y_all) if (1 if p >= t else 0) == y)
        tabela.append({
            "limiar": round(float(t), 4),
            "vetados": vetados,
            "cortes_evitados": cortes_evitados,
            "vetos_falsos": vetos_falsos,
            "precisao_corte": round(cortes_evitados / vetados, 4) if vetados else None,
            "recall_corte": round(cortes_evitados / total_cortes, 4) if total_cortes else None,
            "taxa_veto_falso": round(vetos_falsos / total_sustentou, 4) if total_sustentou else None,
            "acuracia": round(acertos / total, 4),
        })
    return {
        "janelas": janelas_validas,
        "amostras_teste": total,
        "total_cortes": total_cortes,
        "total_sustentou": total_sustentou,
        "limiares": tabela,
    }


# --- Calibracao do score (criterio declarado antes do numero) ---
#
# Pergunta: quando o DSS diz X%, com que frequencia o provento de fato
# sustentou fora da amostra? Faixas fixas declaradas antes de rodar,
# alinhadas as decisoes da tela (veto < 0,40, alerta 0,40-0,60, ALTA
# >= 0,70) e com resolucao no topo, onde a carteira vive (0,90/0,95):
#   [0, 0,20) [0,20, 0,40) [0,40, 0,60) [0,60, 0,70)
#   [0,70, 0,80) [0,80, 0,90) [0,90, 0,95) [0,95, 1,00]
# Por faixa: contagem, score medio e frequencia real de sustentacao.
# Resumo: ECE (erro medio ponderado |score medio - frequencia|) e
# Brier do modelo contra o Brier do trivial "sempre sustentou" (p=1).
# O estudo so ajusta a LEITURA do score na tela: nao muda limiar de
# veto (0,40 mantido pelo estudo proprio), nao promove modelo novo e
# nao retreina. Score alto so pode ser lido como certeza se a faixa do
# topo sustentar perto de 100% com contagem grande -- fora disso, a
# leitura honesta e "sem sinal de corte", com a frequencia real ao lado.
FAIXAS_CALIBRACAO = (0.0, 0.20, 0.40, 0.60, 0.70, 0.80, 0.90, 0.95, 1.0)


def _tabela_calibracao(
    probs: Sequence[float],
    labels: Sequence[int],
    faixas: Sequence[float] = FAIXAS_CALIBRACAO,
) -> Dict[str, Any]:
    """Curva de calibracao pura: faixa de score x frequencia real."""
    total = len(labels)
    tabela: List[Dict[str, Any]] = []
    ece = 0.0
    for inicio, fim in zip(faixas, faixas[1:]):
        # Ultima faixa fecha em 1,00 inclusive; as demais sao [inicio, fim).
        pares = [(p, y) for p, y in zip(probs, labels)
                 if inicio <= p < fim or (fim == 1.0 and p == 1.0)]
        n = len(pares)
        sustentou = sum(y for _, y in pares)
        score_medio = sum(p for p, _ in pares) / n if n else None
        frequencia = sustentou / n if n else None
        if n and total:
            ece += (n / total) * abs(score_medio - frequencia)
        tabela.append({
            "inicio": round(float(inicio), 4),
            "fim": round(float(fim), 4),
            "amostras": n,
            "sustentou": sustentou,
            "cortou": n - sustentou,
            "score_medio": round(score_medio, 4) if n else None,
            "frequencia_sustentacao": round(frequencia, 4) if n else None,
            "diferenca_pp": (round((frequencia - score_medio) * 100.0, 2)
                             if n else None),
        })
    brier = (sum((p - y) ** 2 for p, y in zip(probs, labels)) / total
             if total else None)
    # Trivial "sempre sustentou" (p = 1): Brier = frequencia de corte.
    brier_trivial = (sum(1 for y in labels if y == 0) / total
                     if total else None)
    return {
        "amostras_teste": total,
        "sustentou": sum(labels),
        "cortou": total - sum(labels),
        "frequencia_geral": round(sum(labels) / total, 4) if total else None,
        "score_medio_geral": (round(sum(probs) / total, 4)
                              if total else None),
        "ece": round(ece, 4) if total else None,
        "brier": round(brier, 4) if total else None,
        "brier_trivial_sempre_sustentou": (
            round(brier_trivial, 4) if total else None),
        "faixas": tabela,
    }


def curva_calibracao_dss(
    samples: Sequence[Sample],
    faixas: Sequence[float] = FAIXAS_CALIBRACAO,
    n_janelas: int = 4,
) -> Dict[str, Any]:
    """Calibracao do score GBM nas amostras walk-forward existentes.

    Probabilidades sempre fora da amostra (mesmas janelas e mesma
    configuracao da avaliacao/veto). Nao treina modelo de producao,
    nao muda limiar: so mede a leitura do score.
    """
    probs, labels, janelas = _probs_gbm_walk_forward(
        samples, n_janelas=n_janelas)
    if not probs:
        return {"janelas": 0, "faixas": [],
                "motivo": "amostras insuficientes para walk-forward"}
    resultado = _tabela_calibracao(probs, labels, faixas)
    resultado["janelas"] = janelas
    resultado["criterio"] = {
        "faixas": [float(f) for f in faixas],
        "probabilidades": "GBM walk-forward fora da amostra",
        "limiar_veto_mantido": 0.40,
        "promove_modelo": False,
    }
    return resultado


# --- Estudo do limiar de veto (criterio declarado antes do numero) ---
#
# Candidatos: 0,40 (veto atual) e 0,60 (faixa de alerta virando veto).
# A escolha entre eles usa SOMENTE as duas primeiras janelas
# walk-forward, com purge de 12 meses (rotulo da selecao conhecido
# antes de a avaliacao comecar); o julgamento usa as duas ultimas
# janelas, travadas. Nada de escolher limiar na amostra que julga.
#
# Metrica primaria: utilidade por 1.000 amostras =
#   cortes_evitados - 0,5 * vetos_falsos
# (evitar um corte vale dois vetos falsos: veto falso adia um aporte
# para outro candidato; corte nao evitado compra tese quebrada).
# Troca o limiar somente se TODAS valerem na avaliacao:
#   - a selecao escolheu o candidato diferente do atual;
#   - utilidade do candidato >= atual + 2,0 por 1.000 amostras;
#   - taxa de veto falso do candidato <= 15% dos que sustentaram;
#   - recall de corte do candidato >= atual + 5 p.p.
# Fora disso, producao fica como esta. Sensibilidade a lambda
# 0,25/1,0 e reportada, mas nao decide.
LIMIAR_VETO_ATUAL = 0.40
CANDIDATOS_VETO = (0.40, 0.60)
LAMBDA_VETO_FALSO = 0.5
MARGEM_UTILIDADE_VETO = 2.0  # por 1.000 amostras
TETO_TAXA_VETO_FALSO = 0.15
MARGEM_RECALL_VETO = 0.05


def _tabela_limiares(probs: Sequence[float], labels: Sequence[int],
                     candidatos: Sequence[float],
                     lam: float = LAMBDA_VETO_FALSO) -> List[Dict[str, Any]]:
    total = len(labels)
    total_cortes = sum(1 for y in labels if y == 0)
    total_sustentou = total - total_cortes
    tabela = []
    for t in candidatos:
        vetados = sum(1 for p in probs if p < t)
        cortes_evitados = sum(1 for p, y in zip(probs, labels)
                              if p < t and y == 0)
        vetos_falsos = vetados - cortes_evitados
        tabela.append({
            "limiar": round(float(t), 4),
            "vetados": vetados,
            "cortes_evitados": cortes_evitados,
            "vetos_falsos": vetos_falsos,
            "precisao_corte": round(cortes_evitados / vetados, 4) if vetados else None,
            "recall_corte": round(cortes_evitados / total_cortes, 4) if total_cortes else None,
            "taxa_veto_falso": round(vetos_falsos / total_sustentou, 4) if total_sustentou else None,
            "utilidade_por_1000": round(
                (cortes_evitados - lam * vetos_falsos) / total * 1000.0, 4)
            if total else None,
        })
    return tabela


def estudo_limiar_veto_aninhado(
    samples: Sequence[Sample],
    candidatos: Sequence[float] = CANDIDATOS_VETO,
    limiar_atual: float = LIMIAR_VETO_ATUAL,
    n_janelas: int = 4,
) -> Dict[str, Any]:
    """Escolhe limiar nas janelas iniciais, julga nas finais (travadas).

    Probabilidades sempre fora da amostra (GBM walk-forward, mesma
    configuracao da avaliacao). Selecao = janelas 1-2 com purge de
    365 dias antes do inicio da avaliacao (rotulo conhecido a tempo);
    avaliacao = janelas 3-4. Empate na selecao mantem o atual.
    """
    splits = walk_forward_splits(samples, n_janelas=n_janelas)
    if len(splits) < 4:
        return {"janelas": len(splits),
                "motivo": "janelas insuficientes para selecao + avaliacao"}

    from sklearn.ensemble import HistGradientBoostingClassifier

    janelas: List[Tuple[List[float], List[int], List[date]]] = []
    for treino, teste in splits:
        X_tr = [s.features for s in treino]
        y_tr = [s.label for s in treino]
        if len(set(y_tr)) < 2:
            return {"janelas": len(splits),
                    "motivo": "treino com uma classe so"}
        gbm = HistGradientBoostingClassifier(
            max_iter=200, learning_rate=0.05, max_depth=3, random_state=42)
        gbm.fit(X_tr, y_tr)
        probs = gbm.predict_proba([s.features for s in teste])[
            :, list(gbm.classes_).index(1)]
        janelas.append(([float(p) for p in probs],
                        [int(s.label) for s in teste],
                        [s.as_of for s in teste]))

    metade = len(janelas) // 2
    inicio_avaliacao = min(d for _, _, datas in janelas[metade:] for d in datas)
    sel_probs: List[float] = []
    sel_labels: List[int] = []
    for probs, labels, datas in janelas[:metade]:
        for p, y, d in zip(probs, labels, datas):
            # Purge: so entra na selecao quem ja teria o rotulo
            # conhecido (12m depois) antes da avaliacao comecar.
            if d + timedelta(days=365) <= inicio_avaliacao:
                sel_probs.append(p)
                sel_labels.append(y)
    av_probs = [p for probs, _, _ in janelas[metade:] for p in probs]
    av_labels = [y for _, labels, _ in janelas[metade:] for y in labels]
    if not sel_labels or not av_labels:
        return {"janelas": len(splits), "motivo": "selecao vazia apos purge"}

    tabela_sel = _tabela_limiares(sel_probs, sel_labels, candidatos)
    tabela_av = _tabela_limiares(av_probs, av_labels, candidatos)
    por_limiar_sel = {t["limiar"]: t for t in tabela_sel}
    por_limiar_av = {t["limiar"]: t for t in tabela_av}
    atual = round(float(limiar_atual), 4)
    escolhido = atual
    for t in tabela_sel:
        if (t["limiar"] != atual
                and t["utilidade_por_1000"]
                > por_limiar_sel[atual]["utilidade_por_1000"]):
            escolhido = t["limiar"]

    cand_av = por_limiar_av[escolhido]
    atual_av = por_limiar_av[atual]
    checagens = {
        "selecao_escolheu_candidato": escolhido != atual,
        "margem_utilidade": (
            cand_av["utilidade_por_1000"]
            >= atual_av["utilidade_por_1000"] + MARGEM_UTILIDADE_VETO),
        "taxa_veto_falso_ok": (
            cand_av["taxa_veto_falso"] is not None
            and cand_av["taxa_veto_falso"] <= TETO_TAXA_VETO_FALSO),
        "recall_ok": (
            cand_av["recall_corte"] is not None
            and atual_av["recall_corte"] is not None
            and cand_av["recall_corte"]
            >= atual_av["recall_corte"] + MARGEM_RECALL_VETO),
    }
    sensibilidade = {}
    for lam in (0.25, 1.0):
        tab = {t["limiar"]: t for t in
               _tabela_limiares(av_probs, av_labels, candidatos, lam=lam)}
        sensibilidade[str(lam)] = {
            "utilidade_atual_por_1000": tab[atual]["utilidade_por_1000"],
            "utilidade_candidato_por_1000":
                tab[round(max(candidatos), 4)]["utilidade_por_1000"],
        }
    return {
        "janelas": len(splits),
        "criterio": {
            "candidatos": [float(c) for c in candidatos],
            "limiar_atual": atual,
            "lambda_veto_falso": LAMBDA_VETO_FALSO,
            "margem_utilidade_por_1000": MARGEM_UTILIDADE_VETO,
            "teto_taxa_veto_falso": TETO_TAXA_VETO_FALSO,
            "margem_recall": MARGEM_RECALL_VETO,
            "selecao": "janelas 1-2 com purge de 365 dias",
            "avaliacao": "janelas 3-4 travadas",
        },
        "selecao": {
            "amostras": len(sel_labels),
            "cortes": sum(1 for y in sel_labels if y == 0),
            "limiares": tabela_sel,
            "escolhido": escolhido,
        },
        "avaliacao": {
            "amostras": len(av_labels),
            "cortes": sum(1 for y in av_labels if y == 0),
            "inicio": inicio_avaliacao.isoformat(),
            "limiares": tabela_av,
            "sensibilidade_lambda": sensibilidade,
        },
        "checagens": checagens,
        "trocar_limiar": all(checagens.values()),
        "limiar_final": escolhido if all(checagens.values()) else atual,
    }
