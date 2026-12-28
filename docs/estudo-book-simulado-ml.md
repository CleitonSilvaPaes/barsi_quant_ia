# Estudo: ML sobre book simulado (treino, sem dado real de book)

Data: 2026-12-27. Reproduzível na tela do simulador, botão
"Rodar estudo ML do book", ou por `estudar_ml_book` em
`barsi/domain/book_simulado.py` com seed 42.

## O que foi simulado

Book sintético calibrado pelos candles diários oficiais já guardados no
banco (volatilidade diária e volume mediano dos últimos 500 pregões):
ordens entrando, executando e cancelando a cada passo, spread e
profundidade variando com a volatilidade, imbalance com persistência e
notícia impactante como choque declarado no modelo (salto de preço,
spread largo, cancelamento em massa). Nada disto é dado real de book:
sem fonte intradiária, o ML aprende o gerador, não o mercado.

## Critério declarado antes

A estratégia (regressão logística pura sobre imbalance, spread, taxa de
cancelamento, momentum e flag de notícia; operar na direção prevista
com probabilidade fora de 0,45–0,55, segurando um passo) só seria
promissora se o retorno médio líquido fora da amostra, já descontados
spread cruzado e custo, fosse positivo e maior que o baseline trivial
de nunca operar (zero). Treino nos primeiros 60% dos passos, teste nos
40% finais, sem embaralhar o tempo.

## Resultado (seed 42, 4.999 amostras por ticker)

| Ticker | Acurácia teste | Baseline trivial | Operações | Retorno médio líquido/operação |
|---|---|---|---|---|
| BBAS3 | 55,80% | 51,20% | 1.069 | -0,2520% |
| PETR4 | 54,40% | 50,55% | 956 | -0,1005% |
| ITUB4 | 55,85% | 51,40% | 874 | -0,1216% |
| SAPR4 | 54,15% | 51,60% | 957 | -1,3061% |

Nenhum passou no critério. A acurácia acima do baseline vem da
persistência do imbalance que o próprio gerador colocou, artefato da
simulação. Mesmo com esse sinal presenteado, cruzar o spread a cada
operação custa mais que o movimento de um passo, e o líquido fica
negativo em todos os tickers. Em SAPR4 o preço baixo torna o tick
percentualmente caro e a perda por operação é a maior.

## Leitura honesta

Comprar na baixa e vender na alta girando no book perde para não
operar neste estudo, e o mercado real ainda adiciona fila, latência,
custo de dados e concorrência profissional que a simulação não tem.
O valor aqui é educacional: ver o custo comer o sinal. Nenhuma
promessa de lucro, nenhuma recomendação de operação real.
