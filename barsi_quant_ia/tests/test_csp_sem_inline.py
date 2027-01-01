"""CSP sem unsafe-inline: handlers por delegacao (data-on-* com lista
fechada), estilo estatico em classe atomica e estilo dinamico em
data-estilo aplicado via CSSOM. Regressao da etapa que removeu
script-src-attr/style-src-attr 'unsafe-inline'.
"""
import os
import re

from fastapi.testclient import TestClient

from barsi.api.http import app

API_DIR = os.path.join(
    os.path.dirname(__file__), "..", "src", "barsi", "api")


def _arquivos_tela():
    arquivos = []
    for nome in sorted(os.listdir(os.path.join(API_DIR, "templates"))):
        if nome.endswith(".html"):
            arquivos.append(os.path.join(API_DIR, "templates", nome))
    js_dir = os.path.join(API_DIR, "static", "js")
    for nome in sorted(os.listdir(js_dir)):
        if nome.endswith(".js") and nome != "chart.umd.min.js":
            arquivos.append(os.path.join(js_dir, nome))
    return arquivos


def _ler(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def test_csp_sem_unsafe_inline():
    resp = TestClient(app).get("/login")
    csp = resp.headers.get("Content-Security-Policy", "")
    assert "unsafe-inline" not in csp
    assert "script-src-attr 'none'" in csp
    assert "style-src-attr 'none'" in csp


def test_telas_sem_handler_nem_estilo_inline():
    ofensores = []
    for path in _arquivos_tela():
        for i, linha in enumerate(_ler(path).splitlines(), 1):
            if re.search(r'\bon(click|change|submit|input|keyup|keydown'
                         r'|load|error|mouseover|focus|blur)="', linha):
                ofensores.append(f"{os.path.basename(path)}:{i} handler")
            if ' style="' in linha or " style='" in linha:
                ofensores.append(f"{os.path.basename(path)}:{i} style=")
    assert not ofensores, ofensores


def test_delegacao_cobre_funcoes_usadas_e_so_elas():
    usadas = set()
    for path in _arquivos_tela():
        if path.endswith("delegacao.js"):
            continue
        for nomes in re.findall(
                r'data-on-(?:click|change|submit|input)="([^"]+)"',
                _ler(path)):
            usadas.update(n.strip() for n in nomes.split(","))
    delegacao = _ler(os.path.join(API_DIR, "static", "js", "delegacao.js"))
    bloco = delegacao.split("PERMITIDAS")[1].split("]);")[0]
    permitidas = set(re.findall(r"'([@A-Za-z][\w@-]*)'", bloco))
    assert usadas, "nenhum data-on-* encontrado"
    assert usadas == permitidas, (
        f"sem permissao: {sorted(usadas - permitidas)}; "
        f"permissao sem uso: {sorted(permitidas - usadas)}")


def test_classes_atomicas_usadas_existem_no_css():
    css = _ler(os.path.join(API_DIR, "static", "css", "utilidades.css"))
    definidas = set(re.findall(r"^\.(e\d+)\{", css, re.M))
    usadas = set()
    for path in _arquivos_tela():
        usadas.update(re.findall(r'\b(e\d+)\b', _ler(path)))
    assert usadas <= definidas, sorted(usadas - definidas)


def test_base_carrega_delegacao_e_utilidades():
    base = _ler(os.path.join(API_DIR, "templates", "base.html"))
    assert "/static/js/delegacao.js" in base
    assert "/static/css/utilidades.css" in base
    # utilidades por ultimo: preserva a cascata do antigo inline
    assert base.index("utilidades.css") > base.index("analytics.css")


def test_relatorio_fechamento_sem_estilo_inline():
    servico = _ler(os.path.join(
        API_DIR, "..", "services", "monthly_closing_service.py"))
    assert 'style="' not in servico
    assert '<style nonce="{{{{CSP_NONCE}}}}">' in servico
