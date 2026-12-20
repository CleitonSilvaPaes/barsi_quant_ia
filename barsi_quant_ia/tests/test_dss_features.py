import sqlite3
from datetime import date, timedelta

from barsi.domain.dss_features import carregar_extras, extras_de_historico

HOJE = date(2026, 12, 19)


def _proventos_mensais(valor_por_mes, meses, fim=HOJE):
    registros = []
    ano, mes = fim.year, fim.month
    for _ in range(meses):
        registros.append((date(ano, mes, 15), valor_por_mes))
        mes -= 1
        if mes == 0:
            ano, mes = ano - 1, 12
    return registros


def _precos_mensais(inicio=10.0, crescimento=1.01, meses=24):
    precos = []
    for i in range(meses):
        ano = 2025 + (i // 12)
        mes = (i % 12) + 1
        precos.append((date(ano, mes, 28), inicio * (crescimento ** i)))
    return precos


def test_extras_com_historico_real():
    # 24 meses de provento constante por cota: tendencia neutra (1.0 -> 0.5),
    # regularidade alta, sem corte, 2 anos pagando.
    extras = extras_de_historico(
        _proventos_mensais(0.10, 24), _precos_mensais(), HOJE)
    assert abs(extras["tendencia"] - 0.5) < 0.05
    assert extras["regularidade"] >= 11 / 12
    assert extras["anos_pagando"] == 2
    assert extras["sem_corte"] == 1.0
    # Preco subindo 1% ao mes: razao 12m ~1.127 -> feature ~0.56.
    assert 0.54 < extras["preco_tendencia"] < 0.58
    # Volatilidade mensal constante -> retorno mensal sem variacao.
    assert extras["volatilidade"] > 0.99


def test_extras_detecta_corte_e_queda():
    # Ultimos 12m pagando metade dos 12m anteriores.
    recentes = _proventos_mensais(0.05, 12)
    antigos = [(HOJE - timedelta(days=365 + 30 * i), 0.10) for i in range(12)]
    extras = extras_de_historico(recentes + antigos, [], HOJE)
    assert extras["tendencia"] < 0.35
    assert extras["sem_corte"] == 0.0
    assert "preco_tendencia" not in extras  # sem precos: omite, nao inventa


def test_extras_sem_historico_omite_tudo():
    assert extras_de_historico([], [], HOJE) == {}


def test_carregar_extras_do_sqlite(tmp_path):
    db = tmp_path / "teste.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE dividends_received (ticker TEXT,"
        " data_pagamento TEXT, valor_por_cota REAL)")
    conn.execute(
        "CREATE TABLE price_history (ticker TEXT, data_pregao TEXT,"
        " preco_fechamento REAL)")
    for d, v in _proventos_mensais(0.10, 24, fim=date.today()):
        conn.execute("INSERT INTO dividends_received VALUES ('MXRF11', ?, ?)",
                     (d.isoformat(), v))
    for d, p in _precos_mensais():
        conn.execute("INSERT INTO price_history VALUES ('MXRF11', ?, ?)",
                     (d.isoformat(), p))
    conn.commit()
    conn.close()
    extras = carregar_extras(str(db), "mxrf11")
    assert "tendencia" in extras and "volatilidade" in extras
    # Banco inexistente nao quebra: scorer usa neutros declarados.
    assert carregar_extras(str(tmp_path / "nada.db"), "MXRF11") == {}


def test_extras_de_fundamentos_campo_a_campo_point_in_time():
    from barsi.domain.dss_features import extras_de_fundamentos

    registros = [
        # DFP anual: traz divida; ITR depois: ROE/LPA frescos, sem divida.
        ("2026-03-20", 0.18, 3.10, 1.4),
        ("2026-11-10", 0.21, 3.60, None),
        # Ainda nao publicado na data de corte: nao pode vazar.
        ("2027-03-20", 0.30, 9.99, 0.1),
    ]
    extras = extras_de_fundamentos(registros, HOJE)
    assert extras["roe"] == 0.21
    assert extras["lucro_estimado"] == 3.60
    assert extras["deb_ebitda"] == 1.4  # veio do DFP, campo a campo
    assert extras_de_fundamentos([], HOJE) == {}


def test_persistir_e_carregar_fundamentos(tmp_path):
    from datetime import date as _date

    from barsi.training.cvm_fundamentos import persistir_fundamentos

    db = tmp_path / "teste.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE dividends_received (ticker TEXT,"
        " data_pagamento TEXT, valor_por_cota REAL)")
    conn.execute(
        "CREATE TABLE price_history (ticker TEXT, data_pregao TEXT,"
        " preco_fechamento REAL)")
    conn.commit()
    conn.close()

    hoje = _date.today().isoformat()
    registros = [
        {"ticker": "BBAS3", "data": hoje, "roe": 0.20,
         "lucro_por_acao": 4.0, "deb_ebitda": None, "fonte": "cvm_itr"},
    ]
    assert persistir_fundamentos(str(db), registros) == 1
    # Idempotente: rodar de novo nao duplica.
    assert persistir_fundamentos(str(db), registros) == 1
    extras = carregar_extras(str(db), "bbas3")
    assert extras["roe"] == 0.20
    assert extras["lucro_estimado"] == 4.0
    assert "deb_ebitda" not in extras  # sem dado: omite, nao inventa


def test_lucro_absurdo_e_omitido():
    from barsi.domain.dss_features import extras_de_fundamentos

    extras = extras_de_fundamentos(
        [("2026-11-12", 0.16, 1697.2, None)], HOJE)
    assert extras["roe"] == 0.16
    assert "lucro_estimado" not in extras
