# Otimizacao de carregamento e treinamento — medido na TV Box

Data: 2027-01-01. Pedido do investidor: carregamento das
informacoes lento, otimizar junto com o treinamento, seguindo o
roadmap 2027. Medicao antes/depois na caixa, sem mudar regra de
decisao, dataset point-in-time, criterio nem promover modelo.

## Onde o tempo ia (antes, na caixa)

- Cada conexao SQLite nova: ~9 ms na primeira consulta real
  (banco de 32 MB no armazenamento lento). Uma query na conexao ja
  aberta: 0,45 ms.
- `BudgetRepository()` por requisicao: ~89 ms de mediana, porque
  cada instancia rodava schema completo, migracoes e 4 seeds.
- Snapshot de sincronizacao: ~142-158 ms, com 12 conexoes novas.
- `price_history` relido por endpoint quant: ~65 ms por leitura
  (10 ativos, 508 pregoes), e a tela quant chama risco,
  correlacao, clusters, fronteira e trade por ticker.
- Resumo COTAHIST: ~682 ms, duas varreduras das 192 mil linhas.
- Treinamento: `build_samples` 11,78 s no host para 14.196
  amostras sinteticas no tamanho do universo real (84 tickers,
  180 cortes), reparseando datas e reescaneando tudo a cada corte;
  na caixa, multiplo disso. Coleta yfinance sequencial, 84
  tickers, rede como gargalo.

## O que mudou

- Conexao SQLite reutilizada por thread
  (`adapters/history/conexao.py`), pragmas uma vez, commit no
  bloco mais externo, rollback em excecao. Chave por
  caminho+inode: troca atomica de replica abre conexao nova e o
  WAL do arquivo velho e isolado antes de fechar, para o
  checkpoint nao aplicar frames antigos sobre o arquivo novo.
- Schema/seeds uma vez por arquivo por processo; versao
  divergente reinicializa.
- Series de `price_history` e resumo COTAHIST em cache
  invalidado por stat do banco e do WAL: qualquer escrita muda o
  stat e a proxima leitura remonta. Nunca preco velho como novo.
  Resumo com uma varredura so, totais derivados por ticker.
- Templates em cache invalidado por mtime/tamanho.
- `build_samples` linear: datas parseadas uma vez, somas por
  bisect na fatia cronologica, fundamento mesclado incremental.
  Amostras identicas bit a bit as da versao sequencial no teste
  sintetico (mesmo hash), 11,78 s -> 0,49 s no host.
- Coleta do treino em paralelo (8 threads), achatando na ordem
  de entrada e com falha isolada por ticker: mesma saida.

## Limites honestos

- Monte Carlo (~48 ms) e fronteira (~23 ms) seguem calculando a
  cada chamada; sao simulacao com semente, nao dado velho
  disfarcado, e nao foram cacheados.
- Conexao reutilizada e por thread: o primeiro acesso de cada
  thread do pool ainda paga a abertura uma vez.
- Coleta paralela depende da fonte externa aceitar; falha de um
  ticker continua isolada e declarada pela ausencia dele.
