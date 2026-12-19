"""ITR trimestral da CVM: anualizacao, point-in-time e reapresentacao."""
import io
import zipfile

from barsi.training import cvm_fundamentos as cvm


def _w(z, nome, texto):
    z.writestr(nome, texto.encode("latin-1"))  # CVM publica em latin-1


def _zip_fake() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        _w(z, "itr_cia_aberta_2024.csv",
                   "DENOM_CIA;DT_REFER;VERSAO;DT_RECEB\n"
                   "BCO BRASIL S.A.;2024-03-31;1;2024-05-08\n"
                   "BCO BRASIL S.A.;2024-06-30;1;2024-08-07\n"
                   "BCO BRASIL S.A.;2024-06-30;2;2024-09-01\n")
        _w(z, "itr_cia_aberta_DRE_con_2024.csv",
                   "DENOM_CIA;DT_REFER;VERSAO;ORDEM_EXERC;DT_INI_EXERC;"
                   "CD_CONTA;VL_CONTA;ESCALA_MOEDA\n"
                   # 1T: lucro acumulado 100 (mil) -> anualizado 400 mil
                   "BCO BRASIL S.A.;2024-03-31;1;ÚLTIMO;2024-01-01;3.11;100;MIL\n"
                   # trimestre isolado nao entra (DT_INI != 01/01)
                   "BCO BRASIL S.A.;2024-06-30;2;ÚLTIMO;2024-04-01;3.11;999;MIL\n"
                   # reapresentacao v2 do 1S: acumulado 300 -> anualizado 600
                   "BCO BRASIL S.A.;2024-06-30;2;ÚLTIMO;2024-01-01;3.11;300;MIL\n"
                   "BCO BRASIL S.A.;2024-06-30;1;ÚLTIMO;2024-01-01;3.11;250;MIL\n")
        _w(z, "itr_cia_aberta_BPP_con_2024.csv",
                   "DENOM_CIA;DT_REFER;VERSAO;ORDEM_EXERC;DS_CONTA;"
                   "VL_CONTA;ESCALA_MOEDA\n"
                   "BCO BRASIL S.A.;2024-03-31;1;ÚLTIMO;"
                   "Patrimônio Líquido Consolidado;2000;MIL\n"
                   "BCO BRASIL S.A.;2024-06-30;2;ÚLTIMO;"
                   "Patrimônio Líquido Consolidado;2000;MIL\n")
        _w(z, "itr_cia_aberta_composicao_capital_2024.csv",
                   "DENOM_CIA;DT_REFER;VERSAO;QT_ACAO_TOTAL_CAP_INTEGR;"
                   "QT_ACAO_TOTAL_TESOURO\n"
                   "BCO BRASIL S.A.;2024-03-31;1;1000;0\n"
                   "BCO BRASIL S.A.;2024-06-30;2;1000;0\n")
    return buf.getvalue()


def test_itr_anualiza_e_respeita_reapresentacao(monkeypatch):
    class _Resp:
        def read(self):
            return _zip_fake()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(cvm.urllib.request, "urlopen",
                        lambda req, timeout=0: _Resp())
    regs = cvm.fundamentos_itr_ano(2024)
    assert len(regs) == 2
    q1, q2 = regs
    assert q1["data"] == "2024-05-08"
    assert abs(q1["roe"] - 0.20) < 1e-9          # 400 mil / 2.000 mil
    assert abs(q1["lucro_por_acao"] - 400.0) < 1e-9
    # v2 vale, mas so a partir do DT_RECEB dela (sem vazamento retroativo)
    assert q2["data"] == "2024-09-01"
    assert abs(q2["roe"] - 0.30) < 1e-9          # 600 mil / 2.000 mil
    assert q1["fonte"] == q2["fonte"] == "cvm_itr"
