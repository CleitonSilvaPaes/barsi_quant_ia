using System.Diagnostics;
using System.Text;
using Apache.Arrow;
using Grpc.Net.Client;
using MarketData.Core;
using MarketData.Grpc;

// Cliente de demonstracao: consome o servico gRPC, confere os numeros
// entre Arrow, JSON e streaming, e mede tamanho/tempo dos dois formatos
// com o mesmo dado, na mesma maquina. Uso:
//   dotnet run --project src/MarketData.Client -- [ticker] [endereco]
// ticker "*" compara o lote inteiro da fonte.
var ticker = args.Length > 0 ? args[0] : "PETR4";
var endereco = args.Length > 1 ? args[1] : "http://localhost:5180";

// HTTP/2 sem TLS (h2c) em localhost precisa desta chave no cliente.
AppContext.SetSwitch("System.Net.Http.SocketsHttpHandler.Http2UnencryptedSupport", true);
using var canal = GrpcChannel.ForAddress(endereco, new GrpcChannelOptions
{
    MaxReceiveMessageSize = 64 * 1024 * 1024, // idem servidor: lote inteiro > 4 MB
});
var cliente = new MarketData.Grpc.MarketData.MarketDataClient(canal);
var pedido = new CandleRequest { Ticker = ticker };

// --- Arrow em lote ---
var sw = Stopwatch.StartNew();
var loteArrow = await cliente.GetCandlesBatchAsync(pedido);
var tempoArrowRede = sw.Elapsed;
sw.Restart();
var batch = ArrowCodec.LerIpc(loteArrow.ArrowIpc.ToByteArray());
var fechamentos = (DoubleArray)batch.Column("fechamento");
var datas = (Date32Array)batch.Column("data_pregao");
double somaArrow = 0;
for (var i = 0; i < batch.Length; i++) somaArrow += fechamentos.GetValue(i) ?? 0;
var tempoArrowLeitura = sw.Elapsed;
Console.WriteLine($"fonte: {loteArrow.Fonte}");
Console.WriteLine($"Arrow: {batch.Length} linhas, {loteArrow.ArrowIpc.Length:N0} bytes, " +
    $"rede+servidor {tempoArrowRede.TotalMilliseconds:F1} ms, leitura {tempoArrowLeitura.TotalMilliseconds:F1} ms");
var menorData = DateTime.MaxValue; var maiorData = DateTime.MinValue;
for (var i = 0; i < batch.Length; i++)
{
    var d = datas.GetDateTime(i)!.Value;
    if (d < menorData) menorData = d;
    if (d > maiorData) maiorData = d;
}
Console.WriteLine($"  pregoes de {menorData:yyyy-MM-dd} a {maiorData:yyyy-MM-dd}, soma fechamento {somaArrow:F2}");

// --- JSON, mesmo dado ---
sw.Restart();
var loteJson = await cliente.GetCandlesJsonAsync(pedido);
var tempoJsonRede = sw.Elapsed;
sw.Restart();
var linhasJson = JsonCodec.ContarJson(loteJson.Json);
var somaJson = JsonCodec.SomaFechamentoJson(loteJson.Json);
var tempoJsonLeitura = sw.Elapsed;
var bytesJson = Encoding.UTF8.GetByteCount(loteJson.Json);
Console.WriteLine($"JSON : {linhasJson} linhas, {bytesJson:N0} bytes, " +
    $"rede+servidor {tempoJsonRede.TotalMilliseconds:F1} ms, leitura {tempoJsonLeitura.TotalMilliseconds:F1} ms");
Console.WriteLine($"razao de tamanho JSON/Arrow: {(double)bytesJson / loteArrow.ArrowIpc.Length:F2}x");

// --- Streaming ---
sw.Restart();
long viaStream = 0;
double somaStream = 0;
using (var chamada = cliente.StreamCandles(pedido))
{
    while (await chamada.ResponseStream.MoveNext(CancellationToken.None))
    {
        viaStream++;
        somaStream += chamada.ResponseStream.Current.Fechamento;
    }
}
Console.WriteLine($"streaming: {viaStream} candles em {sw.Elapsed.TotalMilliseconds:F1} ms");

// --- Corporate actions e calendario ---
var acoes = await cliente.GetCorporateActionsAsync(
    new CorporateActionRequest { Ticker = ticker == "*" ? "EXEMPLO3" : ticker });
var batchAcoes = ArrowCodec.LerIpc(acoes.ArrowIpc.ToByteArray());
Console.WriteLine($"corporate actions (amostra declarada): {batchAcoes.Length} linhas Arrow");
var calendario = await cliente.GetTradingCalendarAsync(new CalendarRequest());
Console.WriteLine($"calendario de pregao: {calendario.Linhas} dias com pregao na fonte");

// --- Conferencia ---
var ok = batch.Length == linhasJson
    && batch.Length == viaStream
    && Math.Abs(somaArrow - somaJson) < 0.01
    && Math.Abs(somaArrow - somaStream) < 0.01;
Console.WriteLine(ok
    ? "CONFERENCIA OK: Arrow, JSON e streaming com as mesmas linhas e soma."
    : "CONFERENCIA FALHOU: divergencia entre formatos.");
return ok ? 0 : 1;
