"""Script de deploy automatizado para TV Box via SSH/SCP seguro."""
import os
import shlex
import sys
from scp import SCPClient

sys.path.insert(0, os.path.dirname(__file__))
from _ssh_helper import connect_tvbox_ssh, load_tvbox_env, run_remote_command  # noqa: E402

LOCAL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))


def main():
    tv_ip, tv_user, remote_dir, tv_key, tv_pass = load_tvbox_env()
    q_remote = shlex.quote(remote_dir)

    print(f"[*] Conectando via SSH a {tv_user}@{tv_ip}...")
    ssh = connect_tvbox_ssh(tv_ip, tv_user, tv_key=tv_key, tv_pass=tv_pass, timeout=10)
    try:
        print("[+] Conectado com sucesso!")

        _, out, _ = run_remote_command(ssh, "free -m | grep Mem")
        print(f"[i] Memoria na TV Box: {out}")

        run_remote_command(
            ssh,
            f"mkdir -p {q_remote}/src {q_remote}/memory {q_remote}/cache {q_remote}/scripts",
        )

        print(f"[*] Sincronizando arquivos de {LOCAL_DIR} para a TV Box...")
        with SCPClient(ssh.get_transport()) as scp:
            for f in ["pyproject.toml", "README.md", ".env.example", "Makefile", "carteira_barsi_quant_ia.xlsx"]:
                local_path = os.path.join(LOCAL_DIR, f)
                if os.path.exists(local_path):
                    scp.put(local_path, f"{remote_dir}/{f}")

            scp.put(os.path.join(LOCAL_DIR, "src"), remote_dir, recursive=True)
            scp.put(os.path.join(LOCAL_DIR, "scripts"), remote_dir, recursive=True)

        print("[+] Arquivos transferidos com sucesso!")

        run_remote_command(ssh, f"test -f {q_remote}/.env || cp {q_remote}/.env.example {q_remote}/.env")

        print("[*] Configurando Python Virtualenv na TV Box...")
        run_remote_command(ssh, f"python3 -m venv {q_remote}/.venv")

        print("[*] Instalando dependências...")
        run_remote_command(ssh, f"{q_remote}/.venv/bin/pip install --upgrade pip")
        status, _, _ = run_remote_command(ssh, f"{q_remote}/.venv/bin/pip install -e {q_remote}")
        print(f"[+] Dependencias instaladas (status: {status})")

        print("[*] Executando teste do pipeline na TV Box...")
        status, out, err = run_remote_command(ssh, f"{q_remote}/.venv/bin/python -m barsi run --dry-run")
        print("\n--- RESULTADO NA TV BOX ---")
        print(out)
        if err:
            print("Avisos/Stderr:", err)
        print("---------------------------")
        print("[OK] Deploy e validacao concluidos na TV Box!")
    finally:
        ssh.close()


if __name__ == "__main__":
    main()
