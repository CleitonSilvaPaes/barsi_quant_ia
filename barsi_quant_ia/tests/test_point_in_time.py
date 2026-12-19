"""PR 4: dataset point-in-time sem vazamento + walk-forward honesto."""
from datetime import date

from barsi.training.point_in_time import (
    build_samples,
    evaluate_walk_forward,
    walk_forward_splits,
)


def _divs(ticker, anos_valores):
    out = []
    for ano, valor in anos_valores:
        for mes in (3, 6, 9, 12):
            out.append({"ticker": ticker, "data": f"{ano}-{mes:02d}-15",
                        "valor_por_cota": valor / 4})
    return out


def test_rotulo_olha_futuro_features_nao():
    # BBAS3 sustenta 2.0/ano; OIBR3 corta de 2.0 para 0.4 depois de 2023.
    divs = (_divs("BBAS3", [(2022, 2.0), (2023, 2.0), (2024, 2.0), (2025, 2.0)])
            + _divs("OIBR3", [(2022, 2.0), (2023, 2.0), (2024, 0.4), (2025, 0.4)]))
    funds = [
        {"ticker": "BBAS3", "data": "2023-01-01", "roe": 0.20, "deb_ebitda": 1.0,
         "lucro_por_acao": 4.0, "preco": 25.0, "perenidade": 0.95},
        # Fundamento FUTURO nao pode vazar para a amostra de 2023.
        {"ticker": "BBAS3", "data": "2025-01-01", "roe": 0.01, "deb_ebitda": 9.0,
         "lucro_por_acao": 0.5, "preco": 5.0, "perenidade": 0.95},
        {"ticker": "OIBR3", "data": "2023-01-01", "roe": 0.02, "deb_ebitda": 6.0,
         "lucro_por_acao": 1.0, "preco": 10.0, "perenidade": 0.60},
    ]
    amostras = build_samples(divs, funds, [date(2023, 12, 31)])
    por_ticker = {a.ticker: a for a in amostras}
    assert por_ticker["BBAS3"].label == 1
    assert por_ticker["OIBR3"].label == 0
    # ROE da feature veio do fundamento de 2023 (0.20/0.30), nao do de 2025.
    assert por_ticker["BBAS3"].features[3] == round(0.20 / 0.30, 4)
    assert por_ticker["BBAS3"].missing == []


def test_sem_janela_futura_descarta():
    divs = _divs("BBAS3", [(2024, 2.0), (2025, 2.0)])
    # Corte no fim dos registros: sem 12m futuros, sem rotulo inventado.
    assert build_samples(divs, [], [date(2025, 12, 31)]) == []


def test_walk_forward_treino_sempre_antes_do_teste():
    divs, funds = [], []
    for i in range(6):
        tk = f"TK{i}3"
        divs += _divs(tk, [(2021, 2.0), (2022, 2.0), (2023, 2.0 if i % 2 else 0.5),
                           (2024, 2.0 if i % 2 else 0.5), (2025, 2.0)])
        funds.append({"ticker": tk, "data": "2021-01-01", "roe": 0.2 if i % 2 else 0.02,
                      "deb_ebitda": 1.0 if i % 2 else 6.0, "lucro_por_acao": 4.0,
                      "preco": 25.0, "perenidade": 0.9})
    amostras = build_samples(divs, funds,
                             [date(2022, 12, 31), date(2023, 12, 31), date(2024, 12, 31)])
    splits = walk_forward_splits(amostras, n_janelas=2)
    assert splits
    for treino, teste in splits:
        assert max(s.as_of for s in treino) <= min(s.as_of for s in teste)
    resultado = evaluate_walk_forward(amostras, n_janelas=2)
    assert resultado["evaluation_scope"] == "walk_forward_out_of_sample"
    assert "baseline_accuracy" in resultado and "test_accuracy" in resultado


def test_upload_processa_so_arquivo_enviado(tmp_path):
    """Regressao: upload nao pode reprocessar meses antigos do diretorio."""
    from barsi.services.ofx_service import OFXParserService

    def ofx(fitid, data, valor):
        return ("OFXHEADER:100\n<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKTRANLIST>"
                f"<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>{data}<TRNAMT>{valor}"
                f"<FITID>{fitid}<MEMO>Teste {fitid}</STMTTRN>"
                "</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>")

    antigo = tmp_path / "antigo.ofx"
    antigo.write_text(ofx("old1", "20260110", "-50.00"))
    novo = tmp_path / "novo.ofx"
    novo.write_text(ofx("new1", "20261210", "-70.00"))

    resumos = OFXParserService.processar_diretorio_extratos(
        str(tmp_path), apenas_arquivos=[str(novo)])
    assert list(resumos.keys()) == ["2026-12"]


def test_parse_proventos_b3():
    from barsi.training.b3_proventos import parse_proventos_rows, resumo_proventos
    rows = [
        ("Produto", "Pagamento", "Tipo de Evento", "Instituição",
         "Quantidade", "Preço unitário", "Valor líquido"),
        ("MXRF11 - MAXI RENDA FII", "14/12/2026", "Rendimento", "NU", "345", 0.10, 32.77),
        ("PETR4 - PETROBRAS", "23/12/2024", "Dividendo", "NU", "32", 1.55, 49.65),
    ]
    regs = parse_proventos_rows(rows)
    assert [r["ticker"] for r in regs] == ["PETR4", "MXRF11"]  # ordenado por data
    assert regs[0]["data"] == "2024-12-23" and regs[0]["valor_por_cota"] == 1.55
    resumo = resumo_proventos(regs)
    assert resumo["total"] == 82.42 and resumo["por_ano"]["2026"] == 32.77
