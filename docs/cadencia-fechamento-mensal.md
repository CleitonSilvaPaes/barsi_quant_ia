# Cadência mensal de fechamento

Rotina curta e repetível de virada de mês. As datas são relativas ao
pregão e ao salário, não ao dia 1: o valor do aporte vira no dia 1,
mas o dinheiro do aporte existe a partir do recebimento (dia 5 ou 8).

## O roteiro

| Quando | Quem | O quê |
|---|---|---|
| Último pregão do mês | Sistema (caixa ligada) | Varredura das 9h coleta proventos e data-com; snapshot mensal grava a posição do mês |
| Primeiro pregão do mês seguinte | Sistema (caixa ligada) | Varredura coleta o rendimento deliberado no fim do mês anterior (FIIs) e carimba sucesso |
| Quando o mês fecha | O investidor | Gera e importa o OFX do mês fechado; é ele que traz os movimentos RDB posteriores à âncora do caixa |
| Depois do salário (dia 5 ou 8) | O investidor, com a sugestão da tela | Aporte do mês novo no valor configurado vigente, ou o dinheiro espera em caixa se nada passar no piso de DY |
| A qualquer momento | Conferência automática | Card "Fechamento do mês anterior" na home e `GET /api/fechamento-mensal` leem o estado sem escrever nada |

## O que a conferência lê

Somente leitura sobre o banco canônico, por usuário, declarando
pendência em vez de inventar número:

1. **Snapshot do mês** gravado, com data, patrimônio em bolsa e cotas.
2. **Âncora do caixa** e a idade dela no fim do mês; âncora de mês
   anterior é pendência até o OFX do mês ou um registro novo.
3. **OFX do mês**: transações do mês importadas são a evidência.
4. **Varredura pós-fechamento** com sucesso depois do fim do mês.
5. **Proventos do mês** recebidos (informativo: zero pode ser verdade).
6. **Aporte configurado** vigente e o próximo programado, se houver.

`fechado` só é verdadeiro sem nenhuma pendência. Proventos não
bloqueiam o fechamento.

## Prova do item

Dois fechamentos seguidos rodando pelo roteiro, com snapshot gravado,
caixa reconciliado e pendências declaradas. Janeiro de 2027 prova o
fechamento de dezembro de 2026 (OFX dele, rendimento dos FIIs na
varredura do primeiro pregão, aporte depois do salário); fevereiro
prova o fechamento de janeiro já sem conferência artesanal.
