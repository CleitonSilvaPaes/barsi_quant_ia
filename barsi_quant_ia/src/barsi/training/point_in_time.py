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
    """
    por_ticker_div: Dict[str, List[Dict[str, Any]]] = {}
    for d in dividendos:
        por_ticker_div.setdefault(str(d["ticker"]).upper(), []).append(d)
    por_ticker_fund: Dict[str, List[Dict[str, Any]]] = {}
    for f in fundamentos:
        por_ticker_fund.setdefault(str(f["ticker"]).upper(), []).append(f)

    amostras: List[Sample] = []
    for ticker, divs in sorted(por_ticker_div.items()):
        if not divs:
            continue
        ultima_data = max(_parse(d["data"]) for d in divs)
        for as_of in sorted(datas_corte):
            # Janela futura precisa estar coberta pelos registros.
            if as_of + timedelta(days=horizonte_dias) > ultima_data + timedelta(days=31):
                continue
            passado = _soma_proventos(divs, as_of - timedelta(days=horizonte_dias), as_of)
            if passado <= 0:
                continue
            futuro = _soma_proventos(divs, as_of, as_of + timedelta(days=horizonte_dias))
            label = 1 if futuro >= limiar_sustentacao * passado else 0

            fund = _fundamento_em(por_ticker_fund.get(ticker, []), as_of) or {}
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
            # Margem/volatilidade nao entram aqui: sao derivadas de preco
            # futuro no fluxo atual e vazariam informacao (auditoria).
            anos = len({ _parse(d["data"]).year for d in divs if _parse(d["data"]) <= as_of })
            f_anos = min(anos / 10.0, 1.0)

            # Tendencia: proventos dos ultimos 12m vs 12m anteriores.
            anterior = _soma_proventos(
                divs, as_of - timedelta(days=2 * horizonte_dias),
                as_of - timedelta(days=horizonte_dias))
            if anterior > 0:
                f_tendencia = min(max(passado / anterior, 0.0), 2.0) / 2.0
            else:
                f_tendencia = 0.5
            # Regularidade: fracao dos ultimos 12 meses com provento.
            meses = {(_parse(d["data"]).year, _parse(d["data"]).month)
                     for d in divs
                     if as_of - timedelta(days=horizonte_dias) < _parse(d["data"]) <= as_of}
            f_regularidade = min(len(meses) / 12.0, 1.0)

            # Preco: se o snapshot mais recente ate as_of ja traz metricas
            # diarias point-in-time (COTAHIST), usa diretamente; senao
            # calcula tendencia 12m e volatilidade dos snapshots mensais.
            if (
                fund.get("preco_tendencia_diaria") is not None
                and fund.get("volatilidade_diaria") is not None
            ):
                f_preco_tendencia = float(fund["preco_tendencia_diaria"])
                f_volatilidade = float(fund["volatilidade_diaria"])
            else:
                precos = sorted(
                    (_parse(f["data"]),
                     float(f.get("preco_ajustado") or f["preco"]))
                    for f in por_ticker_fund.get(ticker, [])
                    if f.get("preco") and _parse(f["data"]) <= as_of)
                if len(precos) >= 13:
                    p_atual = precos[-1][1]
                    p_12m = precos[-13][1]
                    f_preco_tendencia = min(max(p_atual / p_12m, 0.0), 2.0) / 2.0 if p_12m else 0.5
                    retornos = [precos[i][1] / precos[i - 1][1] - 1.0
                                for i in range(max(1, len(precos) - 12), len(precos))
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

            # Historico de corte: ja cortou >20% alguma vez no passado?
            f_sem_corte = 1.0
            for ano_offset in range(1, 6):
                fim_janela = as_of - timedelta(days=horizonte_dias * (ano_offset - 1))
                soma = _soma_proventos(divs, fim_janela - timedelta(days=horizonte_dias), fim_janela)
                soma_ant = _soma_proventos(
                    divs, fim_janela - timedelta(days=2 * horizonte_dias),
                    fim_janela - timedelta(days=horizonte_dias))
                if soma_ant > 0 and soma < 0.8 * soma_ant:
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
    splits = walk_forward_splits(samples, n_janelas=n_janelas)
    if not splits:
        return {"janelas": 0, "limiares": []}

    from sklearn.ensemble import HistGradientBoostingClassifier

    probs_all: List[float] = []
    y_all: List[int] = []
    janelas_validas = 0
    for treino, teste in splits:
        X_tr = [s.features for s in treino]
        y_tr = [s.label for s in treino]
        X_te = [s.features for s in teste]
        y_te = [s.label for s in teste]
        if len(set(y_tr)) < 2:
            continue
        gbm = HistGradientBoostingClassifier(
            max_iter=200, learning_rate=0.05, max_depth=3, random_state=42
        )
        gbm.fit(X_tr, y_tr)
        probs = gbm.predict_proba(X_te)[:, list(gbm.classes_).index(1)]
        probs_all.extend(float(p) for p in probs)
        y_all.extend(int(y) for y in y_te)
        janelas_validas += 1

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
