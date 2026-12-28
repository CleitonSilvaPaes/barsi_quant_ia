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

## Como rodar

Pré-requisito: SDK .NET 10.

```bash
# terminal 1 — servidor (porta 5180, HTTP/2 sem TLS em localhost)
BARSI_COTAHIST_DB=/caminho/cotahist-brutos-2011-2026.db \
  dotnet run --project market-data-dotnet/src/MarketData.Server -c Release

# terminal 2 — cliente: um ticker, ou "*" para o lote inteiro
dotnet run --project market-data-dotnet/src/MarketData.Client -c Release -- PETR4
dotnet run --project market-data-dotnet/src/MarketData.Client -c Release -- '*'

# testes
dotnet run --project market-data-dotnet/src/MarketData.Tests -c Release
```

Sem `BARSI_COTAHIST_DB`, o servidor usa a amostra declarada e o
cliente deve pedir `EXEMPLO3`.

## Números medidos (2026-12-28, mesma máquina, mesmo dado)

Fonte real: COTAHIST filtrado somente leitura, 2011–2026.

| Lote | Linhas | Arrow | JSON | Razão |
|---|---:|---:|---:|---:|
| PETR4 | 3.964 | 274.832 bytes | 671.670 bytes | 2,44x |
| Todos os tickers | 192.696 | 13.349.072 bytes | 32.083.055 bytes | 2,40x |

Leitura no cliente, lote inteiro aquecido: Arrow ~0,12 s contra
JSON ~0,88 s. Rede+servidor varia com aquecimento (primeira chamada
paga JIT e abertura do banco); o tamanho é o número estável. O cliente
confere que Arrow, JSON e streaming têm as mesmas linhas e a mesma
soma de fechamento antes de declarar OK.

Dois tropeços reais que o estudo provou e o código documenta:

1. gRPC em `http://` sem HTTP/2 explícito morre com
   `HTTP_1_1_REQUIRED`: servidor precisa de endpoint `Http2` (h2c) e
   cliente da chave `Http2UnencryptedSupport`.
2. O limite padrão de mensagem gRPC é 4 MB: o lote inteiro estoura
   com `ResourceExhausted`. Aqui o limite subiu para 64 MB; produção
   com Arrow Flight fatia o lote em vez de um bloco só.

## Apresentação de 5 minutos

1. **Contrato primeiro** (1 min): abrir o `.proto` e mostrar que a
   interface é o contrato; transporte troca sem quebrar consumidor.
2. **Lote colunar** (2 min): rodar o cliente com `*` e mostrar
   192.696 linhas, 13,3 MB Arrow contra 32,1 MB JSON, leitura ~7x
   mais rápida, conferência de soma OK.
3. **Streaming** (1 min): o mesmo dado candle a candle, como feed;
   é o caminho para order book.
4. **Domínio** (1 min): corporate actions com data-com e calendário
   de pregão real em Arrow; fonte somente leitura, amostra declarada
   onde é amostra.

## Limites honestos

- Estudo, não produção: sem TLS, sem autenticação, localhost.
- Arrow dentro da resposta gRPC, não Arrow Flight de verdade.
- Corporate actions são amostra anonimizada; candles e calendário
  vêm da fonte real somente leitura quando a variável está setada.
- Medição em uma máquina, localhost: tamanho transfere para a rede,
  tempo absoluto não.
- Roda só na máquina de quem estuda/apresenta; produção segue em
  Python na TV Box, sem porta nova.

## English summary

Study prototype, isolated from production: a .NET 10 gRPC service
serving B3 daily candles (COTAHIST, read-only), corporate actions
(sample, declared) and the trading calendar as Apache Arrow record
batches, with a JSON twin endpoint for an honest size/latency
comparison and server-side streaming. Measured on 192,696 rows:
13.3 MB Arrow vs 32.1 MB JSON (2.40x), client read ~0.12 s vs ~0.88 s.
