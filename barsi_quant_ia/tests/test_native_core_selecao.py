"""Selecao da lib nativa: a completa (Rust) vence a parcial (C).

Regressao do item 6.3: com as duas libs no disco, o loader antigo
parava na primeira carregavel (a C, sem simbolos quant) e Monte Carlo
e fronteira caiam em Python puro em silencio.
"""
import os

from barsi.domain import native_core


class _LibParcial:
    barsi_mlp_forward = object()


class _LibCompleta:
    barsi_mlp_forward = object()
    barsi_monte_carlo = object()
    barsi_fronteira_eficiente = object()


def _arquivos(tmp_path, nomes):
    caminhos = []
    for nome in nomes:
        caminho = tmp_path / nome
        caminho.write_bytes(b"fake")
        caminhos.append(str(caminho))
    return caminhos


def test_prefere_lib_com_simbolos_quant(tmp_path, monkeypatch):
    parcial, completa = _arquivos(tmp_path, ["parcial.so", "completa.so"])
    fakes = {parcial: _LibParcial(), completa: _LibCompleta()}
    monkeypatch.setattr(native_core.ctypes, "CDLL", lambda p: fakes[p])
    lib, caminho = native_core._selecionar_lib([parcial, completa])
    assert caminho == completa
    assert native_core._tem_quant(lib)


def test_sem_lib_completa_vale_a_primeira(tmp_path, monkeypatch):
    parcial, outra = _arquivos(tmp_path, ["a.so", "b.so"])
    fakes = {parcial: _LibParcial(), outra: _LibParcial()}
    monkeypatch.setattr(native_core.ctypes, "CDLL", lambda p: fakes[p])
    lib, caminho = native_core._selecionar_lib([parcial, outra])
    assert caminho == parcial
    assert not native_core._tem_quant(lib)


def test_caminho_explicito_e_respeitado(tmp_path, monkeypatch):
    parcial, completa = _arquivos(tmp_path, ["parcial.so", "completa.so"])
    fakes = {parcial: _LibParcial(), completa: _LibCompleta()}
    monkeypatch.setattr(native_core.ctypes, "CDLL", lambda p: fakes[p])
    lib, caminho = native_core._selecionar_lib(
        [parcial, completa], explicito=True)
    assert caminho == parcial


def test_inexistente_e_ilegivel_sao_pulados(tmp_path, monkeypatch):
    completa, = _arquivos(tmp_path, ["completa.so"])
    ilegivel, = _arquivos(tmp_path, ["ilegivel.so"])

    def cdll(p):
        if p == ilegivel:
            raise OSError("formato invalido")
        return _LibCompleta()

    monkeypatch.setattr(native_core.ctypes, "CDLL", cdll)
    lib, caminho = native_core._selecionar_lib(
        [str(tmp_path / "nao-existe.so"), ilegivel, completa])
    assert caminho == completa
    assert native_core._selecionar_lib([]) == (None, None)


def test_motor_ativo_desligado(monkeypatch):
    monkeypatch.setenv("BARSI_NATIVE", "0")
    monkeypatch.setattr(native_core, "_tried", False)
    monkeypatch.setattr(native_core, "_lib", None)
    assert native_core.motor_ativo() == {
        "nativo": False, "quant_nativo": False, "lib": None}
    assert os.environ.get("BARSI_NATIVE") == "0"
