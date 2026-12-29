# Sentimento no Trade Score (roadmap 3.4)

Data: 2026-12-29. Decisao do investidor: buscar fonte de sentimento
em vez de remover o componente vazio.

## Fonte escolhida

Google News RSS publico, sem chave paga e sem conta nova. O projeto
ja tinha adapter dessa fonte; a consulta antiga
("ticker dividendos proventos B3") enviesava o lexico, porque toda
manchete trazia "dividendo/provento". A coleta nova consulta so o
ticker e filtra manchete com o ticker no titulo.

Alternativas recusadas: fonte paga/com chave (bolsai, brapi e afins,
ja nao adotadas no projeto) e rede social (sinal fraco de varejo,
manutencao permanente, conta/chave).

## Regras

- Janela de 14 dias, minimo de 3 manchetes com o ticker e 3
  pontuadas pelo lexico financeiro existente (negacao inverte).
- Encolhimento por evidencia n/(n+2): pouca manchete puxa o score
  para o centro em vez de fingir conviccao.
- Abaixo do minimo, fonte fora ou dado velho: componente sai da
  conta com motivo declarado na tela. Nunca neutro disfarcado.
- Cache de 24h e historico completo em `sentimento_trade`
  (schema v14) para avaliacao fora da amostra.
- Coleta na varredura das 9h para a carteira e sob demanda na tela
  quando o cache vence; falha isolada por ticker, pausa entre
  consultas e HTTP 429 interrompe a coleta do dia.
- Tela declara fonte, manchetes, idade da noticia mais recente e
  idade da coleta.

## Peso e criterio para aumentar

Peso pequeno de **5%** (tecnica/fundamental/risco/tese reescalados
para 95%; sem sentimento, reescalados para 100%).

Aumentar so com: 6+ meses e 100+ ticker-dias registrados **e**
estudo walk-forward, com criterio declarado antes de ver o numero,
mostrando que o componente melhora a ordenacao do Trade Score
contra o mesmo score sem sentimento. Sem isso, o peso nao sobe e
o componente pode voltar a sair se a fonte degradar.

Trade Score continua estudo explicavel: sem ordem e sem
recomendacao personalizada.

## Validacao real da coleta (2026-12-29)

Coleta ao vivo em banco temporario, antes do limite da fonte:

- PETR4: 39 manchetes em 14 dias, so 2 pontuadas pelo lexico ->
  excluido declarado (a primeira versao sem minimo de pontuadas
  gerava componente extremo vindo de 2 manchetes; corrigido).
- BBAS3: 28 manchetes, 6 pontuadas -> componente 39,5, neutro.
- ITUB4: 19 manchetes, 1 pontuada -> excluido declarado.
- MXRF11 e SAPR4: 1-2 manchetes em 14 dias -> excluidos.
- A fonte respondeu HTTP 429 apos consultas seguidas de validacao;
  por isso pausa entre tickers e interrupcao no 429 entraram no
  desenho. Cobertura por ticker e irregular: FII e empresa com
  pouca noticia ficam fora da conta na maioria dos dias, declarado.

Leitura honesta: sentimento de manchete com lexico simples e sinal
fraco. O valor desta etapa e medir com historico registrado, nao
afirmar vantagem.
