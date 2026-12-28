# RNA "na unha" contra o GBM do DSS — estudo 2026-12-28 (item 3.5)

Pergunta: uma rede neural pequena, construida por dentro, aprende a
sustentacao de proventos melhor que o GBM do DSS nas mesmas amostras
point-in-time e no mesmo walk-forward?

## Criterio declarado antes de ver o numero

A RNA so viraria candidata a shadow (nunca troca direta do veto) se,
no walk-forward de 4 janelas nas mesmas amostras do DSS, com medias
por janela como em `evaluate_walk_forward`, TODAS valessem:

1. acuracia RNA > baseline trivial (sempre a maioria do treino),
   estrito, sem empate;
2. acuracia RNA >= acuracia GBM + 0,3 p.p. (margem minima: empate
   mantem o GBM, mais simples de explicar e ja em producao);
3. AUC RNA >= 0,70;
4. AUC RNA >= AUC GBM - 0,005 (ordenar pior nao promove, mesmo com
   acuracia maior no limiar 0,5).

Fora disso, modelo, veto e feedback ficam intactos, sem deploy de
modelo. Brier entra como leitura secundaria da qualidade da
probabilidade, sem decidir. O criterio esta em
`rna_na_unha.criterio_promocao_rna`, testado; a comparacao reproduz
com `python -m barsi.training.treino_dss --comparar-rna`.

## A rede, e o que ela aprende

MLP 11 -> 16 (tanh) -> 1 (sigmoide), escrita em
`barsi/training/rna_na_unha.py`: forward, backpropagation, Adam e a
AUC sao codigo do arquivo, sem biblioteca de ML para a rede. O numpy
(ja dependencia do treino, via scikit-learn do extra `dev`) serve so
para multiplicacao de matrizes; nada disto roda na caixa. O backprop
e provado contra gradiente numerico em teste, e a rede aprende um
XOR sintetico que regressao linear nao separa.

Hiperparametros fixados antes da rodada, sem busca no teste: Xavier
uniforme, vies de saida iniciado no log-odds da prevalencia do treino
(a rede comeca dizendo a taxa base, nao 50%), padronizacao com
media/desvio so do treino de cada janela, Adam a mao (lr 0,005),
lotes de 64, 120 epocas fixas (sem early stopping: nao ha validacao
separada para parar sem olhar o teste), L2 1e-3 nos pesos, sem peso
de classe (igual ao GBM da avaliacao) e ensemble de 5 sementes
(42..46) com probabilidade media -- uma semente so mediria sorte de
inicializacao, nao a arquitetura.

Ensino embutido: cada neuronio oculto e uma combinacao pesada das 11
features passada por tanh; o treino ajusta os 209 pesos para a saida
sigmoide aproximar P(sustentou). A arvore corta o espaco em regras
com limiar ("tendencia < 0,4 E sem_corte = 0"); a rede desenha
fronteiras suaves e globais. Ela ganha quando o efeito e soma gradual
de sinais fracos e perde em dado tabular pequeno com features ja
engenheiradas, limiares naturais (sem_corte e 0/1, perenidade e um
prior por ativo) e amostra sobreposta: cortes mensais com rotulo de
12m se sobrepoem, entao 10 mil amostras nao sao 10 mil observacoes
independentes -- e o rotulo vizinho do mesmo ativo e quase o mesmo.

## Walk-forward (mesmas 10.571 amostras, 74 tickers, 4 janelas)

Universo completo (BR + FIIs + americanos), cortes mensais
2011-2025, rotulo sustentacao 12m, 84,89% de rotulos positivos --
a mesma base do estudo de retreino com data corrigida (GBM e
baseline reproduzem os numeros de la: 84,31% e 84,89%). Fora da
coleta (fonte nao entregou): BRFS3, CPLE6, ELET3, IRDM11, JBSS3,
MRFG3, NEOE3, ODPV3, TRPL4, VIIA3. Medias por janela, acuracia no
limiar 0,5:

| Modelo | Acuracia | AUC | Brier |
|---|---:|---:|---:|
| RNA na unha (ensemble 5 sementes) | 84,25% | 0,7829 | 0,1192 |
| GBM (200 arvores, como na avaliacao) | 84,31% | 0,8085 | 0,1162 |
| Baseline trivial (sempre sustentou) | 84,89% | — | — |

Por janela (teste, acuracia RNA / GBM / baseline; AUC RNA / GBM):

| Janela de teste | RNA | GBM | Baseline | AUC RNA | AUC GBM |
|---|---:|---:|---:|---:|---:|
| 2014-04 a 2017-08 | 83,16% | 83,49% | 82,88% | 0,8342 | 0,8583 |
| 2017-08 a 2020-07 | 81,55% | 80,61% | 81,65% | 0,7630 | 0,7676 |
| 2020-07 a 2023-05 | 86,42% | 85,38% | 87,23% | 0,8048 | 0,8255 |
| 2023-05 a 2025-12 | 85,86% | 87,75% | 87,80% | 0,7296 | 0,7826 |

## Decisao: nao promover

So uma das quatro checagens passou (AUC >= 0,70). A RNA ficou
0,64 p.p. abaixo do baseline trivial, 0,06 p.p. abaixo do GBM em
acuracia (a margem exigida era +0,3 p.p. sobre ele) e 0,0256 abaixo
em AUC (tolerancia de 0,005). Mover a trave ou ajustar
hiperparametro depois de ver o numero seria escolher a rede na
amostra que julga. Modelo de producao, veto em 0,40 e feedback
seguem intactos, sem deploy de modelo; o codigo fica como escola e
como comparacao reproduzivel.

Leitura honesta: a RNA nao e fraca -- acuracia praticamente empata
com o GBM e ela vence em acuracia nas janelas 2 e 3 -- mas ordena
pior em TODAS as janelas (AUC menor nas quatro), e ordenar e o
trabalho do score que alimenta veto e alerta. E o padrao esperado
em tabular pequeno com feature engenheirada: a arvore explora
limiar e interacao local sem precisar de escala nem de muitos
exemplos por regiao; a rede gasta capacidade aprendendo fronteira
suave num espaco onde varias features ja sao resumo (tendencia,
regularidade, sem_corte) e onde o rotulo sobreposto infla a amostra
sem adicionar informacao nova na mesma proporcao. A janela mais
recente e a pior para os dois (AUC 0,73 RNA, 0,78 GBM): o futuro
imediato e o trecho menos parecido com o passado de treino.

O que reabriria: feature ou dado novo que mude a hipotese (serie
bruta onde a rede veja forma, nao resumo), amostra independente
maior, ou criterio novo declarado antes com janela travada --
nunca re-rodar esta arquitetura com outro hiperparametro ate
passar. Como aprendizado, o proximo passo natural e o
backpropagation no TinyMLP em C (a mesma conta, sem numpy), agora
com o numero de referencia do que a rede entrega neste problema.

Limites: uma arquitetura e um conjunto de hiperparametros, fixados
antes -- o estudo julga esta RNA, nao "redes neurais" em geral; a
coleta da fonte varia entre rodadas (tickers que somem e voltam),
por isso a base declarada e a desta coleta, com os faltantes
nomeados; probabilidades sao dos modelos retreinados por janela,
nao do artefato exato em producao pontuando o passado.
