"""Configura e inicia o serviço systemd barsi-api.service na TV Box via SSH seguro."""
import os
import sys
from scp import SCPClient

sys.path.insert(0, os.path.dirname(__file__))
from _ssh_helper import connect_tvbox_ssh, load_tvbox_env, run_remote_command  # noqa: E402


def main():
    tv_ip, tv_user, tv_home, tv_key, tv_pass = load_tvbox_env()

    service_content = f"""[Unit]
Description=API HTTP Telemetria Barsi Quant IA
After=network.target

[Service]
Type=simple
User={tv_user}
WorkingDirectory={tv_home}
ExecStart={tv_home}/.venv/bin/python -m barsi api
Restart=always
RestartSec=5
MemoryHigh=300M
MemoryMax=400M

[Install]
WantedBy=multi-user.target
"""

    ssh = connect_tvbox_ssh(tv_ip, tv_user, tv_key=tv_key, tv_pass=tv_pass, timeout=6)
    try:
        with SCPClient(ssh.get_transport()) as scp:
            scp.put("barsi_quant_ia/src/barsi/api/http.py", f"{tv_home}/src/barsi/api/http.py")
            scp.put("barsi_quant_ia/src/barsi/domain/quant_ai.py", f"{tv_home}/src/barsi/domain/quant_ai.py")

        run_remote_command(
            ssh,
            "tee /etc/systemd/system/barsi-api.service > /dev/null",
            sudo=True,
            sudo_pass=tv_pass,
            stdin_payload=service_content,
        )
        run_remote_command(ssh, "systemctl daemon-reload", sudo=True, sudo_pass=tv_pass)
        run_remote_command(ssh, "systemctl enable --now barsi-api.service", sudo=True, sudo_pass=tv_pass)
        _, out, _ = run_remote_command(ssh, "systemctl status barsi-api.service --no-pager", sudo=True, sudo_pass=tv_pass)
        print("STATUS DO SERVIÇO WEB NA TV BOX:")
        print(out)
    finally:
        ssh.close()


if __name__ == "__main__":
    main()
