using System.Globalization;
using Google.Protobuf;
using Grpc.Core;
using MarketData.Core;
using MarketData.Grpc;

// Servico gRPC de estudo, isolado da producao.
// Fonte: BARSI_COTAHIST_DB apontando para a copia filtrada do COTAHIST
// (somente leitura); sem a variavel, amostra deterministica declarada.
var caminhoDb = Environment.GetEnvironmentVariable("BARSI_COTAHIST_DB");
IFonteCandles fonte = !string.IsNullOrWhiteSpace(caminhoDb) && File.Exists(caminhoDb)
    ? new FonteCotahistSqlite(caminhoDb)
    : new FonteAmostra();
Console.WriteLine($"fonte de candles: {fonte.Nome}");

var builder = WebApplication.CreateBuilder(args);
// gRPC exige HTTP/2. Em http:// (sem TLS) o Kestrel so aceita HTTP/2
// com protocolo explicito no endpoint (h2c); sem isso ele responde
// HTTP_1_1_REQUIRED e a chamada morre, como provamos na primeira rodada.
builder.WebHost.ConfigureKestrel(opcoes =>
    opcoes.ListenLocalhost(5180, o =>
        o.Protocols = Microsoft.AspNetCore.Server.Kestrel.Core.HttpProtocols.Http2));
// Limite padrao de mensagem gRPC e 4 MB: o lote inteiro estoura.
// Estudo: subir o limite resolve aqui; producao (Arrow Flight) fatia
// o lote em varios RecordBatch no streaming em vez de um bloco so.
builder.Services.AddGrpc(o => o.MaxReceiveMessageSize = 64 * 1024 * 1024);
builder.Services.AddSingleton(fonte);
var app = builder.Build();
app.MapGrpcService<MarketDataService>();
app.MapGet("/", () => "MarketData gRPC (estudo). Use o cliente de demonstracao.");
app.Run();

public sealed class MarketDataService(IFonteCandles fonte) : MarketData.Grpc.MarketData.MarketDataBase
{
    private IReadOnlyList<MarketData.Core.Candle> Buscar(CandleRequest req) =>
        fonte.Candles(
            string.IsNullOrWhiteSpace(req.Ticker) ? "*" : req.Ticker,
            Parse(req.DataInicio), Parse(req.DataFim));

    private static DateOnly? Parse(string s) =>
        string.IsNullOrWhiteSpace(s)
            ? null
            : DateOnly.ParseExact(s, "yyyy-MM-dd", CultureInfo.InvariantCulture);

    public override Task<ArrowBatch> GetCandlesBatch(CandleRequest req, ServerCallContext ctx)
    {
        var candles = Buscar(req);
        return Task.FromResult(new ArrowBatch
        {
            ArrowIpc = ByteString.CopyFrom(ArrowCodec.CandlesParaIpc(candles)),
            Linhas = candles.Count,
            Fonte = fonte.Nome,
        });
    }

    public override Task<JsonBatch> GetCandlesJson(CandleRequest req, ServerCallContext ctx)
    {
        var candles = Buscar(req);
        return Task.FromResult(new JsonBatch
        {
            Json = JsonCodec.CandlesParaJson(candles),
            Linhas = candles.Count,
            Fonte = fonte.Nome,
        });
    }

    public override async Task StreamCandles(
        CandleRequest req, IServerStreamWriter<MarketData.Grpc.Candle> stream,
        ServerCallContext ctx)
    {
        // Streaming server-side: o cliente recebe conforme o servidor
        // produz, como um feed. Cancelamento do cliente para o laco.
        foreach (var c in Buscar(req))
        {
            ctx.CancellationToken.ThrowIfCancellationRequested();
            await stream.WriteAsync(new MarketData.Grpc.Candle
            {
                Ticker = c.Ticker,
                DataPregao = c.Data.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture),
                Abertura = c.Abertura,
                Maxima = c.Maxima,
                Minima = c.Minima,
                Fechamento = c.Fechamento,
                Negocios = c.Negocios,
                Quantidade = c.Quantidade,
                Volume = c.Volume,
            });
        }
    }

    public override Task<ArrowBatch> GetCorporateActions(
        CorporateActionRequest req, ServerCallContext ctx)
    {
        var acoes = AmostraCorporateActions.Para(
            string.IsNullOrWhiteSpace(req.Ticker) ? "EXEMPLO3" : req.Ticker.ToUpperInvariant());
        return Task.FromResult(new ArrowBatch
        {
            ArrowIpc = ByteString.CopyFrom(ArrowCodec.CorporateActionsParaIpc(acoes)),
            Linhas = acoes.Count,
            Fonte = "amostra_anonimizada_declarada",
        });
    }

    public override Task<ArrowBatch> GetTradingCalendar(
        CalendarRequest req, ServerCallContext ctx)
    {
        // Calendario de bolsa derivado dos dias em que houve pregao de
        // verdade na fonte, nao de regra de fim de semana.
        var pregoes = fonte.Candles("*", Parse(req.DataInicio), Parse(req.DataFim))
            .Select(c => c.Data).Distinct().OrderBy(d => d).ToList();
        return Task.FromResult(new ArrowBatch
        {
            ArrowIpc = ByteString.CopyFrom(ArrowCodec.CalendarioParaIpc(pregoes)),
            Linhas = pregoes.Count,
            Fonte = fonte.Nome,
        });
    }
}
