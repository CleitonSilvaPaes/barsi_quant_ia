"""Rota legivel de CI (tools/ci_status.py): API publica, sem login."""
import importlib.util
import io
import json
import os

_CAMINHO = os.path.join(os.path.dirname(__file__), "..", "..",
                        "tools", "ci_status.py")
_spec = importlib.util.spec_from_file_location("ci_status", _CAMINHO)
ci_status = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_status)


def _run(status="completed", conclusion="success", numero=149):
    return {"name": "CI", "run_number": numero, "status": status,
            "conclusion": conclusion, "head_branch": "dev"}


def test_dono_repo_do_remote_https_e_ssh():
    assert ci_status.dono_repo_do_remote(
        "https://github.com/dono/repo.git") == ("dono", "repo")
    assert ci_status.dono_repo_do_remote(
        "git@github.com:dono/repo.git") == ("dono", "repo")
    assert ci_status.dono_repo_do_remote(
        "https://example.com/dono/repo") is None


def test_resumir_sucesso_falha_pendente_e_sem_run():
    linhas, codigo = ci_status.resumir([_run()])
    assert codigo == 0 and "#149" in linhas[0]
    assert ci_status.resumir([_run(conclusion="failure")])[1] == 1
    assert ci_status.resumir(
        [_run(status="in_progress", conclusion=None)])[1] == 2
    assert ci_status.resumir([])[1] == 2


def test_consultar_monta_url_por_commit_sem_autenticacao():
    capturado = {}

    def abrir(pedido, timeout):
        capturado["url"] = pedido.full_url
        capturado["auth"] = pedido.get_header("Authorization")
        corpo = json.dumps({"workflow_runs": [_run()]}).encode()
        return io.BytesIO(corpo)

    runs = ci_status.consultar("dono", "repo", "abc123", abrir=abrir)
    assert "head_sha=abc123" in capturado["url"]
    assert capturado["auth"] is None
    assert runs[0]["conclusion"] == "success"
