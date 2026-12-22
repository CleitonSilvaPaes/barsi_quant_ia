"""Sincroniza credentials.json e gspread_adapter para a TV Box via SSH seguro."""
import os
import shlex
import sys
from scp import SCPClient

sys.path.insert(0, os.path.dirname(__file__))
from _ssh_helper import connect_tvbox_ssh, load_tvbox_env, run_remote_command  # noqa: E402


def main():
    tv_ip, tv_user, tv_home, tv_key, tv_pass = load_tvbox_env()
    q_env = shlex.quote(f"{tv_home}/.env")

    ssh = connect_tvbox_ssh(tv_ip, tv_user, tv_key=tv_key, tv_pass=tv_pass, timeout=6)
    try:
        with SCPClient(ssh.get_transport()) as scp:
            scp.put("barsi_quant_ia/credentials.json", f"{tv_home}/credentials.json")
            scp.put(
                "barsi_quant_ia/src/barsi/adapters/sheets/gspread_adapter.py",
                f"{tv_home}/src/barsi/adapters/sheets/gspread_adapter.py",
            )

        cmd = f"sed -i 's/BARSI_SHEETS_PROVIDER=.*/BARSI_SHEETS_PROVIDER=gspread/' {q_env} && grep BARSI_SHEETS {q_env}"
        _, out, _ = run_remote_command(ssh, cmd)
        print("TV BOX ENV:")
        print(out)
        print("[OK] Sincronizado para a TV Box com sucesso!")
    finally:
        ssh.close()


if __name__ == "__main__":
    main()
