using System.Globalization;
using System.Text.Json;
using Apache.Arrow;
using Apache.Arrow.Ipc;
using Apache.Arrow.Types;
using Microsoft.Data.Sqlite;

namespace MarketData.Core;

// Ensino: gRPC e o transporte (contrato .proto + HTTP/2 + streaming).
// Arrow e o formato do lote: colunar, tipado, sem repetir nome de campo
// por linha como o JSON. Os dois juntos = Arrow Flight na vaga; aqui o
// lote Arrow viaja dentro da resposta gRPC, que e o passo de estudo.

public sealed record Candle(
    string Ticker, DateOnly Data, double Abertura, double Maxima,
    double Minima, double Fechamento, long Negocios, long Quantidade,
    double Volume);

public sealed record CorporateAction(
    string Ticker, string Tipo, DateOnly DataCom, DateOnly DataPagamento,
    double ValorPorAcao);

public interface IFonteCandles
{
    string Nome { get; }
    IReadOnlyList<Candle> Candles(string ticker, DateOnly? inicio, DateOnly? fim);
}

/// <summary>
/// Le candles do COTAHIST filtrado em modo SOMENTE LEITURA.
/// Nunca escreve no banco canonico; a conexao e Mode=ReadOnly.
/// </summary>
public sealed class FonteCotahistSqlite(string caminhoDb) : IFonteCandles
{
    public string Nome => "cotahist_b3_somente_leitura";

    public IReadOnlyList<Candle> Candles(string ticker, DateOnly? inicio, DateOnly? fim)
    {
        var cs = new SqliteConnectionStringBuilder
        {
            DataSource = caminhoDb,
            Mode = SqliteOpenMode.ReadOnly,
        }.ToString();
        using var con = new SqliteConnection(cs);
        con.Open();
        using var cmd = con.CreateCommand();
        cmd.CommandText = """
            SELECT ticker, data_pregao, abertura, maxima, minima, fechamento,
                   negocios, quantidade, volume
            FROM precos_brutos_b3
            WHERE ($ticker = '*' OR ticker = $ticker)
              AND ($inicio IS NULL OR data_pregao >= $inicio)
              AND ($fim IS NULL OR data_pregao <= $fim)
            ORDER BY ticker, data_pregao
            """;
        cmd.Parameters.AddWithValue("$ticker", ticker.ToUpperInvariant());
        cmd.Parameters.AddWithValue("$inicio",
            inicio?.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture) ?? (object)DBNull.Value);
        cmd.Parameters.AddWithValue("$fim",
            fim?.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture) ?? (object)DBNull.Value);
        var lista = new List<Candle>();
        using var r = cmd.ExecuteReader();
        while (r.Read())
        {
            lista.Add(new Candle(
                r.GetString(0),
                DateOnly.ParseExact(r.GetString(1), "yyyy-MM-dd", CultureInfo.InvariantCulture),
                r.IsDBNull(2) ? 0 : r.GetDouble(2),
                r.IsDBNull(3) ? 0 : r.GetDouble(3),
                r.IsDBNull(4) ? 0 : r.GetDouble(4),
                r.GetDouble(5),
                r.IsDBNull(6) ? 0 : r.GetInt64(6),
                r.IsDBNull(7) ? 0 : r.GetInt64(7),
                r.IsDBNull(8) ? 0 : r.GetDouble(8)));
        }
        return lista;
    }
}

/// <summary>
/// Amostra deterministica declarada, para rodar sem o banco do COTAHIST.
/// Nunca se disfarca de dado real: o nome da fonte diz "amostra".
/// </summary>
public sealed class FonteAmostra : IFonteCandles
{
    public string Nome => "amostra_deterministica_declarada";

    public IReadOnlyList<Candle> Candles(string ticker, DateOnly? inicio, DateOnly? fim)
    {
        var tickers = ticker == "*"
            ? new[] { "EXEMPLO3", "EXEMPLO4" }
            : new[] { ticker.ToUpperInvariant() };
        var lista = new List<Candle>();
        var dia = inicio ?? new DateOnly(2024, 1, 2);
        var ultimo = fim ?? new DateOnly(2025, 12, 30);
        foreach (var t in tickers)
        {
            var preco = 20.0;
            var semente = t.Sum(c => c);
            for (var d = dia; d <= ultimo; d = d.AddDays(1))
            {
                if (d.DayOfWeek is DayOfWeek.Saturday or DayOfWeek.Sunday) continue;
                var onda = Math.Sin((d.DayNumber + semente) / 17.0) * 0.4;
                var fechamento = preco + onda;
                lista.Add(new Candle(t, d, preco, fechamento + 0.3,
                    fechamento - 0.3, fechamento, 1000 + d.DayNumber % 500,
                    100_000 + d.DayNumber % 50_000, fechamento * 100_000));
                preco = fechamento;
            }
        }
        return lista;
    }
}

public static class AmostraCorporateActions
{
    // Corporate actions = proventos: tipo, data-com e pagamento.
    // Amostra anonimizada declarada; o servico de producao leria a tabela
    // de proventos anunciados, aqui nao tocamos no banco canonico.
    public static IReadOnlyList<CorporateAction> Para(string ticker) =>
    [
        new(ticker, "JCP", new DateOnly(2026, 12, 30), new DateOnly(2027, 1, 15), 0.0891),
        new(ticker, "DIVIDENDO", new DateOnly(2026, 9, 15), new DateOnly(2026, 10, 1), 0.4123),
        new(ticker, "JCP", new DateOnly(2026, 6, 30), new DateOnly(2026, 7, 15), 0.0750),
    ];
}

public static class ArrowCodec
{
    // Ensino: formato colunar. Cada coluna e um vetor tipado contiguo;
    // quem consome le com Span/Memory sem desserializar linha a linha.
    // Data vira Date32 (dias desde epoch): sem fuso, sem texto, exato.

    public static byte[] CandlesParaIpc(IReadOnlyList<Candle> candles)
    {
        var schema = new Schema.Builder()
            .Field(f => f.Name("ticker").DataType(StringType.Default).Nullable(false))
            .Field(f => f.Name("data_pregao").DataType(Date32Type.Default).Nullable(false))
            .Field(f => f.Name("abertura").DataType(DoubleType.Default).Nullable(false))
            .Field(f => f.Name("maxima").DataType(DoubleType.Default).Nullable(false))
            .Field(f => f.Name("minima").DataType(DoubleType.Default).Nullable(false))
            .Field(f => f.Name("fechamento").DataType(DoubleType.Default).Nullable(false))
            .Field(f => f.Name("negocios").DataType(Int64Type.Default).Nullable(false))
            .Field(f => f.Name("quantidade").DataType(Int64Type.Default).Nullable(false))
            .Field(f => f.Name("volume").DataType(DoubleType.Default).Nullable(false))
            .Build();

        var ticker = new StringArray.Builder();
        var data = new Date32Array.Builder();
        var abertura = new DoubleArray.Builder();
        var maxima = new DoubleArray.Builder();
        var minima = new DoubleArray.Builder();
        var fechamento = new DoubleArray.Builder();
        var negocios = new Int64Array.Builder();
        var quantidade = new Int64Array.Builder();
        var volume = new DoubleArray.Builder();
        foreach (var c in candles)
        {
            ticker.Append(c.Ticker);
            data.Append(c.Data.ToDateTime(TimeOnly.MinValue));
            abertura.Append(c.Abertura);
            maxima.Append(c.Maxima);
            minima.Append(c.Minima);
            fechamento.Append(c.Fechamento);
            negocios.Append(c.Negocios);
            quantidade.Append(c.Quantidade);
            volume.Append(c.Volume);
        }
        var batch = new RecordBatch(schema,
        [
            ticker.Build(), data.Build(), abertura.Build(), maxima.Build(),
            minima.Build(), fechamento.Build(), negocios.Build(),
            quantidade.Build(), volume.Build(),
        ], candles.Count);
        return EscreverIpc(batch);
    }

    public static byte[] CorporateActionsParaIpc(IReadOnlyList<CorporateAction> acoes)
    {
        var schema = new Schema.Builder()
            .Field(f => f.Name("ticker").DataType(StringType.Default).Nullable(false))
            .Field(f => f.Name("tipo").DataType(StringType.Default).Nullable(false))
            .Field(f => f.Name("data_com").DataType(Date32Type.Default).Nullable(false))
            .Field(f => f.Name("data_pagamento").DataType(Date32Type.Default).Nullable(false))
            .Field(f => f.Name("valor_por_acao").DataType(DoubleType.Default).Nullable(false))
            .Build();
        var ticker = new StringArray.Builder();
        var tipo = new StringArray.Builder();
        var dataCom = new Date32Array.Builder();
        var pagamento = new Date32Array.Builder();
        var valor = new DoubleArray.Builder();
        foreach (var a in acoes)
        {
            ticker.Append(a.Ticker);
            tipo.Append(a.Tipo);
            dataCom.Append(a.DataCom.ToDateTime(TimeOnly.MinValue));
            pagamento.Append(a.DataPagamento.ToDateTime(TimeOnly.MinValue));
            valor.Append(a.ValorPorAcao);
        }
        var batch = new RecordBatch(schema,
            [ticker.Build(), tipo.Build(), dataCom.Build(), pagamento.Build(), valor.Build()],
            acoes.Count);
        return EscreverIpc(batch);
    }

    public static byte[] CalendarioParaIpc(IReadOnlyList<DateOnly> pregoes)
    {
        var schema = new Schema.Builder()
            .Field(f => f.Name("data_pregao").DataType(Date32Type.Default).Nullable(false))
            .Build();
        var data = new Date32Array.Builder();
        foreach (var d in pregoes) data.Append(d.ToDateTime(TimeOnly.MinValue));
        return EscreverIpc(new RecordBatch(schema, [data.Build()], pregoes.Count));
    }

    private static byte[] EscreverIpc(RecordBatch batch)
    {
        using var ms = new MemoryStream();
        using (var writer = new ArrowStreamWriter(ms, batch.Schema))
        {
            writer.WriteRecordBatch(batch);
            writer.WriteEnd();
        }
        return ms.ToArray();
    }

    public static RecordBatch LerIpc(byte[] ipc)
    {
        using var ms = new MemoryStream(ipc);
        using var reader = new ArrowStreamReader(ms);
        return reader.ReadNextRecordBatch()
            ?? throw new InvalidOperationException("lote Arrow vazio");
    }
}

public static class JsonCodec
{
    // O mesmo dado em JSON, para a comparacao honesta: nome de campo
    // repetido por linha e numero como texto.
    public static string CandlesParaJson(IReadOnlyList<Candle> candles) =>
        JsonSerializer.Serialize(candles.Select(c => new
        {
            ticker = c.Ticker,
            data_pregao = c.Data.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture),
            abertura = c.Abertura,
            maxima = c.Maxima,
            minima = c.Minima,
            fechamento = c.Fechamento,
            negocios = c.Negocios,
            quantidade = c.Quantidade,
            volume = c.Volume,
        }));

    public static int ContarJson(string json)
    {
        using var doc = JsonDocument.Parse(json);
        return doc.RootElement.GetArrayLength();
    }

    public static double SomaFechamentoJson(string json)
    {
        using var doc = JsonDocument.Parse(json);
        return doc.RootElement.EnumerateArray()
            .Sum(e => e.GetProperty("fechamento").GetDouble());
    }
}
