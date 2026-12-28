# Limiar de veto do DSS — estudo 2026-12-28

Pergunta: o veto deveria subir de 0,40 (atual) para 0,60, ou seja, a
faixa que hoje so alerta passar a vetar o ACUMULAR?

## Criterio declarado antes de ver o numero

Candidatos pre-declarados: 0,40 (atual) e 0,60. A escolha entre eles
usa somente as duas primeiras janelas walk-forward, com purge de 365
dias (o rotulo da selecao precisa estar conhecido antes de a
avaliacao comecar); o julgamento usa as duas ultimas janelas,
travadas. Nada de escolher o limiar na amostra que julga — era o
defeito apontado na avaliacao anterior do limiar.

Metrica primaria: utilidade por 1.000 amostras =
cortes_evitados - 0,5 * vetos_falsos (evitar um corte vale dois vetos
falsos: veto falso adia o aporte para outro candidato; corte nao
evitado compra tese quebrada). Troca o limiar somente se, na
avaliacao: a selecao escolheu o candidato, a utilidade dele supera a
do atual em pelo menos 2,0 por 1.000, a taxa de veto falso fica em
no maximo 15% dos que sustentaram e o recall de corte sobe pelo
menos 5 p.p. O criterio esta em
`point_in_time.estudo_limiar_veto_aninhado`, testado; reproduz com
`python -m barsi.training.treino_dss --avaliar-veto`.

## Numeros (mesmas 10.571 amostras, 74 tickers, 4 janelas)

Universo completo, cortes mensais 2011-2025, rotulo sustentacao 12m,
84,89% de positivos. GBM walk-forward: acuracia 84,31% a 0,5, AUC
0,8085, baseline trivial 84,89% (mesma base do estudo de 2026-12-27).

Selecao (janelas 1-2 com purge; 3.551 amostras, 572 cortes):

| Limiar | Cortes evitados | Vetos falsos | Precisao | Recall | Utilidade/1.000 |
|---|---|---|---|---|---|
| 0,40 (atual) | 126 | 116 | 52,1% | 22,0% | 19,15 |
| 0,60 | 197 | 242 | 44,9% | 34,4% | 21,40 |

A selecao escolheu 0,60. Julgamento nas janelas travadas 3-4
(4.229 amostras a partir de 2020-07-01, 528 cortes):

| Limiar | Cortes evitados | Vetos falsos | Precisao | Recall | Taxa veto falso | Utilidade/1.000 |
|---|---|---|---|---|---|---|
| 0,40 (atual) | 151 | 150 | 50,2% | 28,6% | 4,1% | 17,97 |
| 0,60 | 221 | 353 | 38,5% | 41,9% | 9,5% | 10,52 |

Checagens: selecao escolheu o candidato (sim), margem de utilidade
(nao: 10,52 contra 17,97 + 2,0 exigidos), taxa de veto falso (sim,
9,5% <= 15%), recall (sim, +13,3 p.p.). Sensibilidade: com lambda
0,25 o 0,60 venceria na avaliacao (31,39 contra 26,84); com lambda
1,0 perderia feio (-31,21 contra 0,24). A decisao segue o lambda
primario declarado, 0,5.

## Decisao: nao trocar, veto fica em 0,40

O candidato que venceu na selecao perdeu na avaliacao travada pela
metrica declarada: pega mais cortes, mas ao custo de mais que o
dobro de vetos falsos, e a utilidade cai 7,45 por 1.000 amostras.
Trocar agora seria escolher o limiar olhando a amostra que julga.
Modelo, veto (0,40), faixa de alerta (0,60) e feedback seguem
intactos, sem deploy.

Leitura honesta: o veto atual ja e seletivo e preciso — veta 7,1%
das amostras na avaliacao e metade dos vetos sao cortes reais,
evitando 28,6% dos cortes com 4,1% de veto falso. Subir para 0,60
troca precisao por recall numa taxa que o custo declarado nao paga.
Reavaliar no proximo ciclo de feedback real, com o mesmo desenho
aninhado; se um dia a selecao e a avaliacao concordarem com margem,
a troca se justifica.
