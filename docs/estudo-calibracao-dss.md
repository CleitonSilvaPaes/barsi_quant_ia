# Calibracao do score do DSS — estudo 2026-12-28

Pergunta: quando o DSS diz X%, com que frequencia o provento de fato
sustentou fora da amostra? O score lia otimista na carteira (92-100%)
porque a base sustenta ~85% das vezes; faltava a curva que separa
"sem sinal de corte" de certeza.

## Criterio e metodo declarados antes de ver o numero

Faixas fixas, alinhadas as decisoes da tela (veto < 0,40, alerta
0,40-0,60, ALTA >= 0,70) e com resolucao no topo, onde a carteira
vive: [0, 0,20), [0,20, 0,40), [0,40, 0,60), [0,60, 0,70),
[0,70, 0,80), [0,80, 0,90), [0,90, 0,95), [0,95, 1,00].
Probabilidades GBM fora da amostra nas mesmas 4 janelas walk-forward
e na mesma configuracao da avaliacao e do estudo de veto (200
arvores, learning_rate 0,05, profundidade 3, semente 42; treina no
passado, pontua so a janela futura). Por faixa: contagem, score
medio e frequencia real de sustentacao (rotulo: soma dos proventos
dos 12m seguintes >= 80% da soma dos 12m anteriores). Resumo: ECE
(erro medio ponderado entre score medio e frequencia) e Brier do
modelo contra o Brier do trivial "sempre sustentou" (p = 1).

O estudo so ajusta a LEITURA do score na tela. Nao muda o limiar de
veto (0,40, mantido pelo estudo proprio com avaliacao travada), nao
promove modelo novo e nao retreina. Score alto so poderia ser lido
como certeza se a faixa do topo sustentasse perto de 100% com
contagem grande. O criterio esta em
`point_in_time.curva_calibracao_dss` / `_tabela_calibracao`, testado
com conta conferida a mao; reproduz com
`python -m barsi.training.treino_dss --calibrar-dss`.

Coleta: a primeira coleta do dia perdeu tickers por falha transitoria
da fonte (66 tickers, 9.295 amostras, sem ITUB4/KO/JNJ, que a fonte
entregou ao reconsultar) e foi descartada por incompletude contra a
base dos estudos anteriores, nao pelo resultado — a curva dela tinha
o mesmo formato. Os numeros abaixo sao da segunda coleta, completa
no mesmo pipeline: 10.212 amostras, 72 tickers, cortes mensais
2011-2025, 84,8% de rotulos positivos, GBM 84,31% de acuracia a 0,5
contra 84,74% do baseline trivial, AUC 0,8009. Fora da coleta
(fonte nao entregou): BRFS3, CPLE6, ELET3, IRDM11, JBSS3, MRFG3,
MRK, NEOE3, ODPV3, SANB11, TRPL4, VIIA3.

## Curva (8.170 amostras de teste fora da amostra)

| Faixa de score | Amostras | Sustentou | Cortou | Score medio | Frequencia real | Diferenca |
|---|---:|---:|---:|---:|---:|---:|
| 0-20% | 212 | 78 | 134 | 10,2% | 36,8% | +26,6 p.p. |
| 20-40% | 298 | 167 | 131 | 32,0% | 56,0% | +24,1 p.p. |
| 40-60% | 513 | 330 | 183 | 50,7% | 64,3% | +13,6 p.p. |
| 60-70% | 393 | 292 | 101 | 65,4% | 74,3% | +8,9 p.p. |
| 70-80% | 617 | 478 | 139 | 75,2% | 77,5% | +2,2 p.p. |
| 80-90% | 1.154 | 916 | 238 | 85,7% | 79,4% | -6,3 p.p. |
| 90-95% | 1.297 | 1.090 | 207 | 92,9% | 84,0% | -8,9 p.p. |
| 95-100% | 3.686 | 3.572 | 114 | 98,0% | 96,9% | -1,1 p.p. |

Geral: 6.923 sustentou, 1.247 cortou, frequencia 84,7%, score
medio 84,5% — no agregado o score acerta o nivel, mas por faixa ele
e pessimista embaixo e otimista entre 80% e 95%. ECE 5,8 p.p.;
Brier 0,117 contra 0,153 do trivial "sempre sustentou" (a
probabilidade carrega informacao mesmo com a acuracia a 0,5 abaixo
do baseline). A frequencia real sobe monotonicamente com a faixa:
o score ordena bem, so nao e a probabilidade literal que o numero
sugere fora do topo.

Agregados das decisoes da tela: veto (< 40%) somou 510 amostras e
so 48,0% sustentou (265 cortes, 52,0%); alerta (40-60%) sustentou
64,3%; ALTA (>= 70%) somou 6.754 amostras e sustentou 89,7% — o
rotulo ALTA mistura 70-80% (77,5% real) com 95%+ (96,9% real).
Entre 80% e 95% ha um plato: 79,4% e 84,0% reais contra scores
medios de 85,7% e 92,9%. So a faixa 95-100% chega perto do numero
dito, e mesmo ela cortou 114 de 3.686 vezes (3,1%).

## Decisao: ajustar o texto, manter veto e modelo

Texto da tela (Quant, modal de Insights e gaveta da Carteira):
score alto e "sem sinal de corte", nao certeza nem "proventos
seguros", com a frequencia real ao lado — 80-90% sustentou 79,4%,
90-95% sustentou 84,0%, 95%+ sustentou 96,9% (114 cortes em
3.686), e abaixo de 40% so 48,0% sustentou. Veto em 0,40, faixa de
alerta, modelo de producao e feedback seguem intactos; nenhum
retreino e nenhuma promocao saem deste estudo. Recalibrar o numero
em si (Platt/isotonic) seria outro estudo, com criterio proprio e
janela travada — nao se calibra na amostra que mede.

Limites honestos: as probabilidades sao do GBM walk-forward
retreinado por janela com a data corrigida, nao do artefato exato
em producao pontuando o passado; a inferencia atual ainda tem
features neutras onde falta dado local. Cortes mensais com rotulo
de 12m se sobrepoem, entao as contagens nao sao observacoes
independentes e o ECE e descritivo, nao teste. A coleta da fonte
varia entre rodadas (tickers que somem e voltam), por isso a base
declarada e a da coleta acima, com os faltantes nomeados.
