using System.Text.Json;
using System.Text.Json.Nodes;
using BarsiMcp;

// Servidor MCP (Model Context Protocol) por stdio, somente leitura.
// O caminho do banco vem de BARSI_DB_PATH ou do primeiro argumento;
// padrao: memory/barsi_memory.db relativo ao diretorio atual.
var dbPath = Environment.GetEnvironmentVariable("BARSI_DB_PATH")
    ?? (args.Length > 0 ? args[0] : Path.Combine("memory", "barsi_memory.db"));
var userId = int.TryParse(Environment.GetEnvironmentVariable("BARSI_USER_ID"), out var uid) ? uid : 1;
var tools = new BarsiTools(dbPath, userId);

var definicoes = new JsonArray
{
    Ferramenta("proventos_anunciados",
        "Lista proventos anunciados (data-com e pagamento) registrados no Barsi Quant IA.",
        new JsonObject
        {
            ["limite"] = new JsonObject { ["type"] = "integer", ["description"] = "Maximo de itens (1-200)." },
        }),
    Ferramenta("proventos_recebidos",
        "Lista proventos ja recebidos, do mais recente para o mais antigo.",
        new JsonObject
        {
            ["limite"] = new JsonObject { ["type"] = "integer", ["description"] = "Maximo de itens (1-200)." },
        }),
    Ferramenta("alertas_ativos",
        "Lista os alertas de tese/preco-teto ativos.",
        new JsonObject
        {
            ["limite"] = new JsonObject { ["type"] = "integer", ["description"] = "Maximo de itens (1-200)." },
        }),
    Ferramenta("sugestao_alocacao",
        "Sugestao explicavel de alocacao do aporte (regras Barsi/DSS). Nao executa ordem nem aporte.",
        new JsonObject
        {
            ["orcamento"] = new JsonObject
            {
                ["type"] = "number",
                ["description"] = "Valor do aporte em R$; omitido, usa o aporte mensal configurado.",
            },
            ["dy_minimo"] = new JsonObject
            {
                ["type"] = "number",
                ["description"] = "Piso de DY (%) do aporte novo; padrao 9.",
            },
        }),
    Ferramenta("caixa_e_aportes",
        "Retorna saldo canonico em caixa (RDB), aporte mensal vigente e total bolsa + caixa.",
        new JsonObject()),
    Ferramenta("resumo_dss_feedback",
        "Lista previsoes recentes do DSS com contagem de desfechos reais (sustentou vs cortou).",
        new JsonObject
        {
            ["limite"] = new JsonObject { ["type"] = "integer", ["description"] = "Maximo de itens (1-200)." },
        }),
    Ferramenta("radar_fiis",
        "Lista FIIs monitorados com preco atual, DY projetado (%) e margem de seguranca.",
        new JsonObject
        {
            ["limite"] = new JsonObject { ["type"] = "integer", ["description"] = "Maximo de itens (1-200)." },
        }),
};

static JsonObject Ferramenta(string nome, string descricao, JsonObject propriedades) => new()
{
    ["name"] = nome,
    ["description"] = descricao,
    ["inputSchema"] = new JsonObject
    {
        ["type"] = "object",
        ["properties"] = propriedades,
    },
};

string? linha;
while ((linha = Console.ReadLine()) is not null)
{
    if (string.IsNullOrWhiteSpace(linha)) continue;
    JsonObject? req;
    try { req = JsonNode.Parse(linha)?.AsObject(); }
    catch (JsonException) { continue; }
    if (req is null) continue;

    var metodo = req["method"]?.GetValue<string>() ?? "";
    var id = req["id"]?.DeepClone();
    if (id is null) continue; // notificacao: sem resposta

    JsonNode? resultado = null;
    JsonObject? erro = null;
    try
    {
        resultado = metodo switch
        {
            "initialize" => new JsonObject
            {
                ["protocolVersion"] = req["params"]?["protocolVersion"]?.DeepClone()
                    ?? JsonValue.Create("2024-11-05"),
                ["capabilities"] = new JsonObject { ["tools"] = new JsonObject() },
                ["serverInfo"] = new JsonObject
                {
                    ["name"] = "barsi-mcp-dotnet",
                    ["version"] = "0.1.0",
                },
            },
            "ping" => new JsonObject(),
            "tools/list" => new JsonObject { ["tools"] = definicoes.DeepClone() },
            "tools/call" => Chamar(req["params"]?.AsObject()),
            _ => throw new InvalidOperationException($"metodo nao suportado: {metodo}"),
        };
    }
    catch (Exception ex)
    {
        erro = new JsonObject { ["code"] = -32603, ["message"] = ex.Message };
    }

    var resp = new JsonObject { ["jsonrpc"] = "2.0", ["id"] = id };
    if (erro is not null) resp["error"] = erro;
    else resp["result"] = resultado;
    Console.WriteLine(resp.ToJsonString());
    Console.Out.Flush();
}

JsonObject Chamar(JsonObject? parametros)
{
    var nome = parametros?["name"]?.GetValue<string>() ?? "";
    var argsObj = parametros?["arguments"]?.AsObject() ?? new JsonObject();
    int Limite() => argsObj["limite"]?.GetValue<int>() ?? 50;
    JsonObject dados = nome switch
    {
        "proventos_anunciados" => tools.ProventosAnunciados(Limite()),
        "proventos_recebidos" => tools.ProventosRecebidos(Limite()),
        "alertas_ativos" => tools.AlertasAtivos(Limite()),
        "sugestao_alocacao" => tools.SugestaoAlocacao(
            argsObj["orcamento"]?.GetValue<double>(),
            argsObj["dy_minimo"]?.GetValue<double>() ?? 9.0),
        "caixa_e_aportes" => tools.CaixaEAportes(),
        "resumo_dss_feedback" => tools.ResumoDssFeedback(Limite()),
        "radar_fiis" => tools.RadarFiis(Limite()),
        _ => throw new InvalidOperationException($"ferramenta desconhecida: {nome}"),
    };
    return new JsonObject
    {
        ["content"] = new JsonArray
        {
            new JsonObject
            {
                ["type"] = "text",
                ["text"] = dados.ToJsonString(new JsonSerializerOptions { WriteIndented = true }),
            },
        },
        ["structuredContent"] = dados,
        ["isError"] = false,
    };
}
