using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Data.Sqlite;

namespace BarsiMcp;

/// <summary>
/// Consultas somente leitura sobre o SQLite canonico do Barsi Quant IA.
/// A conexao abre em Mode=ReadOnly: nenhuma ferramenta escreve, executa
/// aporte ou ordem. E sugestao e consulta para o investidor decidir.
/// </summary>
public sealed class BarsiTools(string dbPath, int userId = 1)
{
    private SqliteConnection Abrir()
    {
        var cs = new SqliteConnectionStringBuilder
        {
            DataSource = dbPath,
            Mode = SqliteOpenMode.ReadOnly,
        }.ToString();
        var conn = new SqliteConnection(cs);
        conn.Open();
        return conn;
    }

    private static bool TabelaExiste(SqliteConnection conn, string nome)
    {
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT 1 FROM sqlite_master WHERE type='table' AND name=$n";
        cmd.Parameters.AddWithValue("$n", nome);
        return cmd.ExecuteScalar() is not null;
    }

    private static bool ColunaExiste(SqliteConnection conn, string tabela, string coluna)
    {
        using var cmd = conn.CreateCommand();
        cmd.CommandText = $"PRAGMA table_info({tabela})";
        using var r = cmd.ExecuteReader();
        while (r.Read())
            if (r.GetString(1) == coluna) return true;
        return false;
    }

    private static JsonArray Ler(SqliteConnection conn, string sql,
        params (string Nome, object Valor)[] parametros)
    {
        var linhas = new JsonArray();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = sql;
        foreach (var (nome, valor) in parametros)
            cmd.Parameters.AddWithValue(nome, valor);
        using var reader = cmd.ExecuteReader();
        while (reader.Read())
        {
            var linha = new JsonObject();
            for (var i = 0; i < reader.FieldCount; i++)
            {
                var nome = reader.GetName(i);
                linha[nome] = reader.IsDBNull(i)
                    ? null
                    : reader.GetFieldType(i) == typeof(double) || reader.GetFieldType(i) == typeof(float)
                        ? JsonValue.Create(Math.Round(reader.GetDouble(i), 6))
                        : reader.GetFieldType(i) == typeof(long) || reader.GetFieldType(i) == typeof(int)
                            ? JsonValue.Create(reader.GetInt64(i))
                            : JsonValue.Create(reader.GetString(i));
            }
            linhas.Add(linha);
        }
        return linhas;
    }

    public JsonObject ProventosAnunciados(int limite = 50)
    {
        limite = Math.Clamp(limite, 1, 200);
        using var conn = Abrir();
        var itens = TabelaExiste(conn, "proventos_anunciados")
            ? Ler(conn,
                "SELECT ticker, tipo, valor_por_acao, data_com, data_pagamento, fonte " +
                "FROM proventos_anunciados ORDER BY COALESCE(data_com, data_pagamento) LIMIT $limite",
                ("$limite", limite))
            : new JsonArray();
        return new JsonObject { ["proventos_anunciados"] = itens, ["total"] = itens.Count };
    }

    public JsonObject ProventosRecebidos(int limite = 50)
    {
        limite = Math.Clamp(limite, 1, 200);
        using var conn = Abrir();
        var itens = TabelaExiste(conn, "dividends_received")
            ? Ler(conn,
                "SELECT ticker, tipo, data_pagamento, valor_total, valor_por_cota, quantidade, fonte " +
                "FROM dividends_received ORDER BY data_pagamento DESC LIMIT $limite",
                ("$limite", limite))
            : new JsonArray();
        return new JsonObject { ["proventos_recebidos"] = itens, ["total"] = itens.Count };
    }

    public JsonObject AlertasAtivos(int limite = 50)
    {
        limite = Math.Clamp(limite, 1, 200);
        using var conn = Abrir();
        var itens = TabelaExiste(conn, "thesis_alerts")
            ? Ler(conn,
                "SELECT ticker, risk_type, severity, headline, created_at " +
                "FROM thesis_alerts WHERE active = 1 ORDER BY created_at DESC LIMIT $limite",
                ("$limite", limite))
            : new JsonArray();
        return new JsonObject { ["alertas_ativos"] = itens, ["total"] = itens.Count };
    }

    public JsonObject CaixaEAportes()
    {
        // Espelha o saldo_caixa() canonico: ancora manual do usuario +
        // movimentos RDB do OFX posteriores a ancora (aplicacao soma,
        // resgate subtrai), filtrados pelo tenant. Sem ancora, caixa
        // nulo declarado, nunca estimado.
        using var conn = Abrir();
        double? saldoCaixa = null;
        string? dataCaixa = null;
        string? fonteCaixa = null;
        var movimentosAposBase = 0;
        var ajusteAposBase = 0.0;
        if (TabelaExiste(conn, "saldo_caixa_registros"))
        {
            using var cmd = conn.CreateCommand();
            cmd.CommandText =
                "SELECT valor, data, fonte FROM saldo_caixa_registros " +
                "WHERE user_id = $u ORDER BY data DESC, id DESC LIMIT 1";
            cmd.Parameters.AddWithValue("$u", userId);
            using var r = cmd.ExecuteReader();
            if (r.Read())
            {
                saldoCaixa = r.GetDouble(0);
                dataCaixa = r.IsDBNull(1) ? null : r.GetString(1);
                fonteCaixa = r.IsDBNull(2) ? null : r.GetString(2);
            }
        }
        if (saldoCaixa is not null && dataCaixa is not null && TabelaExiste(conn, "transacoes"))
        {
            using var cmd = conn.CreateCommand();
            cmd.CommandText =
                "SELECT COUNT(*), COALESCE(SUM(-valor), 0) FROM transacoes " +
                "WHERE (user_id = $u OR (user_id IS NULL AND $u = 1)) " +
                "AND categoria = 'Reserva / RDB' AND data > $base";
            cmd.Parameters.AddWithValue("$u", userId);
            cmd.Parameters.AddWithValue("$base", dataCaixa);
            using var r = cmd.ExecuteReader();
            if (r.Read())
            {
                movimentosAposBase = (int)r.GetInt64(0);
                ajusteAposBase = Math.Round(r.GetDouble(1), 2);
                saldoCaixa = Math.Round(saldoCaixa.Value + ajusteAposBase, 2);
            }
        }
        if (saldoCaixa is not null) saldoCaixa = Math.Round(saldoCaixa.Value, 2);

        var aporteMensal = Math.Round(AporteConfigurado(conn), 2);
        var patrimonioBolsa = 0.0;
        if (TabelaExiste(conn, "positions"))
        {
            using var cmd = conn.CreateCommand();
            var filtro = ColunaExiste(conn, "positions", "user_id")
                ? " WHERE (user_id = $u OR (user_id IS NULL AND $u = 1))"
                : "";
            cmd.CommandText =
                "SELECT COALESCE(SUM(COALESCE(qtd_antes, 0) * COALESCE(preco_atual, 0)), 0) " +
                "FROM positions" + filtro;
            if (filtro.Length > 0) cmd.Parameters.AddWithValue("$u", userId);
            patrimonioBolsa = Math.Round(Convert.ToDouble(cmd.ExecuteScalar() ?? 0.0), 2);
        }

        var caixaVal = saldoCaixa ?? 0.0;
        return new JsonObject
        {
            ["saldo_caixa_rdb"] = saldoCaixa is null ? null : JsonValue.Create(saldoCaixa.Value),
            ["data_caixa"] = dataCaixa,
            ["fonte_caixa"] = fonteCaixa,
            ["movimentos_apos_base"] = movimentosAposBase,
            ["ajuste_apos_base"] = ajusteAposBase,
            ["aporte_mensal_vigente"] = aporteMensal,
            ["patrimonio_bolsa"] = patrimonioBolsa,
            ["total_bolsa_mais_caixa"] = Math.Round(patrimonioBolsa + caixaVal, 2),
        };
    }

    public JsonObject ResumoDssFeedback(int limite = 50)
    {
        // Metricas agregadas em SQL sobre a tabela INTEIRA do usuario;
        // o limite corta so a pagina de previsoes exibida, nunca a
        // contagem nem a acuracia. Previsao binaria do DSS: score >=
        // 0,40 (limiar do veto) preve "sustentou", abaixo preve
        // "cortou". Baseline trivial: prever sempre "sustentou", sobre
        // as MESMAS previsoes conferidas.
        limite = Math.Clamp(limite, 1, 200);
        using var conn = Abrir();
        if (!TabelaExiste(conn, "dss_previsoes"))
        {
            return new JsonObject
            {
                ["previsoes"] = new JsonArray(),
                ["total"] = 0,
                ["conferidas"] = 0,
                ["aguardando"] = 0,
                ["sustentou"] = 0,
                ["cortou"] = 0,
                ["acerto_dss"] = null,
                ["acerto_baseline"] = null,
            };
        }

        var filtro = ColunaExiste(conn, "dss_previsoes", "user_id")
            ? " WHERE user_id = $u"
            : "";
        var itens = Ler(conn,
            "SELECT data, ticker, score, decisao, modelo_versao, desfecho " +
            "FROM dss_previsoes" + filtro +
            " ORDER BY data DESC, id DESC LIMIT $limite",
            ("$limite", limite), ("$u", userId));

        long total = 0, conferidas = 0, sustentou = 0, cortou = 0, acertos = 0;
        using (var cmd = conn.CreateCommand())
        {
            cmd.CommandText =
                "SELECT COUNT(*)," +
                " COALESCE(SUM(desfecho IS NOT NULL), 0)," +
                " COALESCE(SUM(desfecho = 'sustentou'), 0)," +
                " COALESCE(SUM(desfecho = 'cortou'), 0)," +
                " COALESCE(SUM(desfecho IS NOT NULL AND" +
                "   ((score >= 0.40 AND desfecho = 'sustentou') OR" +
                "    (score < 0.40 AND desfecho = 'cortou'))), 0)" +
                " FROM dss_previsoes" + filtro;
            cmd.Parameters.AddWithValue("$u", userId);
            using var r = cmd.ExecuteReader();
            if (r.Read())
            {
                total = r.GetInt64(0);
                conferidas = r.GetInt64(1);
                sustentou = r.GetInt64(2);
                cortou = r.GetInt64(3);
                acertos = r.GetInt64(4);
            }
        }

        return new JsonObject
        {
            ["previsoes"] = itens,
            ["total"] = (int)total,
            ["conferidas"] = (int)conferidas,
            ["aguardando"] = (int)(total - conferidas),
            ["sustentou"] = (int)sustentou,
            ["cortou"] = (int)cortou,
            ["acerto_dss"] = conferidas > 0
                ? JsonValue.Create(Math.Round((double)acertos / conferidas, 4))
                : null,
            ["acerto_baseline"] = conferidas > 0
                ? JsonValue.Create(Math.Round((double)sustentou / conferidas, 4))
                : null,
        };
    }

    public JsonObject RadarFiis(int limite = 50)
    {
        limite = Math.Clamp(limite, 1, 200);
        using var conn = Abrir();
        var itens = TabelaExiste(conn, "positions")
            ? Ler(conn,
                "SELECT ticker, setor, preco_atual, div_proj, margem_seguranca, qtd_antes, " +
                "CASE WHEN COALESCE(preco_atual, 0) > 0 " +
                "     THEN ROUND((COALESCE(div_proj, 0) / preco_atual) * 100.0, 2) " +
                "     ELSE 0.0 END AS dy_pct " +
                "FROM positions " +
                "WHERE LOWER(COALESCE(setor, '')) LIKE '%fii%' OR UPPER(ticker) LIKE '%11' " +
                "ORDER BY margem_seguranca DESC LIMIT $limite",
                ("$limite", limite))
            : new JsonArray();
        return new JsonObject { ["fiis"] = itens, ["total"] = itens.Count };
    }

    private sealed record Candidato(
        string Ticker, string Setor, double Preco, double Dy, double Margem,
        double DssScore, bool DssVeto, double ValorAtual);

    public JsonObject SugestaoAlocacao(double? orcamento = null, double dyMinimo = 9.0)
    {
        using var conn = Abrir();
        var valor = orcamento ?? AporteConfigurado(conn);
        var candidatos = CarregarCandidatos(conn);
        return Alocacao.Sugerir(valor, candidatos, dyMinimo);
    }

    private static double AporteConfigurado(SqliteConnection conn)
    {
        if (!TabelaExiste(conn, "aporte_mensal_config")) return 750.0;
        using var cmd = conn.CreateCommand();
        cmd.CommandText =
            "SELECT valor FROM aporte_mensal_config " +
            "WHERE vigencia_inicio <= date('now') " +
            "ORDER BY vigencia_inicio DESC, id DESC LIMIT 1";
        var v = cmd.ExecuteScalar();
        return v is null or DBNull ? 750.0 : Convert.ToDouble(v);
    }

    private static List<Candidato> CarregarCandidatos(SqliteConnection conn)
    {
        var lista = new List<Candidato>();
        if (!TabelaExiste(conn, "positions")) return lista;
        var dss = new Dictionary<string, (double Score, bool Veto)>();
        if (TabelaExiste(conn, "dss_previsoes"))
        {
            using var cmd = conn.CreateCommand();
            cmd.CommandText =
                "SELECT ticker, score, decisao FROM dss_previsoes " +
                "WHERE (ticker, data) IN (SELECT ticker, MAX(data) FROM dss_previsoes GROUP BY ticker)";
            using var r = cmd.ExecuteReader();
            while (r.Read())
                dss[r.GetString(0)] = (r.GetDouble(1), r.GetString(2) == "veto");
        }
        using var cmdPos = conn.CreateCommand();
        cmdPos.CommandText =
            "SELECT ticker, COALESCE(setor,''), preco_atual, div_proj, margem_seguranca, " +
            "(qtd_antes + qtd_aporte) * preco_atual FROM positions";
        using var reader = cmdPos.ExecuteReader();
        while (reader.Read())
        {
            var ticker = reader.GetString(0);
            var preco = reader.GetDouble(2);
            var dy = preco > 0 ? reader.GetDouble(3) / preco * 100.0 : 0.0;
            var (score, veto) = dss.TryGetValue(ticker, out var d) ? d : (0.5, false);
            lista.Add(new Candidato(ticker, reader.GetString(1), preco, dy,
                reader.GetDouble(4), score, veto, reader.GetDouble(5)));
        }
        return lista;
    }

    /// <summary>
    /// Porta fiel das regras de domain/allocation.py: piso de DY, margem
    /// nao negativa, veto DSS, no maximo 4 ativos por sugestao (foco sem
    /// pulverizar; quem fica fora sai com motivo, e vaga de quem nao
    /// cabe em nenhuma cota passa ao proximo do ranking), teto 40% por
    /// ativo e 50% por setor, alvo proporcional ao score em duas
    /// passadas, cotas inteiras, sobra em caixa e motivo por sugestao.
    /// Nenhuma ordem e executada.
    /// </summary>
    private static class Alocacao
    {
        private const int MaxAtivos = 4;

        // JsonValue.GetValue<long>() nao converte um no criado como int
        // (lanca InvalidOperationException), e o contrario tambem vale.
        // Le o inteiro em qualquer largura em que ele tenha sido gravado.
        private static long LerInteiro(JsonNode? no) => no switch
        {
            null => 0L,
            JsonValue v when v.TryGetValue<long>(out var l) => l,
            JsonValue v when v.TryGetValue<int>(out var i) => i,
            JsonValue v when v.TryGetValue<JsonElement>(out var e) => e.GetInt64(),
            JsonValue v when v.TryGetValue<double>(out var d) => (long)d,
            _ => throw new InvalidOperationException(
                $"valor JSON nao inteiro: {no?.ToJsonString()}"),
        };

        private static double Score(Candidato c, double pesoAtual, double pesoAlvo)
        {
            var margem = Math.Clamp(c.Margem, 0, 100) / 100.0;
            var dy = Math.Clamp(c.Dy, 0, 15) / 15.0;
            var dss = Math.Clamp(c.DssScore, 0, 1);
            var sub = Math.Clamp(pesoAlvo - pesoAtual, 0, 0.30) / 0.30;
            return Math.Round(0.35 * margem + 0.25 * dy + 0.25 * dss + 0.15 * sub, 4,
                MidpointRounding.ToEven);
        }

        public static JsonObject Sugerir(double orcamento, List<Candidato> candidatos, double dyMinimo)
        {
            if (orcamento <= 0)
                return new JsonObject
                {
                    ["sugestoes"] = new JsonArray(),
                    ["caixa_restante"] = Math.Round(orcamento, 2),
                    ["max_ativos"] = MaxAtivos,
                    ["motivo"] = "orcamento zerado",
                };

            var elegiveis = new List<Candidato>();
            var excluidos = new JsonArray();
            foreach (var c in candidatos)
            {
                var motivos = new JsonArray();
                if (c.Dy < dyMinimo) motivos.Add($"DY < {dyMinimo:g}% (piso do aporte)");
                if (c.Margem < 0) motivos.Add("acima do preco teto");
                if (c.DssVeto) motivos.Add("veto DSS");
                if (c.Preco <= 0) motivos.Add("sem preco");
                if (motivos.Count > 0)
                    excluidos.Add(new JsonObject { ["ticker"] = c.Ticker, ["motivos"] = motivos });
                else
                    elegiveis.Add(c);
            }
            if (elegiveis.Count == 0)
                return new JsonObject
                {
                    ["sugestoes"] = new JsonArray(),
                    ["excluidos"] = excluidos,
                    ["caixa_restante"] = Math.Round(orcamento, 2),
                    ["dy_minimo"] = dyMinimo,
                    ["max_ativos"] = MaxAtivos,
                    ["motivo"] = "nenhum candidato passa nas regras Barsi/DSS",
                };

            var patrimonio = candidatos.Sum(c => c.ValorAtual);
            var pesoPadrao = 1.0 / elegiveis.Count;
            // OrderByDescending e estavel: empate mantem a ordem de entrada.
            var ranqueados = elegiveis
                .Select(c => (C: c,
                    Score: Score(c, patrimonio > 0 ? c.ValorAtual / patrimonio : 0, pesoPadrao),
                    PesoAtual: patrimonio > 0 ? c.ValorAtual / patrimonio : 0.0,
                    Ordem: 0))
                .OrderByDescending(x => x.Score)
                .Select((x, i) => (x.C, x.Score, x.PesoAtual, Ordem: i))
                .ToList();

            var selecionados = ranqueados.Take(MaxAtivos).ToList();
            var fila = ranqueados.Skip(MaxAtivos).ToList();
            var semCota = new List<(Candidato C, double Score, double PesoAtual, int Ordem)>();
            List<JsonObject> sugestoes;
            double restante;
            while (true)
            {
                (sugestoes, restante) = Alocar(orcamento, selecionados);
                var comCota = sugestoes
                    .Select(x => x["ticker"]!.GetValue<string>()).ToHashSet();
                var zeros = selecionados
                    .Where(x => !comCota.Contains(x.C.Ticker)).ToList();
                if (zeros.Count == 0 || fila.Count == 0)
                {
                    semCota.AddRange(zeros);
                    break;
                }
                // Vaga de quem nao coube passa ao proximo do ranking.
                semCota.Add(zeros[0]);
                selecionados.Remove(zeros[0]);
                selecionados.Add(fila[0]);
                fila.RemoveAt(0);
                selecionados.Sort((a, b) => a.Ordem.CompareTo(b.Ordem));
            }
            foreach (var (x, motivo) in semCota
                         .Select(x => (x, "sem cota dentro do orcamento e tetos"))
                         .Concat(fila.Select(x =>
                             (x, $"fora do limite de {MaxAtivos} ativos por aporte")))
                         .OrderBy(t => t.x.Ordem))
                excluidos.Add(new JsonObject
                {
                    ["ticker"] = x.C.Ticker,
                    ["motivos"] = new JsonArray { motivo },
                });

            sugestoes.Sort((a, b) =>
                b["valor"]!.GetValue<double>().CompareTo(a["valor"]!.GetValue<double>()));
            var totalAlocado = Math.Round(orcamento - restante, 2);
            var dyMedio = totalAlocado > 0
                ? Math.Round(sugestoes.Sum(s =>
                    s["valor"]!.GetValue<double>() * s["dy"]!.GetValue<double>()) / totalAlocado, 2)
                : 0.0;
            var arr = new JsonArray();
            foreach (var s in sugestoes) arr.Add(s);
            return new JsonObject
            {
                ["sugestoes"] = arr,
                ["excluidos"] = excluidos,
                ["total_alocado"] = totalAlocado,
                ["caixa_restante"] = Math.Round(restante, 2),
                ["dy_minimo"] = dyMinimo,
                ["max_ativos"] = MaxAtivos,
                ["dy_medio_ponderado_aporte"] = dyMedio,
                ["renda_anual_estimada_aporte"] = Math.Round(totalAlocado * dyMedio / 100.0, 2),
                ["aviso"] = "Sugestao explicavel, nao e ordem: confira antes de aportar.",
            };
        }

        private static (List<JsonObject>, double) Alocar(
            double orcamento,
            List<(Candidato C, double Score, double PesoAtual, int Ordem)> selecionados)
        {
            var somaScores = selecionados.Sum(x => x.Score);
            if (somaScores == 0) somaScores = 1.0;
            var restante = orcamento;
            var gastoSetor = new Dictionary<string, double>();
            var sugestoes = new List<JsonObject>();
            for (var passada = 0; passada < 2; passada++)
            {
                foreach (var (c, score, pesoAtual, _) in selecionados)
                {
                    if (restante <= 0) break;
                    var setor = string.IsNullOrEmpty(c.Setor) ? "sem_setor" : c.Setor;
                    var tetoAtivo = orcamento * 0.40;
                    var tetoSetor = orcamento * 0.50 - gastoSetor.GetValueOrDefault(setor);
                    var ja = sugestoes.FirstOrDefault(s => s["ticker"]!.GetValue<string>() == c.Ticker);
                    var jaGasto = ja?["valor"]!.GetValue<double>() ?? 0.0;
                    var alvo = Math.Min(orcamento * score / somaScores, tetoAtivo);
                    var limite = passada == 0 ? alvo : tetoAtivo;
                    var disponivel = Math.Min(restante, Math.Min(limite - jaGasto, tetoSetor));
                    var cotas = (int)Math.Floor(disponivel / c.Preco);
                    if (cotas <= 0) continue;
                    var valor = Math.Round(cotas * c.Preco, 2);
                    restante = Math.Round(restante - valor, 2);
                    gastoSetor[setor] = gastoSetor.GetValueOrDefault(setor) + valor;
                    if (ja is not null)
                    {
                        ja["cotas"] = LerInteiro(ja["cotas"]) + cotas;
                        ja["valor"] = Math.Round(ja["valor"]!.GetValue<double>() + valor, 2);
                    }
                    else
                    {
                        sugestoes.Add(new JsonObject
                        {
                            ["ticker"] = c.Ticker,
                            ["setor"] = setor,
                            ["cotas"] = cotas,
                            ["preco"] = c.Preco,
                            ["valor"] = valor,
                            ["score"] = score,
                            ["dy"] = Math.Round(c.Dy, 2),
                            ["motivo"] = $"margem {c.Margem:0}%, DY {c.Dy:0.0}%, " +
                                         $"DSS {c.DssScore:0%}, peso atual {pesoAtual:0%}",
                        });
                    }
                }
            }
            return (sugestoes, restante);
        }
    }
}
