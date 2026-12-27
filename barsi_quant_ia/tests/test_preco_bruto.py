"""Tratamento de eventos corporativos no preco bruto (dados ficticios)."""
import sqlite3

from barsi.training.preco_bruto import (
    ajustar_fechamentos,
    snapshots_mensais_brutos,
)


def test_provento_ajusta_retroativo():
    diarios = [("2020-01-02", 100.0), ("2020-01-03", 99.0),
               ("2020-01-06", 90.0), ("2020-01-07", 91.0)]
    # ex de 9,00 em 2020-01-06: queda 99 -> 90 e o provento, nao perda
    ajustados, eventos = ajustar_fechamentos(
        diarios, [("2020-01-06", 9.0)])
    assert [e["tipo"] for e in eventos] == ["provento"]
    # retorno ajustado no ex ~ 0; nivel atual intacto
    assert abs(ajustados[2][1] / ajustados[1][1] - 1.0) < 0.02
    assert ajustados[-1][1] == 91.0


def test_desdobramento_detectado():
    diarios = [("2020-01-02", 100.0), ("2020-01-03", 102.0),
               ("2020-01-06", 51.5), ("2020-01-07", 52.0)]
    ajustados, eventos = ajustar_fechamentos(diarios, [])
    assert [e["tipo"] for e in eventos] == ["desdobramento"]
    # 2:1 com alta de mercado: retorno ajustado ~ +1%, nao -49%
    assert abs(ajustados[2][1] / ajustados[1][1] - 1.0) < 0.03


def test_grupamento_detectado():
    diarios = [("2020-01-02", 1.0), ("2020-01-03", 1.02),
               ("2020-01-06", 9.8), ("2020-01-07", 10.0)]
    ajustados, eventos = ajustar_fechamentos(diarios, [])
    assert [e["tipo"] for e in eventos] == ["desdobramento"]
    assert abs(ajustados[2][1] / ajustados[1][1] - 1.0) < 0.1


def test_queda_real_sem_razao_simples_nao_ajusta():
    # -43% sem razao simples compativel: fica como retorno real
    diarios = [("2020-01-02", 100.0), ("2020-01-03", 57.0),
               ("2020-01-06", 61.0)]
    ajustados, eventos = ajustar_fechamentos(diarios, [])
    assert eventos == []
    assert ajustados[0][1] == 100.0


def test_snapshots_separam_bruto_e_ajustado(tmp_path):
    db = tmp_path / "brutos.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE precos_brutos_b3 (ticker TEXT, data_pregao TEXT,"
        " fechamento REAL, PRIMARY KEY (ticker, data_pregao))")
    conn.executemany(
        "INSERT INTO precos_brutos_b3 VALUES (?, ?, ?)",
        [("EXEMPLO3", "2020-01-31", 100.0),
         ("EXEMPLO3", "2020-02-27", 50.0),
         ("EXEMPLO3", "2020-02-28", 51.0)])
    conn.commit()
    conn.close()
    snaps, eventos = snapshots_mensais_brutos(
        str(db), ["EXEMPLO3", "AUSENTE3"], [], {"EXEMPLO3": 0.9})
    assert len(snaps) == 2  # AUSENTE3 fora, sem preco inventado
    jan, fev = snaps
    assert jan["preco"] == 100.0 and jan["preco_ajustado"] == 50.0
    assert fev["preco"] == 51.0 and fev["preco_ajustado"] == 51.0
    assert jan["fonte_preco"] == "cotahist_b3_bruto_tratado"
    assert eventos["desdobramento"] == 1
