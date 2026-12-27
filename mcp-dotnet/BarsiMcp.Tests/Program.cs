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

    var zerada = tools.SugestaoAlocacao(0);
    Checar(zerada["sugestoes"]!.AsArray().Count == 0, "orcamento zerado nao sugere nada");

    var caixa = tools.CaixaEAportes();
    Checar(caixa["saldo_caixa_rdb"]!.GetValue<double>() == 1500.0,
        "caixa_e_aportes espelha o canonico: ancora do usuario + RDB posterior, sem vazar outro usuario");
    Checar(caixa["total_bolsa_mais_caixa"]!.GetValue<double>() == 3500.0,
        "caixa_e_aportes soma bolsa (2000) + caixa canonico (1500)");

    var feedback = tools.ResumoDssFeedback();
    Checar(feedback["total"]!.GetValue<int>() == 2 && feedback["conferidas"]!.GetValue<int>() == 1,
        "resumo_dss_feedback conta conferidas e aguardando");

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
