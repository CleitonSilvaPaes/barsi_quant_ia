# Retreino do DSS com a data corrigida — estudo 2026-12-27

Pergunta: retreinar o universo completo ja com a data do snapshot
corrigida (fim de mes, sem o vazamento de ate 30 dias) sustenta
promover um modelo novo para producao?

## Criterio declarado antes de ver o numero

Promove somente se, no walk-forward nas mesmas amostras: acuracia a
no maximo 0,3 p.p. do baseline trivial, a no maximo 1,0 p.p. abaixo
da variante com vazamento (empate honesto favorece o corrigido,
porque o modelo atual carrega vazamento) e AUC >= 0,70. O criterio
esta em `treino_dss.criterio_promocao`, testado; a comparacao roda
com `python -m barsi.training.treino_dss --comparar-vazamento`.

## Walk-forward (mesmas 10.571 amostras, 74 tickers, 4 janelas)

Universo completo (BR + FIIs + americanos), cortes mensais
2011-2025, rotulo sustentacao 12m, 84,89% de rotulos positivos.
Baseline trivial = sempre "sustentou".

| Variante | GBM acuracia | GBM AUC |
|---|---|---|
| Data corrigida (fim de mes) | 84,31% | 0,8085 |
| Data vazada (dia 1, como era) | 84,39% | 0,8099 |
| Baseline trivial | 84,89% | — |

## Decisao: nao promover

O corrigido praticamente empata com o vazado (-0,08 p.p.; o
vazamento era leve mesmo), mas fica 0,58 p.p. abaixo do baseline
trivial, fora do criterio pre-declarado de 0,3 p.p. Mudar o criterio
depois de ver o numero seria mover a trave. Modelo de producao,
veto e feedback seguem intactos, sem deploy.

Leitura honesta: a AUC de 0,81 mostra que o modelo ordena bem quem
sustenta; a acuracia no limiar 0,5 perde do "sempre sustentou"
porque a classe positiva e 84,89% das amostras. Isso nao e
desempenho de treino disfarcado: e fora da amostra, e a margem
contra o baseline segue pequena/negativa neste ciclo. Na promocao
anterior o GBM fez 85,0% contra 84,93% de baseline; a coleta de
hoje trouxe menos historico de tickers que sairam de bolsa
(ex.: alguns sem dados na fonte), o que muda a base.

Proximo passo natural: redesenhar features de preco em janela
diaria ou avaliar o limiar de decisao do veto (0,4/0,6) contra o
custo de veto falso, em vez de so acuracia a 0,5 — sempre com
criterio declarado antes e walk-forward contra o baseline.
