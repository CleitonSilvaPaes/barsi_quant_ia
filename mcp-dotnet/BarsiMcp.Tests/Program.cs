using BarsiMcp;
using Microsoft.Data.Sqlite;

// Testes com banco temporario e dados ficticios anonimizados.
// Nunca toca o banco canonico.
var falhas = 0;
void Checar(bool condicao, string nome)
{
    Console.WriteLine($"{(condicao ? "ok" : "FALHOU")} - {nome}");
    if (!condicao) falhas++;
}

var db = Path.Combine(Path.GetTempPath(), $"barsi-mcp-teste-{Guid.NewGuid():N}.db");
try
{
    using (var conn = new SqliteConnection($"Data Source={db}"))
    {
        conn.Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = """
            CREATE TABLE proventos_anunciados (id INTEGER PRIMARY KEY, ticker TEXT, tipo TEXT,
                valor_por_acao REAL, data_com TEXT, data_pagamento TEXT, fonte TEXT);
            CREATE TABLE dividends_received (id INTEGER PRIMARY KEY, ticker TEXT, tipo TEXT,
                data_pagamento TEXT, valor_total REAL, valor_por_cota REAL, quantidade INTEGER, fonte TEXT);
            CREATE TABLE thesis_alerts (id INTEGER PRIMARY KEY, ticker TEXT, risk_type TEXT,
                severity TEXT, headline TEXT, active INTEGER, created_at TEXT);
            CREATE TABLE positions (ticker TEXT PRIMARY KEY, setor TEXT, qtd_antes INTEGER,
                qtd_aporte INTEGER, preco_atual REAL, div_proj REAL, margem_seguranca REAL);
            CREATE TABLE aporte_mensal_config (id INTEGER PRIMARY KEY, user_id INTEGER,
                valor REAL, vigencia_inicio TEXT);
            CREATE TABLE saldo_caixa_registros (id INTEGER PRIMARY KEY, user_id INTEGER,
                data TEXT, valor REAL, fonte TEXT);
            CREATE TABLE dss_previsoes (id INTEGER PRIMARY KEY, user_id INTEGER, data TEXT,
                ticker TEXT, score REAL, decisao TEXT, modelo_versao TEXT, desfecho TEXT);
            INSERT INTO proventos_anunciados VALUES (1,'EXEMPLO3','jcp',0.10,'2027-01-15','2027-02-01','oficial');
            INSERT INTO dividends_received VALUES (1,'EXEMPLO11','RENDIMENTO','2026-12-14',9.50,0.095,100,'b3');
            INSERT INTO thesis_alerts VALUES (1,'EXEMPLO3','acima_teto','media','Acima do preco teto',1,'2026-12-26');
            INSERT INTO thesis_alerts VALUES (2,'EXEMPLO4','dy_baixo','baixa','Antigo',0,'2026-12-01');
            INSERT INTO positions VALUES ('EXEMPLO11','fiis',100,0,10.0,0.96,5.0);
            INSERT INTO positions VALUES ('EXEMPLO3','bancos',50,0,20.0,1.0,10.0);
            INSERT INTO aporte_mensal_config VALUES (1,1,750.0,'2026-12-26');
            INSERT INTO saldo_caixa_registros VALUES (1,1,'2026-12-26',1200.0,'manual');
            INSERT INTO saldo_caixa_registros VALUES (2,2,'2026-12-27',9999.0,'manual');
            CREATE TABLE transacoes (id INTEGER PRIMARY KEY, user_id INTEGER, data TEXT,
                tipo TEXT, valor REAL, categoria TEXT);
            INSERT INTO transacoes VALUES (1,1,'2026-12-27','DEBIT',-300.0,'Reserva / RDB');
            INSERT INTO transacoes VALUES (2,2,'2026-12-27','DEBIT',-5000.0,'Reserva / RDB');
            INSERT INTO dss_previsoes VALUES (1,1,'2026-12-26','EXEMPLO11',0.90,'livre','teste','sustentou');
            INSERT INTO dss_previsoes VALUES (2,1,'2026-12-27','EXEMPLO3',0.85,'livre','teste',NULL);
            INSERT INTO dss_previsoes VALUES (3,1,'2026-12-25','EXEMPLO4',0.20,'veto','teste','cortou');
            INSERT INTO dss_previsoes VALUES (4,2,'2026-12-27','EXEMPLO5',0.10,'veto','teste','sustentou');
            """;
        cmd.ExecuteNonQuery();
    }

    var tools = new BarsiTools(db);

    var anunciados = tools.ProventosAnunciados();
    Checar(anunciados["total"]!.GetValue<int>() == 1, "proventos_anunciados lista o anuncio");
    Checar(anunciados["proventos_anunciados"]![0]!["ticker"]!.GetValue<string>() == "EXEMPLO3",
        "proventos_anunciados traz o ticker");

    var recebidos = tools.ProventosRecebidos();
    Checar(recebidos["total"]!.GetValue<int>() == 1, "proventos_recebidos lista o recebido");

    var alertas = tools.AlertasAtivos();
    Checar(alertas["total"]!.GetValue<int>() == 1, "alertas_ativos ignora alerta inativo");

    // DY do EXEMPLO11 = 9,6% passa no piso de 9%; EXEMPLO3 = 5% fica fora.
    var alocacao = tools.SugestaoAlocacao();
    var sugestoes = alocacao["sugestoes"]!.AsArray();
    Checar(sugestoes.Count == 1 && sugestoes[0]!["ticker"]!.GetValue<string>() == "EXEMPLO11",
        "sugestao_alocacao usa o aporte configurado e o piso de DY");
    Checar(alocacao["total_alocado"]!.GetValue<double>() <= 750.0,
        "sugestao_alocacao nao passa do orcamento");
    Checar(alocacao["excluidos"]!.AsArray().Count == 1,
        "sugestao_alocacao declara o excluido com motivo");

    // Limite de 4 ativos por aporte: banco proprio com 6 elegiveis.
    var dbLimite = Path.Combine(Path.GetTempPath(), $"barsi-mcp-limite-{Guid.NewGuid():N}.db");
    try
    {
        using (var conn = new SqliteConnection($"Data Source={dbLimite}"))
        {
            conn.Open();
            using var cmd = conn.CreateCommand();
            cmd.CommandText = """
                CREATE TABLE positions (ticker TEXT PRIMARY KEY, setor TEXT, qtd_antes INTEGER,
                    qtd_aporte INTEGER, preco_atual REAL, div_proj REAL, margem_seguranca REAL);
                INSERT INTO positions VALUES ('FOCO03','s0',0,0,10.0,1.0,50.0);
                INSERT INTO positions VALUES ('FOCO13','s1',0,0,10.0,1.1,45.0);
                INSERT INTO positions VALUES ('FOCO23','s2',0,0,10.0,1.2,40.0);
                INSERT INTO positions VALUES ('FOCO33','s3',0,0,10.0,1.3,35.0);
                INSERT INTO positions VALUES ('FOCO43','s4',0,0,10.0,1.4,30.0);
                INSERT INTO positions VALUES ('FOCO53','s5',0,0,10.0,1.5,25.0);
                """;
            cmd.ExecuteNonQuery();
        }
        var limitada = new BarsiTools(dbLimite).SugestaoAlocacao(1000.0);
        Checar(limitada["sugestoes"]!.AsArray().Count == 4
            && limitada["max_ativos"]!.GetValue<int>() == 4,
            "sugestao_alocacao limita a 4 ativos por aporte");
        Checar(limitada["excluidos"]!.AsArray().Count == 2
            && limitada["excluidos"]![0]!["motivos"]![0]!.GetValue<string>()
                .Contains("fora do limite de 4 ativos"),
            "sugestao_alocacao declara quem ficou fora pelo limite");
        // Regressao: a segunda passada acumula cotas sobre o no criado
        // como int na primeira; ler como long lancava excecao no CI.
        var somaCotas = limitada["sugestoes"]!.AsArray()
            .Sum(s => long.Parse(s!["cotas"]!.ToJsonString()));
        var somaValor = limitada["sugestoes"]!.AsArray()
            .Sum(s => s!["valor"]!.GetValue<double>());
        Checar(somaCotas > 0
            && Math.Abs(somaValor - limitada["total_alocado"]!.GetValue<double>()) < 0.01
            && limitada["total_alocado"]!.GetValue<double>() <= 1000.0,
            "sugestao_alocacao acumula cotas entre passadas sem excecao");
    }
    finally
    {
        SqliteConnection.ClearAllPools();
        if (File.Exists(dbLimite)) File.Delete(dbLimite);
    }

    var zerada = tools.SugestaoAlocacao(0);
    Checar(zerada["sugestoes"]!.AsArray().Count == 0, "orcamento zerado nao sugere nada");

    var caixa = tools.CaixaEAportes();
    Checar(caixa["saldo_caixa_rdb"]!.GetValue<double>() == 1500.0,
        "caixa_e_aportes espelha o canonico: ancora do usuario + RDB posterior, sem vazar outro usuario");
    Checar(caixa["total_bolsa_mais_caixa"]!.GetValue<double>() == 3500.0,
        "caixa_e_aportes soma bolsa (2000) + caixa canonico (1500)");

    // Pagina de 1, metricas da tabela inteira do usuario (sem vazar
    // o outro usuario): 3 total, 2 conferidas, DSS acerta as 2,
    // baseline trivial acerta 1 de 2.
    var feedback = tools.ResumoDssFeedback(1);
    Checar(feedback["previsoes"]!.AsArray().Count == 1
        && feedback["total"]!.GetValue<int>() == 3
        && feedback["conferidas"]!.GetValue<int>() == 2
        && feedback["aguardando"]!.GetValue<int>() == 1,
        "resumo_dss_feedback conta a tabela inteira, nao so a pagina");
    Checar(feedback["acerto_dss"]!.GetValue<double>() == 1.0
        && feedback["acerto_baseline"]!.GetValue<double>() == 0.5,
        "resumo_dss_feedback traz acuracia contra baseline trivial");

    var fiis = tools.RadarFiis();
    Checar(fiis["total"]!.GetValue<int>() == 1 && fiis["fiis"]![0]!["ticker"]!.GetValue<string>() == "EXEMPLO11",
        "radar_fiis filtra apenas FIIs e calcula dy_pct");

    // Somente leitura de verdade: escrever pela mesma conexao deve falhar.
    var escreveu = false;
    try
    {
        using var conn = new SqliteConnection(
            new SqliteConnectionStringBuilder { DataSource = db, Mode = SqliteOpenMode.ReadOnly }.ToString());
        conn.Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "INSERT INTO thesis_alerts VALUES (9,'X','y','z','w',1,'2026-12-26')";
        cmd.ExecuteNonQuery();
        escreveu = true;
    }
    catch (SqliteException) { /* esperado */ }
    Checar(!escreveu, "conexao somente leitura recusa escrita");
}
finally
{
    SqliteConnection.ClearAllPools();
    if (File.Exists(db)) File.Delete(db);
}

Console.WriteLine(falhas == 0 ? "TODOS OS TESTES PASSARAM" : $"{falhas} TESTE(S) FALHARAM");
return falhas == 0 ? 0 : 1;
