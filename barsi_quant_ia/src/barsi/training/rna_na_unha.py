"""RNA pequena "na unha" como estudo comparativo contra o GBM do DSS.

Item 3.5 do roadmap: o investidor quer aprender RNA construindo. Aqui a
rede e escrita por dentro -- forward, backpropagation, Adam e a AUC sao
codigo deste arquivo, sem biblioteca de ML para a rede. A unica
dependencia e o numpy, que ja e dependencia do treino (vem com o
scikit-learn do extra `dev`, usado pelo GBM) e serve so para
multiplicacao de matrizes; nada disto roda na caixa nem entra em
producao por este estudo.

O que a rede aprende, em uma frase: cada neuronio oculto e uma
combinacao pesada das 11 features passada por tanh; o treino ajusta os
pesos para que a saida sigmoide aproxime P(sustentou) minimizando a
entropia cruzada. Diferente da arvore, que corta o espaco em regras
("tendencia < 0,4 E sem_corte = 0"), a rede desenha fronteiras suaves
e globais -- ganha quando o efeito e soma gradual de sinais fracos,
perde em dado tabular pequeno com features ja engenheiradas, limiares
naturais e muita amostra sobreposta (cortes mensais com rotulo de 12m
se sobrepoem: 10 mil amostras nao sao 10 mil observacoes
independentes). E por isso que a comparacao e contra o GBM nas MESMAS
janelas, e nao um numero solto de acuracia.

Criterio de promocao declarado ANTES de ver qualquer numero (a trave
nao se move depois): a RNA so vira candidata a shadow -- nunca troca
direta do veto -- se, no walk-forward de 4 janelas nas mesmas amostras
point-in-time do DSS, com medias por janela como em
`evaluate_walk_forward`, TODAS valerem:

  1. acuracia RNA > baseline trivial (sempre a maioria do treino),
     estrito, sem empate;
  2. acuracia RNA >= acuracia GBM + 0,3 p.p. (margem minima: empate
     mantem o GBM, mais simples de explicar e ja em producao);
  3. AUC RNA >= 0,70;
  4. AUC RNA >= AUC GBM - 0,005 (ordenar pior nao promove, mesmo com
     acuracia maior no limiar 0,5).

Fora disso, modelo, veto e feedback ficam intactos, sem deploy de
modelo. Brier e reportado ao lado como leitura secundaria (qualidade
da probabilidade), mas nao decide.

Hiperparametros fixados antes da rodada, sem busca no teste:
MLP 11 -> 16 (tanh) -> 1 (sigmoide), Xavier uniforme, vies de saida
iniciado no log-odds da prevalencia do treino (a rede comeca dizendo a
taxa base, nao 50%), padronizacao com media/desvio SO do treino de
cada janela, Adam (lr 0,005, betas 0,9/0,999) escrito a mao, lotes de
64 embaralhados por epoca, 120 epocas fixas (sem early stopping: nao
ha validacao separada para parar sem olhar o teste), L2 1e-3 nos pesos
(nao nos vieses), sem peso de classe (igual ao GBM da avaliacao) e
ensemble de 5 sementes (42..46) com probabilidade media -- uma semente
so mediria sorte de inicializacao, nao a arquitetura.
"""
import math
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np

from barsi.training.point_in_time import Sample, walk_forward_splits

# Hiperparametros declarados (ver docstring): mudar depois de ver o
# numero e outro estudo, com criterio novo declarado antes.
OCULTOS = 16
EPOCAS = 120
TAXA_APRENDIZADO = 0.005
TAMANHO_LOTE = 64
L2 = 1e-3
SEMENTES = (42, 43, 44, 45, 46)

MARGEM_SOBRE_GBM = 0.003       # 0,3 p.p. de acuracia sobre o GBM
AUC_MINIMA = 0.70
TOLERANCIA_AUC_GBM = 0.005


def criterio_promocao_rna(rna: Dict[str, Any], gbm: Dict[str, Any],
                          baseline_accuracy: float) -> Dict[str, Any]:
    """A trave declarada antes do numero (ver docstring do modulo)."""
    acc = float(rna.get("accuracy") or 0.0)
    auc = float(rna.get("auc") or 0.0)
    acc_gbm = float(gbm.get("accuracy") or 0.0)
    auc_gbm = float(gbm.get("auc") or 0.0)
    checagens = {
        "bate_baseline": acc > float(baseline_accuracy),
        "margem_sobre_gbm": acc >= acc_gbm + MARGEM_SOBRE_GBM,
        "auc_minima": auc >= AUC_MINIMA,
        "auc_nao_piora_gbm": auc >= auc_gbm - TOLERANCIA_AUC_GBM,
    }
    return {
        "promover_para_shadow": all(checagens.values()),
        "checagens": checagens,
        "margem_sobre_gbm_pp": MARGEM_SOBRE_GBM * 100.0,
        "auc_minima": AUC_MINIMA,
        "tolerancia_auc_gbm": TOLERANCIA_AUC_GBM,
    }


def auc_mann_whitney(probs: Sequence[float], labels: Sequence[int]) -> float:
    """AUC na unha: P(score de um positivo > score de um negativo).

    Empate conta meio. E a mesma definicao do roc_auc_score, escrita
    para o investidor ver que AUC e ordenacao, nao acuracia.
    """
    pares = sorted(zip(probs, labels))
    n_pos = sum(1 for y in labels if y == 1)
    n_neg = len(labels) - n_pos
    if n_pos == 0 or n_neg == 0:
        return float("nan")
    soma_ranks_pos = 0.0
    i = 0
    while i < len(pares):
        j = i
        while j + 1 < len(pares) and pares[j + 1][0] == pares[i][0]:
            j += 1
        rank_medio = (i + j) / 2.0 + 1.0  # ranks comecam em 1
        soma_ranks_pos += rank_medio * sum(1 for k in range(i, j + 1)
                                           if pares[k][1] == 1)
        i = j + 1
    return (soma_ranks_pos - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)


class RedeMLP:
    """MLP de uma camada oculta: forward, backprop e Adam a mao.

    Parametros: W1 (entrada x ocultos), b1, W2 (ocultos x 1), b2.
    Perda: entropia cruzada binaria media + L2 * (||W1||^2 + ||W2||^2).
    """

    def __init__(self, n_entrada: int, n_ocultos: int = OCULTOS,
                 semente: int = 42, prevalencia: float = 0.5):
        rng = np.random.default_rng(semente)
        # Xavier uniforme: escala que mantem a variancia do sinal
        # parecida entre camadas com tanh.
        lim1 = math.sqrt(6.0 / (n_entrada + n_ocultos))
        lim2 = math.sqrt(6.0 / (n_ocultos + 1))
        self.W1 = rng.uniform(-lim1, lim1, size=(n_entrada, n_ocultos))
        self.b1 = np.zeros(n_ocultos)
        self.W2 = rng.uniform(-lim2, lim2, size=(n_ocultos, 1))
        p = min(max(prevalencia, 1e-6), 1.0 - 1e-6)
        self.b2 = np.array([math.log(p / (1.0 - p))])
        self._rng = rng
        # Estado do Adam (momentos de 1a e 2a ordem por parametro).
        self._m = {k: np.zeros_like(v) for k, v in self._params().items()}
        self._v = {k: np.zeros_like(v) for k, v in self._params().items()}
        self._passo = 0

    def _params(self) -> Dict[str, np.ndarray]:
        return {"W1": self.W1, "b1": self.b1, "W2": self.W2, "b2": self.b2}

    def _forward(self, X: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """Retorna (ativacao oculta tanh, probabilidade de sustentar)."""
        oculto = np.tanh(X @ self.W1 + self.b1)
        logit = (oculto @ self.W2 + self.b2).ravel()
        # Sigmoide estavel: exp de numero muito negativo transborda.
        probs = np.where(logit >= 0,
                         1.0 / (1.0 + np.exp(-logit)),
                         np.exp(logit) / (1.0 + np.exp(logit)))
        return oculto, probs

    def prever(self, X: np.ndarray) -> np.ndarray:
        return self._forward(np.asarray(X, dtype=float))[1]

    def perda_e_gradientes(self, X: np.ndarray, y: np.ndarray,
                           l2: float = L2) -> Tuple[float, Dict[str, np.ndarray]]:
        """Perda e gradientes exatos (backpropagation escrita a mao).

        A derivada da entropia cruzada com sigmoide colapsa em
        (p - y): e o erro que volta pela rede. Da camada oculta para
        tras multiplica por (1 - tanh^2), a derivada do tanh -- onde o
        neuronio saturou, o gradiente some e ele para de aprender.
        """
        X = np.asarray(X, dtype=float)
        y = np.asarray(y, dtype=float)
        n = len(y)
        oculto, probs = self._forward(X)
        eps = 1e-12
        perda = -float(np.mean(y * np.log(np.maximum(probs, eps))
                               + (1.0 - y) * np.log(np.maximum(1.0 - probs, eps))))
        perda += l2 * float(np.sum(self.W1 ** 2) + np.sum(self.W2 ** 2))

        d_logit = (probs - y) / n                       # (n,)
        grad_W2 = oculto.T @ d_logit[:, None] + 2.0 * l2 * self.W2
        grad_b2 = np.array([np.sum(d_logit)])
        d_oculto = np.outer(d_logit, self.W2.ravel()) * (1.0 - oculto ** 2)
        grad_W1 = X.T @ d_oculto + 2.0 * l2 * self.W1
        grad_b1 = np.sum(d_oculto, axis=0)
        return perda, {"W1": grad_W1, "b1": grad_b1,
                       "W2": grad_W2, "b2": grad_b2}

    def _passo_adam(self, gradientes: Dict[str, np.ndarray],
                    lr: float = TAXA_APRENDIZADO) -> None:
        """Adam a mao: passo adaptado pelo historico do gradiente."""
        beta1, beta2, eps = 0.9, 0.999, 1e-8
        self._passo += 1
        params = self._params()
        for nome, grad in gradientes.items():
            self._m[nome] = beta1 * self._m[nome] + (1.0 - beta1) * grad
            self._v[nome] = beta2 * self._v[nome] + (1.0 - beta2) * grad ** 2
            m_corrigido = self._m[nome] / (1.0 - beta1 ** self._passo)
            v_corrigido = self._v[nome] / (1.0 - beta2 ** self._passo)
            params[nome] -= lr * m_corrigido / (np.sqrt(v_corrigido) + eps)
        self.W1, self.b1, self.W2, self.b2 = (
            params["W1"], params["b1"], params["W2"], params["b2"])

    def treinar(self, X: np.ndarray, y: np.ndarray,
                epocas: int = EPOCAS, tamanho_lote: int = TAMANHO_LOTE,
                lr: float = TAXA_APRENDIZADO, l2: float = L2) -> List[float]:
        """SGD em mini-lotes; retorna a perda de treino por epoca."""
        X = np.asarray(X, dtype=float)
        y = np.asarray(y, dtype=float)
        historico = []
        for _ in range(epocas):
            ordem = self._rng.permutation(len(y))
            for inicio in range(0, len(y), tamanho_lote):
                idx = ordem[inicio:inicio + tamanho_lote]
                _, gradientes = self.perda_e_gradientes(X[idx], y[idx], l2=l2)
                self._passo_adam(gradientes, lr=lr)
            historico.append(self.perda_e_gradientes(X, y, l2=l2)[0])
        return historico


class EnsembleRNA:
    """Media de probabilidade de redes com sementes diferentes.

    A padronizacao usa media/desvio do TREINO de cada janela: usar o
    teste para padronizar vazaria o futuro para dentro da feature.
    """

    def __init__(self, sementes: Sequence[int] = SEMENTES,
                 n_ocultos: int = OCULTOS, epocas: int = EPOCAS):
        self.sementes = tuple(sementes)
        self.n_ocultos = n_ocultos
        self.epocas = epocas
        self.redes: List[RedeMLP] = []
        self._media: np.ndarray = None
        self._desvio: np.ndarray = None

    def fit(self, X: Sequence[Sequence[float]], y: Sequence[int]) -> "EnsembleRNA":
        X_arr = np.asarray(X, dtype=float)
        y_arr = np.asarray(y, dtype=float)
        self._media = X_arr.mean(axis=0)
        desvio = X_arr.std(axis=0)
        self._desvio = np.where(desvio > 1e-9, desvio, 1.0)
        X_pad = (X_arr - self._media) / self._desvio
        prevalencia = float(y_arr.mean()) if len(y_arr) else 0.5
        self.redes = []
        for semente in self.sementes:
            rede = RedeMLP(X_arr.shape[1], self.n_ocultos,
                           semente=semente, prevalencia=prevalencia)
            rede.treinar(X_pad, y_arr, epocas=self.epocas)
            self.redes.append(rede)
        return self

    def prever(self, X: Sequence[Sequence[float]]) -> List[float]:
        X_pad = (np.asarray(X, dtype=float) - self._media) / self._desvio
        media = np.mean([rede.prever(X_pad) for rede in self.redes], axis=0)
        return [float(p) for p in media]


def _metricas(probs: Sequence[float], labels: Sequence[int]) -> Dict[str, Any]:
    n = len(labels)
    return {
        "accuracy": round(sum((p >= 0.5) == y
                              for p, y in zip(probs, labels)) / n, 4),
        "auc": round(auc_mann_whitney(probs, labels), 4)
        if len(set(labels)) == 2 else None,
        "brier": round(sum((p - y) ** 2 for p, y in zip(probs, labels)) / n, 4),
        "amostras_teste": n,
    }


def comparar_rna_gbm(samples: Sequence[Sample],
                     n_janelas: int = 4) -> Dict[str, Any]:
    """RNA contra GBM e baseline nas MESMAS janelas walk-forward.

    Mesma configuracao de GBM da avaliacao do DSS (200 arvores,
    learning_rate 0,05, profundidade 3, semente 42) e mesma agregacao
    (media por janela) de `evaluate_walk_forward`, para os numeros
    serem comparaveis com os estudos anteriores.
    """
    splits = walk_forward_splits(samples, n_janelas=n_janelas)
    if not splits:
        return {"janelas": 0, "motivo": "amostras insuficientes para walk-forward"}
    from sklearn.ensemble import HistGradientBoostingClassifier

    janelas: List[Dict[str, Any]] = []
    probs_rna_all: List[float] = []
    probs_gbm_all: List[float] = []
    labels_all: List[int] = []
    for treino, teste in splits:
        X_tr = [s.features for s in treino]
        y_tr = [s.label for s in treino]
        X_te = [s.features for s in teste]
        y_te = [s.label for s in teste]
        if len(set(y_tr)) < 2:
            continue
        gbm = HistGradientBoostingClassifier(
            max_iter=200, learning_rate=0.05, max_depth=3, random_state=42)
        gbm.fit(X_tr, y_tr)
        probs_gbm = [float(p) for p in gbm.predict_proba(X_te)[
            :, list(gbm.classes_).index(1)]]
        rna = EnsembleRNA().fit(X_tr, y_tr)
        probs_rna = rna.prever(X_te)
        maioria = 1 if sum(y_tr) * 2 >= len(y_tr) else 0
        janelas.append({
            "treino": len(treino),
            "teste": len(teste),
            "teste_inicio": min(s.as_of for s in teste).isoformat(),
            "teste_fim": max(s.as_of for s in teste).isoformat(),
            "baseline_accuracy": round(
                sum(y == maioria for y in y_te) / len(y_te), 4),
            "rna": _metricas(probs_rna, y_te),
            "gbm": _metricas(probs_gbm, y_te),
        })
        probs_rna_all.extend(probs_rna)
        probs_gbm_all.extend(probs_gbm)
        labels_all.extend(y_te)
    if not janelas:
        return {"janelas": 0, "motivo": "treino com uma classe so em todas as janelas"}

    def media(caminho: Tuple[str, ...]) -> float:
        valores = []
        for janela in janelas:
            valor = janela
            for chave in caminho:
                valor = valor[chave]
            if valor is not None:
                valores.append(float(valor))
        return round(sum(valores) / len(valores), 4) if valores else None

    rna_resumo = {"accuracy": media(("rna", "accuracy")),
                  "auc": media(("rna", "auc")),
                  "brier": media(("rna", "brier"))}
    gbm_resumo = {"accuracy": media(("gbm", "accuracy")),
                  "auc": media(("gbm", "auc")),
                  "brier": media(("gbm", "brier"))}
    baseline = media(("baseline_accuracy",))
    return {
        "janelas": len(janelas),
        "amostras": len(samples),
        "amostras_teste": len(labels_all),
        "baseline_accuracy": baseline,
        "rna": rna_resumo,
        "gbm": gbm_resumo,
        # Agrupado (todas as janelas juntas) so como leitura
        # secundaria; o criterio usa a media por janela, como o DSS.
        "agrupado": {
            "rna": _metricas(probs_rna_all, labels_all),
            "gbm": _metricas(probs_gbm_all, labels_all),
        },
        "por_janela": janelas,
        "arquitetura": {
            "entrada": len(samples[0].features) if samples else None,
            "ocultos_tanh": OCULTOS,
            "saida": "sigmoide",
            "epocas": EPOCAS,
            "lote": TAMANHO_LOTE,
            "adam_lr": TAXA_APRENDIZADO,
            "l2": L2,
            "sementes": list(SEMENTES),
            "numpy": "so matrizes; forward/backprop/Adam/AUC neste arquivo",
        },
        "criterio": criterio_promocao_rna(rna_resumo, gbm_resumo, baseline),
        "evaluation_scope": "walk_forward_out_of_sample",
    }
