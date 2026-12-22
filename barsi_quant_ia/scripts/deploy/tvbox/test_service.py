"""Testa a execução do serviço systemd e lê o journalctl sem expor credenciais."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from _ssh_helper import connect_tvbox_ssh, load_tvbox_env, run_remote_command  # noqa: E402


def main():
    tv_ip, tv_user, _, tv_key, tv_pass = load_tvbox_env()

    ssh = connect_tvbox_ssh(tv_ip, tv_user, tv_key=tv_key, tv_pass=tv_pass, timeout=6)
    try:
        print("[*] Disparando barsi-sync.service...")
        run_remote_command(ssh, "systemctl start barsi-sync.service", sudo=True, sudo_pass=tv_pass)

        print("[*] Aguardando conclusao do ciclo...")
        time.sleep(12)

        _, out, _ = run_remote_command(
            ssh,
            "journalctl -u barsi-sync.service -n 25 --no-pager",
            sudo=True,
            sudo_pass=tv_pass,
        )
        print("\n--- JOURNALCTL DA TV BOX ---")
        print(out)
        print("----------------------------")
    finally:
        ssh.close()


if __name__ == "__main__":
    main()
