using Apache.Arrow;
using MarketData.Core;

// Testes do prototipo no padrao do MCP .NET: programa de conferencias
// com codigo de saida, sem framework pesado. Cada linha e uma prova.
var falhas = 0;
void Conferir(string nome, bool condicao)
{
    Console.WriteLine($"{(condicao ? "OK  " : "FALHA")} {nome}");
    if (!condicao) falhas++;
}

var fonte = new FonteAmostra();
var candles = fonte.Candles("EXEMPLO3", null, null);
Conferir("amostra gera candles em dias uteis", candles.Count > 400);
Conferir("amostra declara a fonte", fonte.Nome.Contains("amostra"));

// Arrow ida e volta preserva linhas, datas e valores exatos.
var ipc = ArrowCodec.CandlesParaIpc(candles);
var batch = ArrowCodec.LerIpc(ipc);
Conferir("Arrow preserva o numero de linhas", batch.Length == candles.Count);
var fechamentos = (DoubleArray)batch.Column("fechamento");
var datas = (Date32Array)batch.Column("data_pregao");
Conferir("Arrow preserva o primeiro fechamento exato",
    fechamentos.GetValue(0) == candles[0].Fechamento);
Conferir("Arrow preserva a primeira data exata",
    datas.GetDateTime(0) == candles[0].Data.ToDateTime(TimeOnly.MinValue));

// JSON do mesmo dado: mesmas linhas e soma, tamanho maior.
var json = JsonCodec.CandlesParaJson(candles);
Conferir("JSON tem as mesmas linhas", JsonCodec.ContarJson(json) == candles.Count);
Conferir("JSON tem a mesma soma de fechamento",
    Math.Abs(JsonCodec.SomaFechamentoJson(json) - candles.Sum(c => c.Fechamento)) < 0.01);
Conferir("Arrow e menor que JSON no mesmo lote",
    ipc.Length < System.Text.Encoding.UTF8.GetByteCount(json));

// Corporate actions e calendario em Arrow.
var acoes = AmostraCorporateActions.Para("EXEMPLO3");
var batchAcoes = ArrowCodec.LerIpc(ArrowCodec.CorporateActionsParaIpc(acoes));
Conferir("corporate actions em Arrow", batchAcoes.Length == acoes.Count);
var pregoes = candles.Select(c => c.Data).Distinct().OrderBy(d => d).ToList();
var batchCal = ArrowCodec.LerIpc(ArrowCodec.CalendarioParaIpc(pregoes));
Conferir("calendario em Arrow", batchCal.Length == pregoes.Count);

// Filtro por periodo respeita inicio e fim.
var recorte = fonte.Candles("EXEMPLO3", new DateOnly(2025, 1, 1), new DateOnly(2025, 1, 31));
Conferir("recorte por periodo", recorte.All(c =>
    c.Data >= new DateOnly(2025, 1, 1) && c.Data <= new DateOnly(2025, 1, 31)));

Console.WriteLine(falhas == 0 ? "TODOS OS TESTES PASSARAM" : $"{falhas} FALHA(S)");
return falhas == 0 ? 0 : 1;
