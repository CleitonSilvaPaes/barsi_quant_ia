# Barsi MCP (.NET) — consultas somente leitura para agentes

Servidor [MCP](https://modelcontextprotocol.io) em C#/.NET que expõe, para
um cliente MCP (assistente de código, agente de IA), consultas **somente
leitura** sobre o SQLite canônico do Barsi Quant IA. Nenhuma ferramenta
executa aporte, ordem ou alteração de dados: a conexão SQLite abre em
`Mode=ReadOnly` e a escrita é recusada pelo próprio banco (provado em
teste).

É a peça .NET do estrangulamento progressivo do sistema: Python continua
em coleta, ML e web; Rust, nos núcleos quentes e no app; este servidor é
uma borda nova e isolada, sem tocar no núcleo.

## Ferramentas

| Ferramenta | O que responde |
|---|---|
| `proventos_anunciados` | Proventos anunciados com data-com e pagamento registrados (coleta oficial B3/CVM). |
| `proventos_recebidos` | Proventos já recebidos, do mais recente para o mais antigo. |
| `alertas_ativos` | Alertas de tese/preço-teto ativos. |
| `sugestao_alocacao` | Sugestão explicável de alocação do aporte: piso de DY (padrão 9%), margem não negativa, veto DSS, teto de 40% por ativo e 50% por setor, alvo proporcional ao score, cotas inteiras, sobra em caixa e motivo por sugestão. Sem orçamento informado, usa o aporte mensal configurado. **Não é ordem.** |
| `caixa_e_aportes` | Caixa canônico (âncora manual do usuário mais movimentos RDB do OFX posteriores, sem vazar outro usuário; sem âncora, caixa nulo declarado, nunca estimado), aporte mensal vigente, patrimônio em bolsa e total bolsa + caixa. |
| `resumo_dss_feedback` | Previsões do DSS registradas contra o desfecho real: métricas agregadas em SQL sobre a tabela inteira do usuário (total, conferidas, aguardando, sustentou, cortou) e acurácia fora da amostra ao lado do baseline trivial de prever sempre "sustentou", sobre as mesmas conferidas. O `limite` corta só a página de previsões exibida, nunca a contagem. Sem conferidas, acurácias nulas declaradas. |
| `radar_fiis` | FIIs da carteira (setor FII ou ticker terminado em 11) com preço, dividendo projetado, DY calculado, margem de segurança e quantidade, ordenados pela margem. |

Todas aceitam `limite` (1–200) quando listam itens. Tabela ausente ou
vazia retorna lista vazia honesta, nunca dado inventado.

## Arquitetura

```
cliente MCP ──stdio JSON-RPC──> BarsiMcp (.NET)
                                  │  Mode=ReadOnly
                                  ▼
                        memory/barsi_memory.db (SQLite canônico)
```

- `BarsiMcp/Program.cs` — protocolo MCP por stdio (`initialize`,
  `ping`, `tools/list`, `tools/call`), sem framework web: o servidor só
  existe enquanto o cliente o mantém aberto, local, sem porta aberta.
- `BarsiMcp/BarsiTools.cs` — as sete consultas e a porta fiel das
  regras de `domain/allocation.py` (mesmos limiares e tetos).
- `BarsiMcp.Tests/` — testes com banco temporário e dados fictícios
  anonimizados; nunca toca o banco canônico.

Dependência única: `Microsoft.Data.Sqlite`. A biblioteca nativa é
fixada numa versão corrigida (aviso GHSA-2m69-gcr7-jv3q).

## Como compilar e testar

Requer SDK .NET 10 (versão usada no desenvolvimento e nos testes:
10.0.405; o projeto mira `net10.0`).

Da raiz do repositório:

```bash
dotnet build mcp-dotnet/BarsiMcp
dotnet run --project mcp-dotnet/BarsiMcp.Tests
```

Saída esperada dos testes: 14 verificações `ok` e
`TODOS OS TESTES PASSARAM` (conferido do zero, sem `bin/`/`obj/`
prévios, em 2026-12-28 com SDK 10.0.405).

## Como conectar um cliente MCP

O caminho do banco vem da variável `BARSI_DB_PATH` (ou do primeiro
argumento); o padrão é `memory/barsi_memory.db` relativo ao diretório
atual. Exemplo de configuração de cliente MCP (ajuste os caminhos):

```json
{
  "mcpServers": {
    "barsi": {
      "command": "dotnet",
      "args": ["run", "--project", "mcp-dotnet/BarsiMcp"],
      "env": { "BARSI_DB_PATH": "memory/barsi_memory.db" }
    }
  }
}
```

Acesso é local, pelo processo do cliente. Nunca exponha este servidor
publicamente com dados reais: ele foi desenhado para stdio local.

## Demonstração executável do zero (sem dado real)

Cria um banco fictício em `/tmp` e fala MCP por stdio com o servidor,
da raiz do repositório. Nada aqui toca o banco canônico:

```bash
python3 - <<'PY'
import sqlite3, os
p = "/tmp/barsi-mcp-demo.db"
if os.path.exists(p):
    os.remove(p)
c = sqlite3.connect(p)
c.executescript("""
CREATE TABLE proventos_anunciados (id INTEGER PRIMARY KEY, ticker TEXT, tipo TEXT,
    valor_por_acao REAL, data_com TEXT, data_pagamento TEXT, fonte TEXT);
INSERT INTO proventos_anunciados VALUES (1,'EXEMPLO3','jcp',0.10,'2027-01-15','2027-02-01','oficial');
CREATE TABLE positions (ticker TEXT PRIMARY KEY, setor TEXT, qtd_antes INTEGER,
    qtd_aporte INTEGER, preco_atual REAL, div_proj REAL, margem_seguranca REAL);
INSERT INTO positions VALUES ('EXEMPLO11','fiis',100,0,10.0,0.96,5.0),
    ('EXEMPLO3','bancos',50,0,20.0,1.0,10.0);
CREATE TABLE saldo_caixa_registros (id INTEGER PRIMARY KEY, user_id INTEGER,
    data TEXT, valor REAL, fonte TEXT);
INSERT INTO saldo_caixa_registros VALUES (1,1,'2026-12-26',1200.0,'manual');
CREATE TABLE transacoes (id INTEGER PRIMARY KEY, user_id INTEGER, data TEXT,
    tipo TEXT, valor REAL, categoria TEXT);
INSERT INTO transacoes VALUES (1,1,'2026-12-27','DEBIT',-300.0,'Reserva / RDB');
CREATE TABLE aporte_mensal_config (id INTEGER PRIMARY KEY, user_id INTEGER,
    valor REAL, vigencia_inicio TEXT);
INSERT INTO aporte_mensal_config VALUES (1,1,750.0,'2026-12-26');
""")
c.commit()
c.close()
print("banco demo criado em /tmp/barsi-mcp-demo.db")
PY
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05"}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"proventos_anunciados","arguments":{"limite":5}}}' \
  '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"caixa_e_aportes","arguments":{}}}' \
  '{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"radar_fiis","arguments":{"limite":5}}}' \
  | BARSI_DB_PATH=/tmp/barsi-mcp-demo.db dotnet run --project mcp-dotnet/BarsiMcp
```

Saída esperada: 5 linhas JSON-RPC. A de `id:2` lista as 7
ferramentas; os `structuredContent` das chamadas são os trechos da
seção seguinte (`EXEMPLO3` anunciado, caixa 1500 = âncora 1200 +
RDB 300, `EXEMPLO11` com DY 9,6%). Se o arquivo do banco não existir,
a chamada volta erro JSON-RPC `-32603` declarado — tabela ausente
num banco existente é que volta lista vazia honesta.

## Exemplos anonimizados

Com o banco de demonstração acima, a conversa MCP é:

```jsonc
// cliente -> servidor
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05"}}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"proventos_anunciados","arguments":{"limite":5}}}

// servidor -> cliente (trecho)
{"jsonrpc":"2.0","id":2,"result":{"tools":[{"name":"proventos_anunciados", "...": "..."}]}}
{"jsonrpc":"2.0","id":3,"result":{"structuredContent":{"proventos_anunciados":[
  {"ticker":"EXEMPLO3","tipo":"jcp","valor_por_acao":0.1,
   "data_com":"2027-01-15","data_pagamento":"2027-02-01","fonte":"oficial"}],
  "total":1},"isError":false}}
```

Exemplos anonimizados das ferramentas mais novas (trechos de
`structuredContent`, banco de demonstração fictício):

```jsonc
// caixa_e_aportes: ancora de 1200 + aplicacao RDB posterior de 300
{"saldo_caixa_rdb":1500,"data_caixa":"2026-12-26","fonte_caixa":"manual",
 "movimentos_apos_base":1,"ajuste_apos_base":300,
 "aporte_mensal_vigente":750,"patrimonio_bolsa":2000,
 "total_bolsa_mais_caixa":3500}

// resumo_dss_feedback com limite 1: pagina de 1, metricas da tabela
// inteira (3 total, 2 conferidas); DSS acerta as 2, baseline 1 de 2
{"previsoes":[{"data":"2026-12-27","ticker":"EXEMPLO3","score":0.85,
  "decisao":"livre","modelo_versao":"teste","desfecho":null}],
 "total":3,"conferidas":2,"aguardando":1,"sustentou":1,"cortou":1,
 "acerto_dss":1.0,"acerto_baseline":0.5}

// radar_fiis: DY calculado do dividendo projetado sobre o preco
{"fiis":[{"ticker":"EXEMPLO11","setor":"fiis","preco_atual":10,
  "div_proj":0.96,"margem_seguranca":5.0,"qtd_antes":100,"dy_pct":9.6}],
 "total":1}
```

## Roteiro de apresentação (5 minutos)

Pré-voo (antes da conversa, não conta nos 5): build e testes verdes
e a demonstração acima já rodada uma vez.

1. **O problema** (1 min): um agente de IA consultar a carteira sem
   acesso direto ao banco e sem poder escrever nada. Mostrar
   `tools/list`: 7 ferramentas, todas de consulta.
2. **A fronteira** (1 min): somente leitura em três camadas — só
   existem ferramentas de consulta, a conexão SQLite abre
   `Mode=ReadOnly` e o teste prova que a escrita é recusada pelo
   banco. Transporte stdio: sem porta aberta, o processo só existe
   enquanto o cliente o mantém.
3. **O domínio** (2 min): `proventos_anunciados` separa data-com
   (quem tem direito) de pagamento (quando cai) — é corporate
   action, não só "dividendo"; `caixa_e_aportes` mostra âncora
   manual + movimentos RDB sem estimar saldo; `sugestao_alocacao`
   aplica piso de DY de 9%, margem, veto DSS e tetos por ativo/setor
   com motivo por sugestão e sobra em caixa. Decisão continua humana.
4. **A arquitetura maior** (30 s): estrangulamento progressivo —
   Python em coleta/ML/web, Rust nos núcleos e no app, .NET nesta
   borda MCP; a peça irmã é o gRPC + Arrow em `market-data-dotnet/`.
5. **Limites honestos** (30 s): sugestão não é recomendação nem
   ordem; dado ausente volta vazio declarado; roda local, não na
   TV Box; um investidor só (ver Limites).

Perguntas prováveis de entrevista, resposta curta:

- *Por que MCP e não uma API REST?* O consumidor é um agente: o
  protocolo entrega descoberta de ferramentas (`tools/list`) com
  schema de entrada, e stdio dispensa porta, TLS e autenticação
  neste uso local. REST voltaria se o consumidor fosse outro serviço.
- *Como garante que o agente não escreve?* Não existe ferramenta de
  escrita e a conexão é somente leitura no banco; o teste tenta
  escrever pela mesma conexão e a escrita falha.
- *A regra de alocação duplicada em C# não diverge do Python?*
  Pode divergir: é o custo declarado da porta. Os limiares espelham
  `domain/allocation.py` e os testes fixam o comportamento; o passo
  seguinte seria um teste de paridade automático entre as duas
  implementações, como já existe para o motor Rust.
- *O que o `resumo_dss_feedback` prova?* Acurácia fora da amostra
  sempre ao lado do baseline trivial (prever sempre "sustentou")
  sobre as mesmas previsões conferidas — sem conferidas, os dois
  números voltam nulos, nunca inventados.
- *E para vários usuários/produção?* Filtrar todas as consultas por
  tenant (hoje caixa e DSS filtram por `BARSI_USER_ID`; `positions`
  é tabela de usuário único no schema canônico), autenticação do
  cliente e versionamento do contrato das ferramentas.

## CI

O job `mcp-dotnet` já existe em `.github/workflows/ci.yml`, entra no
gate `ci-success` e roda, nesta ordem: build deste servidor, os 14
testes, build do `market-data-dotnet/` (gRPC + Arrow) e os testes
dele — os mesmos comandos dos READMEs, com SDK `10.0.x`. Nada a
adicionar; se o job mudar, este guia muda junto.

## Limites

- Roda na máquina de desenvolvimento/cliente, não na TV Box: o runtime
  .NET não compensa na caixa ARM64 de ~875 MB para uma consulta local.
- A sugestão de alocação espelha as regras do domínio Python; se as
  regras mudarem lá, esta porta precisa acompanhar (mesmo cuidado da
  paridade do motor Rust).
- Um investidor só, local: `BARSI_USER_ID` (padrão 1) filtra caixa e
  DSS; `positions` não tem `user_id` no schema canônico, então
  multiusuário exigiria filtro em todas as consultas antes de
  qualquer exposição.
- Arquivo de banco inexistente volta erro JSON-RPC declarado;
  tabela ausente num banco existente volta lista vazia.
- Sem dado pessoal, segredo ou credencial neste código, testes ou guia.
  Publicar ou apresentar fora daqui é decisão do investidor.
