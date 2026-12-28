# Market data gRPC + Apache Arrow (.NET) — estudo

Estudo dentro do repositório, no mesmo padrão do `mcp-dotnet/`:
borda .NET isolada e somente leitura, sem tocar na produção. Nada
aqui roda no servidor de produção, abre porta em produção ou altera
o banco canônico. Serve o domínio que já existe — candles do
COTAHIST, corporate actions (proventos com data-com) e calendário
de pregão — pelo transporte gRPC com lote Apache Arrow.

## O que é cada peça

- **gRPC** é o transporte: contrato em `proto/market_data.proto`,
  HTTP/2, chamadas tipadas e streaming server-side. O `.proto` é a
  interface pública estável; trocar o transporte não muda quem consome.
- **Apache Arrow** é o formato do lote: colunar e tipado. Cada coluna é
  um vetor contíguo (`DoubleArray`, `Date32Array`), lido sem
  desserializar linha a linha. Data vira `Date32` (dias desde a época):
  sem fuso, sem texto, exata — o cuidado com timestamp que a vaga pede.
- Juntos, gRPC + Arrow em lote é o desenho do **Arrow Flight**. Aqui o
  lote Arrow viaja dentro da resposta gRPC, que é o passo de estudo;
  Flight de verdade fatia o lote em vários `RecordBatch` no streaming.

Ligação com o domínio da vaga: candles são quotes/histórico;
corporate actions são proventos com data-com e pagamento; calendário
sai dos dias em que houve pregão de verdade na fonte. Order book é o
próximo passo natural: o mesmo streaming server-side servindo níveis
do book do simulador.

## Arquitetura

```
proto/market_data.proto          contrato (interface pública)
src/MarketData.Core/             fonte de dados + codecs Arrow/JSON
src/MarketData.Server/           serviço gRPC (ASP.NET Core, .NET 10)
src/MarketData.Client/           cliente de demonstração + medição
src/MarketData.Tests/            conferências com código de saída
```

Métodos do serviço: `GetCandlesBatch` (Arrow), `GetCandlesJson` (mesmo
dado em JSON, só para comparar), `StreamCandles` (streaming),
`GetCorporateActions` (Arrow, amostra anonimizada declarada) e
`GetTradingCalendar` (Arrow).

Fonte de dados: variável `BARSI_COTAHIST_DB` apontando para a cópia
filtrada do COTAHIST, aberta em **somente leitura**
(`Mode=ReadOnly`) — nunca escreve no banco canônico. Sem a variável,
amostra determinística declarada no nome da fonte. Corporate actions
são amostra anonimizada declarada; produção leria a tabela de
proventos anunciados.

## Como rodar do zero

Pré-requisito: SDK .NET 10 (conferido em 2026-12-28 com 10.0.405,
build limpo sem `bin/`/`obj/` prévios). Todos os comandos da raiz do
repositório.

Testes primeiro (11 verificações `OK` e `TODOS OS TESTES PASSARAM`):

```bash
dotnet build market-data-dotnet/src/MarketData.Server
dotnet run --project market-data-dotnet/src/MarketData.Tests
```

### Opção A — amostra declarada, sem banco nenhum

```bash
# terminal 1 — servidor (porta 5180, HTTP/2 sem TLS em localhost)
dotnet run --project market-data-dotnet/src/MarketData.Server -c Release
# esperar: fonte de candles: amostra_deterministica_declarada
#          Now listening on: http://localhost:5180

# terminal 2 — cliente
dotnet run --project market-data-dotnet/src/MarketData.Client -c Release -- EXEMPLO3
```

Saída esperada do cliente (tempos variam, tamanhos não): 521 linhas,
Arrow 39.056 bytes contra JSON 119.269 bytes (razão 3,05x),
streaming com as mesmas 521 linhas, 3 corporate actions de amostra,
calendário com 521 dias e `CONFERENCIA OK`. Encerrar o servidor com
Ctrl+C no terminal 1.

Atenção honesta: a amostra gera candles para **qualquer** ticker que
se peça, inclusive um real. O que denuncia a origem é a primeira
linha do cliente, `fonte: amostra_deterministica_declarada` — confira
sempre. Na amostra, o "calendário" são dias úteis de segunda a sexta,
sem feriados de bolsa; calendário de pregão de verdade só na opção B.

### Opção B — dado real somente leitura

Com uma cópia filtrada do COTAHIST (tabela `precos_brutos_b3`):

```bash
# terminal 1
BARSI_COTAHIST_DB=/caminho/cotahist-brutos-2011-2026.db \
  dotnet run --project market-data-dotnet/src/MarketData.Server -c Release
# esperar: fonte de candles: cotahist_b3_somente_leitura

# terminal 2 — um ticker, depois o lote inteiro
dotnet run --project market-data-dotnet/src/MarketData.Client -c Release -- PETR4
dotnet run --project market-data-dotnet/src/MarketData.Client -c Release -- '*'
```

Sem `BARSI_COTAHIST_DB` (ou com caminho inexistente), o servidor cai
para a amostra declarada — a linha `fonte:` do cliente diz qual das
duas respondeu. O cliente sem argumento pede `PETR4`, o que só faz
sentido na opção B.

## Números medidos (2026-12-28, mesma máquina, mesmo dado)

Fonte real: COTAHIST filtrado somente leitura, 2011–2026.

| Lote | Linhas | Arrow | JSON | Razão |
|---|---:|---:|---:|---:|
| PETR4 | 3.964 | 274.832 bytes | 671.670 bytes | 2,44x |
| Todos os tickers | 192.696 | 13.349.072 bytes | 32.083.055 bytes | 2,40x |

Leitura no cliente, lote inteiro aquecido (remedido em 2026-12-28,
segunda chamada seguida): Arrow ~0,11 s contra JSON ~0,73 s.
Rede+servidor varia com aquecimento (primeira chamada paga JIT e
abertura do banco); o tamanho é o número estável e reproduziu byte a
byte. Calendário derivado da fonte real: 3.964 dias com pregão,
2011-01-03 a 2026-12-23. Em lote pequeno a leitura Arrow não ganha
(overhead fixo do IPC): a vantagem medida é de lote grande, e o guia
não promete o contrário. O cliente confere que Arrow, JSON e
streaming têm as mesmas linhas e a mesma soma de fechamento antes de
declarar OK.

Dois tropeços reais que o estudo provou e o código documenta:

1. gRPC em `http://` sem HTTP/2 explícito morre com
   `HTTP_1_1_REQUIRED`: servidor precisa de endpoint `Http2` (h2c) e
   cliente da chave `Http2UnencryptedSupport`.
2. O limite padrão de mensagem gRPC é 4 MB: o lote inteiro estoura
   com `ResourceExhausted`. Aqui o limite subiu para 64 MB; produção
   com Arrow Flight fatia o lote em vez de um bloco só.

## Apresentação de 5 minutos

Pré-voo (antes da conversa): testes verdes e servidor já de pé na
opção que for mostrar; se for a amostra, dizer que é amostra.

1. **Contrato primeiro** (1 min): abrir o `.proto` e mostrar que a
   interface é o contrato — 5 métodos, números de campo estáveis;
   trocar transporte ou implementação não quebra quem consome.
2. **Lote colunar** (2 min): rodar o cliente com `*` na fonte real e
   mostrar 192.696 linhas, 13,3 MB Arrow contra 32,1 MB JSON
   (2,40x), leitura ~0,11 s contra ~0,73 s, conferência de soma OK.
   Sem a fonte real, a amostra mostra o mesmo desenho em 521 linhas
   e razão 3,05x — declarar qual dos dois está na tela.
3. **Streaming** (1 min): o mesmo dado candle a candle, como feed,
   com cancelamento do cliente parando o laço no servidor; é o
   caminho para order book, onde lote não serve.
4. **Domínio** (1 min): corporate actions com data-com e pagamento
   em Arrow (amostra declarada de 3 linhas) e calendário derivado
   dos dias em que houve pregão de verdade (3.964 dias na fonte
   real), não de regra de fim de semana. A peça irmã, MCP somente
   leitura para agentes, está em `mcp-dotnet/`.

Perguntas prováveis de entrevista, resposta curta:

- *Por que Arrow e não só gRPC com mensagens repetidas?* Candle é
  dado colunar: Arrow entrega cada coluna como vetor tipado contíguo
  (`DoubleArray`, `Date32Array`), sem repetir nome de campo por
  linha como o JSON e sem desserializar objeto a objeto. Medido:
  2,40x menor e leitura ~6–7x mais rápida no lote inteiro.
- *Por que data como `Date32`?* Pregão é um dia, não um instante:
  dias desde a época, sem fuso e sem texto, elimina a classe inteira
  de erro de timestamp em candle diário. Intraday pediria outro tipo.
- *Isso é Arrow Flight?* Não: é o lote Arrow dentro da resposta
  gRPC, o passo de estudo. Flight de verdade fatia em vários
  `RecordBatch` no streaming — que é também a resposta para o limite
  de mensagem abaixo.
- *Qual foi o tropeço real?* Dois, documentados no código: h2c sem
  endpoint `Http2` explícito morre com `HTTP_1_1_REQUIRED`, e o
  limite padrão de 4 MB por mensagem estoura no lote inteiro
  (`ResourceExhausted`); aqui subiu para 64 MB, produção fatia.
- *Lote ou streaming, quando?* Histórico e backfill: lote colunar.
  Feed e book: streaming, com backpressure e cancelamento. O mesmo
  contrato serve os dois, e a conferência prova que entregam o
  mesmo dado.
- *O que falta para produção?* TLS e autenticação, Flight fatiando
  o lote, corporate actions lendo a tabela real de proventos
  anunciados (hoje amostra declarada) e evolução de schema do
  `.proto` sem reusar número de campo.

## Limites honestos

- Estudo, não produção: sem TLS, sem autenticação, localhost.
- Arrow dentro da resposta gRPC, não Arrow Flight de verdade.
- Corporate actions são amostra anonimizada (3 linhas); candles e
  calendário vêm da fonte real somente leitura quando a variável
  está setada. Na amostra, o calendário é só dias úteis, sem
  feriados, e qualquer ticker pedido gera candles fictícios — a
  linha `fonte:` do cliente declara a origem.
- Medição em uma máquina, localhost: tamanho transfere para a rede,
  tempo absoluto não.
- Roda só na máquina de quem estuda/apresenta; produção segue em
  Python na TV Box, sem porta nova. Publicar ou apresentar fora
  daqui é decisão do investidor.

## English summary

Study prototype, isolated from production: a .NET 10 gRPC service
serving B3 daily candles (COTAHIST, read-only), corporate actions
(sample, declared) and the trading calendar as Apache Arrow record
batches, with a JSON twin endpoint for an honest size/latency
comparison and server-side streaming. Measured on 192,696 rows:
13.3 MB Arrow vs 32.1 MB JSON (2.40x), client read ~0.12 s vs ~0.88 s.
