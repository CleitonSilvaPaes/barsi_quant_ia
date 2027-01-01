"""Estado do CI de um commit, sem login e sem token (roadmap 2027, item 1.2).

O repositorio e publico, entao a API publica do GitHub Actions responde
sem autenticacao: GET /repos/{dono}/{repo}/actions/runs?head_sha={sha}.
Era a rota que faltava nas sessoes em que o conector nao expoe Actions e
a pagina publica nao mostrava o status da run.

Uso:
    python tools/ci_status.py [sha] [--esperar SEGUNDOS]

Sem sha, usa o HEAD local. Dono/repo saem do remote `origin` (nada de
identificador fixo no codigo). --esperar repete a consulta ate a run
concluir ou o prazo acabar, para conferir logo depois do push.

Saida: uma linha por workflow do commit (nome, numero, estado,
conclusao). Codigo de saida 0 = tudo concluido com sucesso; 1 = alguma
run concluiu sem sucesso; 2 = sem run, prazo esgotado ou erro de rede
(inclui o limite de 60 consultas/hora da API sem autenticacao).
"""
import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "https://api.github.com"


def dono_repo_do_remote(url):
    """Extrai (dono, repo) de uma URL de remote https ou ssh."""
    limpa = url.strip().removesuffix(".git")
    for separador in ("github.com/", "github.com:"):
        if separador in limpa:
            partes = limpa.split(separador, 1)[1].split("/")
            if len(partes) >= 2 and partes[0] and partes[1]:
                return partes[0], partes[1]
    return None


def _git(*args):
    return subprocess.run(["git", *args], capture_output=True,
                          text=True, check=True).stdout.strip()


def consultar(dono, repo, sha, abrir=urllib.request.urlopen):
    """Runs do commit pela API publica; lista vazia se nao houver run."""
    url = f"{API}/repos/{dono}/{repo}/actions/runs?head_sha={sha}&per_page=20"
    pedido = urllib.request.Request(
        url, headers={"Accept": "application/vnd.github+json",
                      "User-Agent": "ci-status"})
    with abrir(pedido, timeout=20) as resposta:
        dados = json.load(resposta)
    return dados.get("workflow_runs", [])


def resumir(runs):
    """(linhas, codigo): 0 sucesso, 1 falha concluida, 2 pendente/sem run."""
    if not runs:
        return ["sem run para este commit (ainda nao disparou ou nao e da dev)"], 2
    linhas = []
    codigo = 0
    for run in runs:
        estado = run.get("status", "?")
        conclusao = run.get("conclusion") or "-"
        linhas.append(
            f"{run.get('name', '?')} #{run.get('run_number', '?')}: "
            f"{estado}/{conclusao} em {run.get('head_branch', '?')}")
        if estado != "completed":
            codigo = max(codigo, 2)
        elif conclusao != "success":
            codigo = max(codigo, 1)
    return linhas, codigo


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sha", nargs="?", help="commit (padrao: HEAD local)")
    parser.add_argument("--esperar", type=int, default=0, metavar="SEGUNDOS",
                        help="aguarda a run concluir ate este prazo")
    args = parser.parse_args(argv)

    try:
        sha = args.sha or _git("rev-parse", "HEAD")
        if len(sha) < 40:
            sha = _git("rev-parse", sha)
        dono_repo = dono_repo_do_remote(_git("remote", "get-url", "origin"))
    except subprocess.CalledProcessError as erro:
        print(f"git falhou: {erro}", file=sys.stderr)
        return 2
    if not dono_repo:
        print("remote origin nao e do GitHub; rota nao se aplica",
              file=sys.stderr)
        return 2
    dono, repo = dono_repo

    limite = time.monotonic() + args.esperar
    while True:
        try:
            runs = consultar(dono, repo, sha)
        except urllib.error.HTTPError as erro:
            detalhe = ("limite da API sem autenticacao (60/hora); "
                       "tente mais tarde" if erro.code == 403
                       else f"HTTP {erro.code}")
            print(f"consulta falhou: {detalhe}", file=sys.stderr)
            return 2
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as erro:
            print(f"consulta falhou: {erro}", file=sys.stderr)
            return 2
        linhas, codigo = resumir(runs)
        if codigo != 2 or time.monotonic() >= limite:
            print(f"commit {sha[:7]}")
            for linha in linhas:
                print(f"  {linha}")
            return codigo
        time.sleep(15)


if __name__ == "__main__":
    raise SystemExit(main())
