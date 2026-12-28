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

```bash
cd mcp-dotnet
dotnet build BarsiMcp
dotnet run --project BarsiMcp.Tests
```

Saída esperada dos testes: 14 verificações `ok` e
`TODOS OS TESTES PASSARAM`.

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

## Demonstração (exemplos anonimizados)

Com um banco de demonstração contendo um anúncio fictício
`EXEMPLO3`, a conversa MCP é:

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
{"saldo_caixa_rdb":1500.0,"data_caixa":"2026-12-26","fonte_caixa":"manual",
 "movimentos_apos_base":1,"ajuste_apos_base":300.0,
 "aporte_mensal_vigente":750.0,"patrimonio_bolsa":2000.0,
 "total_bolsa_mais_caixa":3500.0}

// resumo_dss_feedback com limite 1: pagina de 1, metricas da tabela
// inteira (3 total, 2 conferidas); DSS acerta as 2, baseline 1 de 2
{"previsoes":[{"data":"2026-12-27","ticker":"EXEMPLO3","score":0.85,
  "decisao":"livre","modelo_versao":"teste","desfecho":null}],
 "total":3,"conferidas":2,"aguardando":1,"sustentou":1,"cortou":1,
 "acerto_dss":1.0,"acerto_baseline":0.5}

// radar_fiis: DY calculado do dividendo projetado sobre o preco
{"fiis":[{"ticker":"EXEMPLO11","setor":"fiis","preco_atual":10.0,
  "div_proj":0.96,"margem_seguranca":5.0,"qtd_antes":100,"dy_pct":9.6}],
 "total":1}
```

Roteiro de apresentação (5 minutos):

1. **O problema**: um agente de IA consultar a carteira sem acesso
   direto ao banco e sem poder escrever nada.
2. **A fronteira**: somente leitura garantida em três camadas — só
   existem ferramentas de consulta, a conexão é `ReadOnly` e o teste
   prova que a escrita é recusada.
3. **A regra de negócio**: `sugestao_alocacao` mostra as regras Barsi
   (piso de DY, preço-teto, veto DSS, tetos) com motivo por sugestão —
   decisão continua humana.
4. **A arquitetura maior**: estrangulamento progressivo — Python em
   coleta/ML/web, Rust nos núcleos e no app, .NET nesta borda MCP.
5. **Limites honestos**: sugestão não é recomendação nem ordem; dado
   ausente volta vazio declarado; o servidor roda local, não na TV Box.

## CI

Para compilar e testar no GitHub Actions, adicione um job ao workflow
de CI (trecho pronto; a edição de workflow é manual):

```yaml
  mcp-dotnet:
    name: MCP .NET (build + testes)
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-dotnet@v4
        with:
          dotnet-version: "10.0.x"
      - name: Build do servidor MCP
        run: dotnet build mcp-dotnet/BarsiMcp
      - name: Testes do MCP
        run: dotnet run --project mcp-dotnet/BarsiMcp.Tests
```

## Limites

- Roda na máquina de desenvolvimento/cliente, não na TV Box: o runtime
  .NET não compensa na caixa ARM64 de ~875 MB para uma consulta local.
- A sugestão de alocação espelha as regras do domínio Python; se as
  regras mudarem lá, esta porta precisa acompanhar (mesmo cuidado da
  paridade do motor Rust).
- Sem dado pessoal, segredo ou credencial neste código, testes ou guia.
