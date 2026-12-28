# Estrangulamento medido dos nucleos quant — item 6.3 do roadmap

Data: 2026-12-28. Medicao fora da caixa (host x86_64, Python 3.12,
mediana de reps), com carga representativa do uso real da tela
`/quant`: carteira de 10 ativos, 498 pregoes por ativo (2 anos de
`price_history`), Monte Carlo padrao da tela (2.000 simulacoes,
120 meses) e fronteira padrao (3.000 carteiras). Numero de caixa so
a caixa prova: na TV Box ARM os tempos absolutos sao maiores, a
ordem de grandeza entre nucleos e o que decide o porte. Script
reproduzivel: `python tools/bench_quant.py` (Python puro) e
`python tools/bench_quant.py --nativo` (lib compilada).

## Medido (10 ativos, tempo por chamada)

| Nucleo | Python puro | Rust (ja existia) | Onde roda hoje |
|---|---|---|---|
| Fronteira eficiente 3.000 | 2.087 ms | 1,6 ms | Rust se a lib completa carregar |
| Monte Carlo 2.000 x 120 meses | 122 ms | 6,1 ms | idem |
| Monte Carlo 2.000 x 600 meses (teto da tela) | 609 ms | 30,6 ms | idem |
| Market maker padrao | 73 ms | 3,9 ms | idem |
| Pares de correlacao | 15,3 ms | — | Python |
| Clusters k=3 | 5,4 ms | — | Python |
| Metricas de risco (10 ativos) | 2,7 ms | — | Python |
| Trade Score (1 ativo) | ~0,3 ms | — | Python |
| Kelly + CAPM + arrasto (10 ativos) | 0,02 ms | — | Python |

Estresse declarado de 60 ativos (nao e o uso atual; `price_history`
alimenta as posicoes da carteira): fronteira 9.133 ms em Python
contra 16 ms em Rust, pares de correlacao 611 ms, clusters 30 ms,
metricas 16 ms.

## Decisao: nenhum nucleo novo para portar

- Os tres nucleos que pesam (fronteira, Monte Carlo, market maker)
  ja estavam em Rust (`native/rust/src/lib.rs`, sem dependencia
  nova), com fallback Python. Portar de novo seria forcar codigo.
- O que sobra em Python soma ~24 ms por abertura da tela na escala
  real. Kelly/CAPM sao aritmetica de uma linha: porte nao se paga.
- Gatilho para revisitar: `pares_correlacao` passa de ~0,6 s se o
  universo da tela crescer para dezenas de ativos; ai o porte (ou
  pre-computar retornos por ativo uma vez) entra com medicao nova.

## O risco real que a medicao achou: fallback silencioso

A lib C de referencia (`native/c/`) exporta so TinyMLP/logistico;
Monte Carlo, fronteira e market maker so existem na lib Rust. O
loader antigo parava na primeira lib carregavel: com a C presente
antes da Rust nos candidatos, a fronteira caia para os 2,1 s de
Python puro sem nenhum aviso. Correcao nesta etapa:
`native_core._selecionar_lib` prefere a lib com os simbolos quant
(caminho explicito `BARSI_NATIVE_LIB` continua respeitado), e
`native_core.motor_ativo()` declara qual motor esta valendo, para
conferir na caixa no proximo deploy em vez de adivinhar.

## Paridade: declarada, nao fingida

- Alocacao (porte anterior): paridade exata, 212 casos, zero
  divergencia. Nao mudou nesta etapa.
- Monte Carlo e fronteira: **sem paridade exata** entre Rust e
  Python, porque os geradores aleatorios diferem (xorshift proprio
  contra `random` do Python) e a fronteira Rust compara Sharpe/vol
  ja arredondados enquanto o Python compara os valores crus. No
  mesmo insumo medido, os percentis do Monte Carlo divergiram
  -0,31% / -0,12% / +2,43% (p10/p50/p90): equivalencia estatistica
  de simulacao, nao igualdade numerica. Cada caminho e
  deterministico com a mesma seed (repeticao identica conferida).
  Sao numeros de tela de simulacao; nenhuma decisao de aporte le
  esses valores. Se um dia paridade exata for exigida, o
  pre-requisito e unificar o gerador, nao portar mais nucleo.
- Python continua decidindo em producao onde decidia; nada nesta
  etapa muda comportamento numerico do caminho que ja rodava,
  exceto nao cair mais na lib parcial quando a completa existe.

## Limites honestos

- Tempos sao do host, nao da TV Box; a prova na caixa (motor ativo
  e tempo da fronteira) fica para o proximo deploy autorizado.
- Series sinteticas com volatilidade tipica; serie real muda os
  milissegundos, nao a ordem de grandeza.
