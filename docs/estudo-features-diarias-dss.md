# Features diarias do DSS — estudo 2026-12-28

Pergunta: redesenhar tendencia e volatilidade de preco em janela
diaria, com a mesma formula no treino e na inferencia, melhora o DSS
fora da amostra a ponto de promover?

## O que mudou no desenho (antes de medir)

- Formula canonica unica em `dss_features.metricas_preco_diarias`,
  usada pelo treino (snapshots COTAHIST via
  `preco_bruto.metricas_janela_diaria`, que agora delega) e pela
  inferencia (`extras_de_historico` com `usar_preco_diario=True`).
  Teste de paridade prova: mesma serie, mesmos numeros dos dois
  lados. O padrao da inferencia segue mensal ate uma promocao
  passar no criterio -- o modelo em producao foi treinado na escala
  mensal e nao muda de escala por baixo dele.
- Coeficiente de volatilidade casado com a escala mensal: a formula
  diaria anterior usava 4,0 sobre a volatilidade anualizada, ~38%
  mais punitiva que a mensal (1/(1 + 10*sd_mensal), sd_mensal ~=
  vol_anual/sqrt(12)); a canonica usa 10/sqrt(12) = 2,887. Era a
  divergencia de escala treino/inferencia apontada na analise.
- Ajuste so por desdobramento/grupamento (43 eventos), sem provento
  no retorno: retorno total duplicaria a tendencia de proventos.
- Comparacao isolada: mesmas amostras mensais BR, trocando somente
  as features 8/9 (preco_tendencia, volatilidade). DY, payout,
  fundamentos e rotulo identicos nas duas variantes.

## Criterio declarado antes de ver o numero

Promove somente se, no walk-forward nas mesmas amostras: acuracia
GBM acima do baseline trivial (estrito), pelo menos 0,3 p.p. acima
da variante mensal atual, AUC >= 0,70 e a no maximo 0,005 abaixo da
AUC mensal. O criterio esta em `treino_dss.criterio_features_diarias`,
testado; reproduz com
`python -m barsi.training.treino_dss --db-bruto <cotahist.db> --so-desdobramento --comparar-features-diarias`.

## Walk-forward (mesmas 6.299 amostras BR, 50 tickers, 4 janelas)

Cortes mensais 2011-2025, rotulo sustentacao 12m, 75,74% de
positivos. Baseline trivial = sempre "sustentou" (76,30% neste
subconjunto).

| Variante | GBM acuracia | GBM AUC |
|---|---|---|
| Mensal atual (data corrigida) | 75,41% | 0,7277 |
| Diaria canonica (so desdobramento) | 73,52% | 0,7148 |
| Baseline trivial | 76,30% | — |

Checagens: bate baseline (nao), melhora a mensal em 0,3 p.p. (nao,
-1,89 p.p.), AUC minima (sim), AUC nao piora (nao, -0,0129). A
variante diaria tambem ficou abaixo da diaria antiga de coeficiente
4,0 medida em 2026-12-27 (74,10%, AUC 0,715, na comparacao nao
isolada daquela rodada) -- casar a escala nao era o gargalo.

## Decisao: nao promover

A janela diaria perde da mensal e do baseline fora da amostra, nas
mesmas amostras e com a formula paridade-correta. Modelo de
producao, veto, feedback e inferencia mensal seguem intactos, sem
deploy de modelo.

Leitura honesta: volatilidade diaria de 252 pregoes e mais ruidosa
que a de 12 fechamentos mensais para um rotulo de 12 meses; o sinal
de preco que ajuda o DSS parece ser o de medio prazo, nao o diario.
O que fica e a formula canonica com paridade provada, pronta se um
dia houver rotulo ou janela em que o diario faca sentido -- e a
inferencia nao troca de escala sem criterio aprovado.
