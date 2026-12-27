# Preco bruto oficial (COTAHIST) no treino do DSS — estudo 2026-12-27

Pergunta: trocar as features de preco do DSS (snapshot mensal) pelo
preco bruto oficial da B3 tratado melhora o modelo fora da amostra?

## Metodo de tratamento (`training/preco_bruto.py`)

- Provento conhecido (data ex + valor): precos anteriores multiplicados
  por (preco_anterior - provento) / preco_anterior (retorno total).
- Desdobramento/grupamento detectado: salto diario alem do circuit
  breaker (queda > 32% ou alta > 55%) compativel com razao simples,
  residuo de mercado ate 12%. Salto sem razao compativel nao ajusta.
- Serie ajustada so para features de retorno (tendencia/volatilidade);
  o nivel para DY segue o preco bruto do dia. Fonte declarada por
  snapshot (`fonte_preco`).
- Eventos tratados na importacao 2011-2026: 3.280 proventos e 43
  desdobramentos/grupamentos nos 60 tickers BR.

## Vazamento encontrado no caminho

A barra mensal da fonte de snapshots vem datada no dia 1 do mes, mas o
Close e o fechamento do fim do mes: datar no dia 1 vazava ate 30 dias
de futuro para tendencia/volatilidade/DY. Corrigido em
`treino_dss.coletar` (data = ultimo dia do mes). O modelo em producao
foi treinado com esse vazamento leve nas features de preco; a proxima
promocao de modelo deve retreinar ja corrigido e revalidar.

## Walk-forward comparativo (mesmas 6.299 amostras BR, 4 janelas)

Subconjunto so BR (o COTAHIST nao tem os americanos), cortes mensais
2011-2025, rotulo sustentacao 12m, baseline trivial = sempre
"sustentou" (76,30% neste subconjunto).

| Variante | GBM acuracia | GBM AUC |
|---|---|---|
| Snapshot mensal como estava (com vazamento) | 75,87% | 0,739 |
| Snapshot mensal, data corrigida | 75,41% | 0,728 |
| COTAHIST bruto, provento + desdobramento | 74,46% | 0,712 |
| COTAHIST bruto, so desdobramento | 74,10% | 0,715 |
| Baseline trivial | 76,30% | — |

## Decisao: nao promover

O bruto tratado perde do snapshot corrigido e do baseline neste
subconjunto; promover seria trocar por pior com numero bonito de
"fonte oficial". O modelo de producao e o veto seguem como estao, e o
feedback continua registrando a versao atual.

Hipoteses do resultado (nao provadas): o snapshot mensal tem historico
anterior a 2011 (features de preco reais mais cedo) e cobre menos
tickers mortos; o retorno total mistura provento passado na tendencia
de preco, duplicando a feature de tendencia de proventos.

O que fica: o tratamento esta no codigo e testado, o treino aceita
`--db-bruto` para repetir a comparacao a cada ciclo, e o COTAHIST
segue como base oficial auditavel. Reavaliar quando houver mais anos
de bruto ou se as features de preco forem redesenhadas (ex.: retorno
sem provento com janela diaria, nao mensal).
