"""Definições de Schema SQLite e Constantes Iniciais para o Repositório Barsi.

Centraliza DDLs, sementes padrão de orçamento, regras de categorização por palavras-chave,
definições de artefatos personalizados e preferências de alertas/agendamento.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

# Versão canônica do schema SQLite (PRAGMA user_version) para controle de migrações e rollback
SCHEMA_VERSION: int = 14

INIT_BUDGET_SCHEMA_SQL = """
    -- 1. Categorias canônicas de despesa (fonte única da verdade)
    CREATE TABLE IF NOT EXISTS expense_categories (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        name        TEXT NOT NULL UNIQUE,
        kind        TEXT NOT NULL CHECK (kind IN ('fixa','variavel','tributo','reserva','investimento','entrada')),
        active      INTEGER NOT NULL DEFAULT 1,
        created_at  TEXT NOT NULL DEFAULT (datetime('now'))
    );

    -- 2. Despesas recorrentes com janela de validade (substitui if m == "...")
    CREATE TABLE IF NOT EXISTS recurring_expenses (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        category_id  INTEGER NOT NULL REFERENCES expense_categories(id),
        amount       REAL NOT NULL CHECK (amount >= 0),
        valid_from   TEXT NOT NULL,            -- 'YYYY-MM-01'
        valid_to     TEXT,                     -- NULL = vigente
        source       TEXT NOT NULL DEFAULT 'seed',  -- 'seed'|'manual'|'ofx'
        notes        TEXT,
        created_at   TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_recurring_lookup
        ON recurring_expenses(category_id, valid_from, valid_to);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_recurring_unique_period
        ON recurring_expenses(category_id, valid_from);

    -- 3. Transações OFX persistidas (o extrato vira tabela, deixa de ser volátil)
    CREATE TABLE IF NOT EXISTS transacoes (
        id                INTEGER PRIMARY KEY AUTOINCREMENT,
        fitid             TEXT NOT NULL,
        data              TEXT NOT NULL,        -- 'YYYY-MM-DD'
        mes_ano           TEXT NOT NULL,        -- 'YYYY-MM' (derivado, indexado)
        tipo              TEXT NOT NULL,        -- 'CREDIT'|'DEBIT'
        valor             REAL NOT NULL,
        descricao         TEXT NOT NULL,
        categoria         TEXT NOT NULL DEFAULT 'Outros',
        ticker            TEXT,
        origem            TEXT NOT NULL DEFAULT 'CONTA',   -- 'CONTA'|'CARTAO'
        categoria_id      INTEGER REFERENCES expense_categories(id),
        conciliado        INTEGER NOT NULL DEFAULT 0,
        user_id           INTEGER DEFAULT 1,
        feedback_usuario  TEXT,
        anomaly_score     REAL,
        UNIQUE(fitid, tipo, valor)
    );
    CREATE INDEX IF NOT EXISTS idx_transacoes_mes ON transacoes(mes_ano, categoria);

    -- Saldo de caixa/RDB registrado pelo investidor (ancora auditavel).
    -- O OFX da conta so mostra aplicacoes/resgates: sem o saldo inicial e
    -- sem o rendimento interno do RDB, o liquido OFX nao fecha o saldo.
    -- O saldo canonico = ultimo registro + movimentos RDB posteriores.
    CREATE TABLE IF NOT EXISTS saldo_caixa_registros (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id    INTEGER NOT NULL DEFAULT 1,
        data       TEXT NOT NULL,        -- 'YYYY-MM-DD' do saldo
        valor      REAL NOT NULL CHECK (valor >= 0),
        fonte      TEXT NOT NULL DEFAULT 'manual',
        nota       TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_saldo_caixa_user_data
        ON saldo_caixa_registros(user_id, data DESC, id DESC);

    -- Aporte mensal configurado pelo investidor, com vigencia: vale o
    -- registro mais recente com vigencia_inicio <= hoje; um registro
    -- futuro programa o reajuste (ex.: novo valor a partir de janeiro).
    CREATE TABLE IF NOT EXISTS aporte_mensal_config (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id         INTEGER NOT NULL DEFAULT 1,
        valor           REAL NOT NULL CHECK (valor >= 0),
        vigencia_inicio TEXT NOT NULL,  -- 'YYYY-MM-DD'
        nota            TEXT,
        created_at      TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_aporte_config_user_vigencia
        ON aporte_mensal_config(user_id, vigencia_inicio DESC, id DESC);

    -- Previsoes do DSS registradas em producao para feedback: cada
    -- score vira uma linha (idempotente por dia/ticker/modelo) e o
    -- desfecho e conferido contra os proventos reais na janela de
    -- 12 meses, com o mesmo rotulo do treino walk-forward.
    CREATE TABLE IF NOT EXISTS dss_previsoes (
        id                INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id           INTEGER NOT NULL DEFAULT 1,
        data              TEXT NOT NULL,  -- 'YYYY-MM-DD' da previsao
        ticker            TEXT NOT NULL,
        score             REAL NOT NULL,
        decisao           TEXT NOT NULL,  -- 'veto'|'alerta'|'livre'
        modelo_versao     TEXT NOT NULL,
        features_json     TEXT,
        base_12m_por_cota REAL NOT NULL DEFAULT 0,
        base_fonte        TEXT,           -- 'recebidos'|'b3_oficial'|'b3_oficial_retroativa'|NULL (sem base)
        desfecho          TEXT,           -- NULL|'sustentou'|'cortou'
        conferido_em      TEXT,
        created_at        TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(user_id, data, ticker, modelo_versao)
    );
    CREATE INDEX IF NOT EXISTS idx_dss_previsoes_user_data
        ON dss_previsoes(user_id, data DESC, ticker);

    -- Documentos oficiais (CVM/B3) ja processados pelo coletor de
    -- anuncios: o scan diario nao rebaixa o mesmo PDF.
    CREATE TABLE IF NOT EXISTS anuncios_oficiais_vistos (
        protocolo   TEXT PRIMARY KEY,
        ticker      TEXT,
        created_at  TEXT NOT NULL DEFAULT (datetime('now'))
    );

    -- Cobertura dos coletores (schema v11): cada documento/item visto
    -- pelos coletores de proventos vira uma linha idempotente por
    -- (coletor, chave), com desfecho extraido/ignorado/falha e o motivo
    -- do ignorado. Sem isto, anuncio em formato incomum falhava em
    -- silencio conservador e ninguem via o que foi descartado, nem por
    -- que. Nao guarda URL, host nem segredo: so emissor, assunto/tipo
    -- resumido e contagens.
    CREATE TABLE IF NOT EXISTS cobertura_coletores (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        coletor       TEXT NOT NULL,  -- 'anuncios_oficiais'|'proventos_b3'
        emissor       TEXT NOT NULL,  -- ticker ou codigo do emissor
        chave         TEXT NOT NULL,  -- identidade do documento/item
        status        TEXT NOT NULL CHECK (status IN ('extraido','ignorado','falha')),
        motivo        TEXT,           -- codigo do motivo (NULL se extraido)
        detalhe       TEXT,           -- assunto do documento / tipo do item
        registros     INTEGER NOT NULL DEFAULT 0,  -- proventos extraidos
        vezes         INTEGER NOT NULL DEFAULT 1,  -- coletas que viram de novo
        primeira_vez  TEXT NOT NULL DEFAULT (datetime('now')),
        ultima_vez    TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(coletor, chave)
    );
    CREATE INDEX IF NOT EXISTS idx_cobertura_coletor_emissor
        ON cobertura_coletores(coletor, emissor, status);
    CREATE INDEX IF NOT EXISTS idx_cobertura_ultima_vez
        ON cobertura_coletores(ultima_vez DESC);

    -- 4. Snapshot mensal de budget (auditoria + consulta rápida)
    CREATE TABLE IF NOT EXISTS budget_entries (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        mes_ano      TEXT NOT NULL,             -- 'YYYY-MM'
        category_id  INTEGER NOT NULL REFERENCES expense_categories(id),
        amount       REAL NOT NULL,
        source       TEXT NOT NULL,             -- 'ofx'|'recurring'|'manual'|'default'
        updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(mes_ano, category_id)
    );

    -- 5. Posições persistidas (o pipeline passa a poder reconstruir carteira do zero)
    CREATE TABLE IF NOT EXISTS positions (
        ticker              TEXT PRIMARY KEY,
        empresa             TEXT,
        setor               TEXT,
        qtd_antes           INTEGER DEFAULT 0,
        qtd_aporte          INTEGER DEFAULT 0,
        preco_atual         REAL DEFAULT 0,
        div_proj            REAL DEFAULT 0,
        preco_teto          REAL DEFAULT 0,
        margem_seguranca    REAL DEFAULT 0,
        feedback_usuario    TEXT DEFAULT '',
        insight_atual       TEXT DEFAULT '',
        teto_manual         INTEGER DEFAULT 0,
        custo_medio         REAL DEFAULT 0.0,
        updated_at          TEXT DEFAULT (datetime('now'))
    );

    -- 6. Tabela de palavras-chave para categorização sem hardcode no Python
    CREATE TABLE IF NOT EXISTS category_keywords (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        keyword      TEXT NOT NULL,
        category     TEXT NOT NULL,
        bucket       TEXT NOT NULL,  -- 'variavel' | 'tributo' | 'entrada' | 'investimento' | 'fixa' | 'reserva'
        priority     INTEGER DEFAULT 100,
        created_at   TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(keyword, category)
    );

    -- 7. Histórico de notificações para desduplicação diária (máx 1 alerta por ticker/dia)
    CREATE TABLE IF NOT EXISTS notification_log (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker       TEXT NOT NULL,
        alert_type   TEXT NOT NULL,
        sent_date    TEXT NOT NULL DEFAULT (date('now')),
        sent_at      TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(ticker, alert_type, sent_date)
    );

    -- 8. Snapshots mensais de patrimônio para a curva histórica (Analytics & Home)
    CREATE TABLE IF NOT EXISTS portfolio_snapshots (
        id                   INTEGER PRIMARY KEY AUTOINCREMENT,
        data_snapshot        TEXT NOT NULL, -- 'YYYY-MM-DD'
        patrimonio_total     REAL NOT NULL DEFAULT 0,
        cotas_totais         INTEGER NOT NULL DEFAULT 0,
        dividendos_mes       REAL NOT NULL DEFAULT 0,
        aporte_planejado     REAL NOT NULL DEFAULT 0,
        rentabilidade_mes    REAL DEFAULT 0,
        setores_json         TEXT DEFAULT '{}',
        user_id              INTEGER DEFAULT 1,
        created_at           TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(data_snapshot, user_id)
    );

    -- 9. Histórico de Análises da IA para RLHF e explicabilidade
    CREATE TABLE IF NOT EXISTS historico_analises (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT,
        ticker TEXT,
        data_analise TEXT DEFAULT (datetime('now')),
        preco REAL,
        preco_teto REAL,
        margem_seguranca REAL,
        resumo_web TEXT,
        insight_ia TEXT,
        acao_sugerida TEXT,
        feedback_usuario TEXT,
        provider TEXT,
        model TEXT,
        latency_ms INTEGER,
        fallback_used INTEGER,
        UNIQUE(run_id, ticker)
    );

    -- 10. Histórico Diário de Preços Reais para Gráficos e Curva de Patrimônio
    CREATE TABLE IF NOT EXISTS price_history (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker           TEXT NOT NULL,
        data_pregao      TEXT NOT NULL, -- 'YYYY-MM-DD'
        preco_fechamento REAL NOT NULL,
        volume           REAL DEFAULT 0,
        created_at       TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(ticker, data_pregao)
    );
    CREATE INDEX IF NOT EXISTS idx_price_history_lookup ON price_history(ticker, data_pregao);

    -- 11. Fila de Escrita Pendente no Google Sheets (Outbox Pattern)
    CREATE TABLE IF NOT EXISTS pending_sheets_writes (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker       TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at   TEXT NOT NULL DEFAULT (datetime('now')),
        retry_count  INTEGER DEFAULT 0
    );

    -- 12. Cache Persistente das Posições do Google Sheets em SQLite
    CREATE TABLE IF NOT EXISTS sheets_positions_cache (
        ticker       TEXT PRIMARY KEY,
        payload_json TEXT NOT NULL,
        expires_at   TEXT NOT NULL,
        updated_at   TEXT NOT NULL DEFAULT (datetime('now'))
    );

    -- 13. Dividendos Reais Recebidos (P0: dividends_received)
    CREATE TABLE IF NOT EXISTS dividends_received (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker           TEXT NOT NULL,
        data_pagamento   TEXT NOT NULL, -- 'YYYY-MM-DD'
        mes_ano          TEXT NOT NULL, -- 'YYYY-MM'
        valor_total      REAL NOT NULL CHECK (valor_total >= 0),
        valor_por_cota   REAL NOT NULL DEFAULT 0.0,
        quantidade       INTEGER NOT NULL DEFAULT 0,
        tipo             TEXT NOT NULL DEFAULT 'DIVIDENDO', -- 'DIVIDENDO' | 'JCP' | 'RENDIMENTO'
        fonte            TEXT NOT NULL DEFAULT 'manual',    -- 'manual' | 'ofx' | 'b3'
        created_at       TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_dividends_ticker ON dividends_received(ticker, data_pagamento);
    CREATE INDEX IF NOT EXISTS idx_dividends_mes ON dividends_received(mes_ano);

    -- 14. Histórico de Execuções (Runs do Pipeline)
    CREATE TABLE IF NOT EXISTS runs (
        run_id           TEXT PRIMARY KEY,
        timestamp        TEXT DEFAULT (datetime('now')),
        duration_ms      INTEGER,
        tickers_analyzed INTEGER,
        memory_peak_mb   REAL,
        errors           TEXT
    );

    -- 15. Configuração do Scheduler (Singleton id = 1)
    CREATE TABLE IF NOT EXISTS scheduler_config (
        id            INTEGER PRIMARY KEY CHECK (id = 1),  -- singleton
        enabled       INTEGER NOT NULL DEFAULT 1,
        days_of_week  TEXT NOT NULL DEFAULT '1,2,3,4,5',   -- ISO: 1=Seg..7=Dom
        hours         TEXT NOT NULL DEFAULT '9,10,11,12,13,14,15,16,17,18',
        minute        INTEGER NOT NULL DEFAULT 0 CHECK (minute BETWEEN 0 AND 59),
        updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
        updated_by    TEXT
    );

    -- 16. Preferências de Notificação Proativa
    CREATE TABLE IF NOT EXISTS notification_preferences (
        alert_type    TEXT PRIMARY KEY,
        enabled       INTEGER NOT NULL DEFAULT 1,
        updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
        updated_by    TEXT
    );

    -- 17. Definições de Artefatos Personalizados (Relatórios Dinâmicos)
    CREATE TABLE IF NOT EXISTS custom_artifacts (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        name          TEXT NOT NULL UNIQUE,
        description   TEXT,
        chart_type    TEXT NOT NULL,
        data_source   TEXT NOT NULL,
        fields        TEXT NOT NULL,
        filters       TEXT,
        user_id       INTEGER DEFAULT 1,
        visible_in    TEXT NOT NULL DEFAULT '["analytics"]',
        created_at    TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
    );

    -- 18. Metas Financeiras Barsi (Dashboard de Metas & Objetivos)
    CREATE TABLE IF NOT EXISTS financial_goals (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        tipo          TEXT NOT NULL CHECK (tipo IN ('renda_passiva', 'patrimonio', 'acoes_ticker', 'aporte_mensal', 'custom')),
        titulo        TEXT NOT NULL,
        ticker        TEXT,
        valor_alvo    REAL NOT NULL CHECK (valor_alvo > 0),
        prazo_meses   INTEGER,
        notas         TEXT,
        created_at    TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
    );

    -- 19. Alertas de Mudança de Tese Barsi (Early Warning NLP)
    CREATE TABLE IF NOT EXISTS thesis_alerts (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker       TEXT NOT NULL,
        risk_type    TEXT NOT NULL,
        severity     TEXT NOT NULL,
        headline     TEXT NOT NULL,
        snippet      TEXT NOT NULL,
        source       TEXT DEFAULT 'google_rss',
        user_id      INTEGER DEFAULT 1,
        active       INTEGER DEFAULT 1,
        created_at   TEXT DEFAULT (datetime('now')),
        dismissed_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_thesis_alerts_ticker ON thesis_alerts(ticker, active);

    -- 20. Auditoria de Ações Administrativas e de Segurança (Audit Log)
    CREATE TABLE IF NOT EXISTS audit_log (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        actor_id       INTEGER,
        actor_username TEXT,
        action         TEXT NOT NULL,
        target         TEXT,
        reason         TEXT,
        ip             TEXT,
        hostname       TEXT,
        created_at     TEXT DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_audit_log_action ON audit_log(action, created_at);

    -- 21. Tabela de Revogação de Sessões (Logout e Invalidação de JTI)
    CREATE TABLE IF NOT EXISTS session_revocation (
        jti         TEXT PRIMARY KEY,
        user_id     INTEGER,
        revoked_at  REAL NOT NULL,
        expires_at  REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_session_revocation_exp ON session_revocation(expires_at);

    -- 22. Rate Limiting Persistido de Tentativas de Login
    CREATE TABLE IF NOT EXISTS login_attempts (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        ip            TEXT NOT NULL,
        attempted_at  REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_login_attempts_ip ON login_attempts(ip, attempted_at);

    -- 23. Fundamentos CVM point-in-time (features payout/ROE/divida do DSS)
    -- data_publicacao = DT_RECEB: o numero so vale depois de publico.
    CREATE TABLE IF NOT EXISTS fundamentos_cvm (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker          TEXT NOT NULL,
        data_publicacao TEXT NOT NULL, -- 'YYYY-MM-DD' (DT_RECEB)
        roe             REAL,
        lucro_por_acao  REAL,
        deb_ebitda      REAL,
        fonte           TEXT NOT NULL DEFAULT 'cvm_dfp', -- 'cvm_dfp'|'cvm_itr'
        created_at      TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(ticker, data_publicacao, fonte)
    );
    CREATE INDEX IF NOT EXISTS idx_fundamentos_cvm_lookup
        ON fundamentos_cvm(ticker, data_publicacao);

    -- 24. Proventos anunciados (data-com/pagamento futuros conhecidos)
    CREATE TABLE IF NOT EXISTS proventos_anunciados (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker          TEXT NOT NULL,
        tipo            TEXT NOT NULL, -- 'dividendo'|'jcp'|...
        valor_por_acao  REAL NOT NULL,
        data_com        TEXT,          -- 'YYYY-MM-DD', ultimo dia com direito
        data_pagamento  TEXT,          -- 'YYYY-MM-DD'
        fonte           TEXT NOT NULL DEFAULT 'manual',
        created_at      TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(ticker, tipo, valor_por_acao, data_com, data_pagamento)
    );
    CREATE INDEX IF NOT EXISTS idx_proventos_anunciados_data_com
        ON proventos_anunciados(data_com);

    -- 25. Precos brutos oficiais do COTAHIST/B3 (nao ajustados).
    -- Tabela separada do price_history ajustado de proposito: misturar
    -- preco bruto com ajustado contamina retorno e ML. O ETL
    -- (services/cotahist) filtra carteira + universo de treino, grava
    -- idempotente por ticker/data e apaga o ZIP fonte.
    CREATE TABLE IF NOT EXISTS precos_brutos_b3 (
        ticker          TEXT NOT NULL,
        data_pregao     TEXT NOT NULL, -- 'YYYY-MM-DD'
        abertura        REAL,
        maxima          REAL,
        minima          REAL,
        fechamento      REAL NOT NULL,
        negocios        INTEGER,
        quantidade      INTEGER,
        volume          REAL,
        fator_cotacao   INTEGER NOT NULL DEFAULT 1,
        fonte           TEXT NOT NULL DEFAULT 'cotahist_b3',
        created_at      TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (ticker, data_pregao)
    );
    CREATE INDEX IF NOT EXISTS idx_precos_brutos_lookup
        ON precos_brutos_b3(ticker, data_pregao);

    -- 26. Proventos oficiais por acao (dado de mercado, sem user_id):
    -- tudo que o endpoint publico da B3 lista para a classe, passado
    -- e futuro, nao so o pagamento futuro de proventos_anunciados.
    -- E a base comparavel do feedback do DSS quando o investidor nao
    -- tem recebimento local nos 12m anteriores a previsao (posicao
    -- nova): sem isso a previsao nasce com base zero e nunca ganha
    -- rotulo. Separado de dividends_received de proposito: provento
    -- que o investidor nao recebeu nao entra no dinheiro dele.
    -- Limite da fonte, medido em 2026-12-28: o endpoint lista as
    -- deliberacoes vigentes/recentes, nao o historico completo de
    -- anos; a base soma o que a fonte oficial ainda lista com
    -- pagamento na janela, e a fonte fica declarada na previsao.
    CREATE TABLE IF NOT EXISTS proventos_oficiais (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker          TEXT NOT NULL,
        tipo            TEXT NOT NULL, -- 'dividendo'|'jcp'|'rendimento'
        valor_por_acao  REAL NOT NULL CHECK (valor_por_acao > 0),
        data_com        TEXT,          -- 'YYYY-MM-DD', ultimo dia com direito
        data_pagamento  TEXT NOT NULL, -- 'YYYY-MM-DD'
        fonte           TEXT NOT NULL DEFAULT 'b3',
        created_at      TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_proventos_oficiais_chave
        ON proventos_oficiais(ticker, tipo, valor_por_acao,
                              COALESCE(data_com, ''), data_pagamento);
    CREATE INDEX IF NOT EXISTS idx_proventos_oficiais_lookup
        ON proventos_oficiais(ticker, data_pagamento);
    CREATE TABLE IF NOT EXISTS cotahist_importacoes (
        ano             INTEGER PRIMARY KEY,
        linhas_lidas    INTEGER NOT NULL,
        linhas_gravadas INTEGER NOT NULL,
        tickers_json    TEXT NOT NULL,
        data_min        TEXT,
        data_max        TEXT,
        bytes_zip       INTEGER,
        importado_em    TEXT NOT NULL DEFAULT (datetime('now'))
    );

    -- 27. Historico de posicao por data (schema v12, roadmap 2.5):
    -- cada mudanca de quantidade vira um evento com fonte declarada,
    -- para a reconciliacao de proventos usar a quantidade da
    -- data-com em vez da quantidade atual. quantidade_apos e a
    -- verdade consultada (ultimo evento com data <= data-com);
    -- quantidade_delta e informativo e fica NULL quando a
    -- quantidade anterior e desconhecida (primeiro registro/base),
    -- nunca inventado. Eventos passados so nascem de fonte real:
    -- a base inicial vem da posicao vigente registrada em
    -- positions.updated_at; nada de reconstruir compra antiga sem
    -- documento. Isolamento por user_id em toda leitura/escrita.
    CREATE TABLE IF NOT EXISTS posicao_eventos (
        id                INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id           INTEGER NOT NULL DEFAULT 1,
        ticker            TEXT NOT NULL,
        data              TEXT NOT NULL,  -- 'YYYY-MM-DD' do evento/registro
        tipo              TEXT NOT NULL CHECK (tipo IN ('compra','venda','quantidade')),
        quantidade_delta  INTEGER,        -- NULL = anterior desconhecida
        quantidade_apos   INTEGER NOT NULL CHECK (quantidade_apos >= 0),
        fonte             TEXT NOT NULL,  -- 'manual'|'custodia_b3'|'ofx'|...
        nota              TEXT,
        chave             TEXT,           -- idempotencia (base inicial)
        created_at        TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(user_id, chave)
    );
    CREATE INDEX IF NOT EXISTS idx_posicao_eventos_lookup
        ON posicao_eventos(user_id, ticker, data DESC, id DESC);

    -- 28. Sentimento de noticias do Trade Score (schema v14,
    -- roadmap 3.4): historico completo por coleta, fonte publica
    -- declarada, para cache de 24h e avaliacao fora da amostra
    -- antes de qualquer aumento do peso de 5%. Sem registro nao
    -- ha sentimento: o componente sai da conta, nunca neutro
    -- disfarcado de medido.
    CREATE TABLE IF NOT EXISTS sentimento_trade (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker TEXT NOT NULL,
        score REAL NOT NULL,
        componente REAL NOT NULL,
        rotulo TEXT NOT NULL,
        fonte TEXT NOT NULL,
        coletado_em TEXT NOT NULL,
        noticia_mais_recente_em TEXT,
        manchetes INTEGER NOT NULL,
        termos INTEGER NOT NULL,
        titulos_json TEXT NOT NULL DEFAULT '[]'
    );
    CREATE INDEX IF NOT EXISTS idx_sentimento_trade_lookup
        ON sentimento_trade(ticker, coletado_em DESC, id DESC);
"""

DEFAULT_GOAL_SEEDS: List[Dict[str, Any]] = [
    {
        "tipo": "renda_passiva",
        "titulo": "Primeiro Salário Mínimo em Dividendos",
        "valor_alvo": 1500.0,
        "ticker": None,
        "prazo_meses": 24,
        "notas": "Meta Barsi: Renda passiva mensal média cobrindo despesas essenciais."
    },
    {
        "tipo": "patrimonio",
        "titulo": "Patrimônio Acumulado de R$ 100.000",
        "valor_alvo": 100000.0,
        "ticker": None,
        "prazo_meses": 36,
        "notas": "Ponto de inflexão da bola de neve dos juros compostos."
    },
    {
        "tipo": "acoes_ticker",
        "titulo": "1.000 Ações de Banco do Brasil (BBAS3)",
        "valor_alvo": 1000.0,
        "ticker": "BBAS3",
        "prazo_meses": 12,
        "notas": "Foco no número de ações geradoras no setor bancário perene."
    }
]

DEFAULT_KEYWORDS: List[Tuple[str, str, str, int]] = [
    # Despesas Variáveis
    ("SUPERMERCADO", "Despesas Variáveis", "variavel", 100),
    ("ARCHER", "Despesas Variáveis", "variavel", 100),
    ("KOCH", "Despesas Variáveis", "variavel", 100),
    ("POSTO", "Despesas Variáveis", "variavel", 100),
    ("BARBEARIA", "Despesas Variáveis", "variavel", 100),
    ("RESTAURANTE", "Despesas Variáveis", "variavel", 100),
    ("DELIVERY", "Despesas Variáveis", "variavel", 100),
    ("FARMACIA", "Despesas Variáveis", "variavel", 100),
    ("DROGARIA", "Despesas Variáveis", "variavel", 100),
    ("FARMAJU", "Despesas Variáveis", "variavel", 100),
    ("LANCHONETE", "Despesas Variáveis", "variavel", 100),
    ("LANCHES", "Despesas Variáveis", "variavel", 100),
    ("BURGUER", "Despesas Variáveis", "variavel", 100),
    ("SABOR", "Despesas Variáveis", "variavel", 100),
    ("CANTINA", "Despesas Variáveis", "variavel", 100),
    ("VEST", "Despesas Variáveis", "variavel", 100),
    ("MODAS", "Despesas Variáveis", "variavel", 100),
    ("RECARGA", "Despesas Variáveis", "variavel", 100),
    # Tributos
    ("DAS-SIMPLES", "Tributos & Taxas", "tributo", 100),
    ("SEFAZ", "Tributos & Taxas", "tributo", 100),
    ("DETRAN", "Tributos & Taxas", "tributo", 100),
    ("LICENCIAMENTO", "Tributos & Taxas", "tributo", 100),
    ("TRIBUTO", "Tributos & Taxas", "tributo", 100),
    # Cooperativa
    ("AILOS", "Cooperativa Ailos", "fixa", 100),
    ("VIACREDI", "Cooperativa Ailos", "fixa", 90),
    # Reserva
    ("RDB", "Reserva / RDB", "reserva", 100),
    ("CAIXINHA", "Reserva / RDB", "reserva", 100),
    ("RESERVA", "Reserva / RDB", "reserva", 100),
]

# ⚠️ Valores sintéticos de demonstração para onboarding inicial e testes automatizados.
# Não contêm valores ou despesas financeiras reais (em conformidade com .rules § 2 e § 7).
# Em instalações reais, configure via interface web (/budget), extratos bancários (.ofx)
# ou crie um arquivo local gitignored 'memory/seeds_local.json' (ou defina BARSI_SEEDS_JSON).
DEFAULT_BUDGET_SEEDS: List[Tuple[str, float, str, str]] = [
    ("Reserva de Emergência (Exemplo)", 100.00, "2026-01-01", "reserva"),
    ("Moradia / Despesas Fixas (Exemplo)", 500.00, "2026-01-01", "fixa"),
    ("Compromissos Recorrentes (Exemplo)", 300.00, "2026-01-01", "fixa"),
    ("Tributos & Taxas (Exemplo)", 50.00, "2026-01-01", "tributo"),
    ("Alimentação & Mercado (Exemplo)", 400.00, "2026-01-01", "variavel"),
    ("Transporte & Combustível (Exemplo)", 150.00, "2026-01-01", "variavel"),
]

# Fatores da curva histórica sintética para seed inicial de visualização (6 meses precedentes).
# Simulam a evolução progressiva do portfólio no primeiro acesso antes da consolidação de snapshots reais.
DEFAULT_SYNTHETIC_CURVE_FACTORS = (0.45, 0.55, 0.67, 0.78, 0.90, 1.0)

DEFAULT_SCHEDULER_DAYS = "1,2,3,4,5"
DEFAULT_SCHEDULER_HOURS = "9,10,11,12,13,14,15,16,17,18"

DEFAULT_NOTIFICATION_PREFS: List[Tuple[str, int]] = [
    ("margem_20", 1),  # alertas individuais >= 20% de margem
    ("radar_summary", 1),  # resumo horário consolidado
    ("radar_b3", 1),  # screening diário B3 ampliado
    ("rebalanceamento_setorial", 1),  # alertas de concentração setorial
]

VALID_ALERT_TYPES = {alert_type for alert_type, _ in DEFAULT_NOTIFICATION_PREFS}

VALID_CHART_TYPES = {"line", "bar", "doughnut", "pie"}

VALID_DATA_SOURCES: Dict[str, Any] = {
    "positions": {
        "name": "Posições da Carteira",
        "table": "positions",
        "allowed_fields": {
            "ticker": "ticker",
            "empresa": "empresa",
            "setor": "setor",
            "preco_atual": "preco_atual",
            "preco_teto": "preco_teto",
            "margem_seguranca": "margem_seguranca",
            "div_proj": "div_proj",
            "qtd_antes": "qtd_antes",
            "qtd_aporte": "qtd_aporte",
            "custo_medio": "custo_medio",
            "valor_mercado": "((COALESCE(qtd_antes, 0) + COALESCE(qtd_aporte, 0)) * COALESCE(preco_atual, 0.0))",
        },
        "default_order": "margem_seguranca DESC",
    },
    "portfolio_snapshots": {
        "name": "Evolução do Patrimônio (Snapshots)",
        "table": "portfolio_snapshots",
        "allowed_fields": {
            "data_snapshot": "data_snapshot",
            "patrimonio_total": "patrimonio_total",
            "cotas_totais": "cotas_totais",
            "dividendos_mes": "dividendos_mes",
            "aporte_planejado": "aporte_planejado",
            "rentabilidade_mes": "rentabilidade_mes",
        },
        "default_order": "data_snapshot ASC",
    },
    "dividends_received": {
        "name": "Dividendos Recebidos",
        "table": "dividends_received",
        "allowed_fields": {
            "ticker": "ticker",
            "data_pagamento": "data_pagamento",
            "mes_ano": "mes_ano",
            "valor_total": "valor_total",
            "valor_por_cota": "valor_por_cota",
            "quantidade": "quantidade",
            "tipo": "tipo",
            "fonte": "fonte",
        },
        "default_order": "data_pagamento ASC",
    },
    "dividends": {
        "name": "Dividendos Recebidos",
        "table": "dividends_received",
        "allowed_fields": {
            "ticker": "ticker",
            "data_pagamento": "data_pagamento",
            "mes_ano": "mes_ano",
            "valor_total": "valor_total",
            "valor_por_cota": "valor_por_cota",
            "quantidade": "quantidade",
            "tipo": "tipo",
            "fonte": "fonte",
        },
        "default_order": "data_pagamento ASC",
    },
    "transacoes": {
        "name": "Transações / Fluxo Financeiro",
        "table": "transacoes",
        "allowed_fields": {
            "data": "data",
            "mes_ano": "mes_ano",
            "tipo": "tipo",
            "valor": "valor",
            "descricao": "descricao",
            "categoria": "categoria",
            "origem": "origem",
        },
        "default_order": "data ASC",
    },
}
