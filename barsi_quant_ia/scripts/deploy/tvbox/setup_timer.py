"""Configura o Systemd Timer na TV Box via SSH seguro (sem senha em linha de comando)."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _ssh_helper import connect_tvbox_ssh, load_tvbox_env, run_remote_command  # noqa: E402


def main():
    tv_ip, tv_user, tv_home, tv_key, tv_pass = load_tvbox_env()

    service_content = f"""[Unit]
Description=Execucao Barsi Sync Worker
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User={tv_user}
WorkingDirectory={tv_home}
ExecStart={tv_home}/.venv/bin/python -m barsi run
StandardOutput=journal
StandardError=journal
"""

    timer_content = """[Unit]
Description=Timer para Execucao Barsi em Horario de Pregao (09h as 18h)

[Timer]
OnCalendar=Mon..Fri *-*-* 09,10,11,12,13,14,15,16,17,18:00:00
Persistent=true
RandomizedDelaySec=30

[Install]
WantedBy=timers.target
"""

    ssh = connect_tvbox_ssh(tv_ip, tv_user, tv_key=tv_key, tv_pass=tv_pass, timeout=6)
    try:
        run_remote_command(
            ssh,
            "tee /etc/systemd/system/barsi-sync.service > /dev/null",
            sudo=True,
            sudo_pass=tv_pass,
            stdin_payload=service_content,
        )
        run_remote_command(
            ssh,
            "tee /etc/systemd/system/barsi-sync.timer > /dev/null",
            sudo=True,
            sudo_pass=tv_pass,
            stdin_payload=timer_content,
        )
        run_remote_command(ssh, "systemctl daemon-reload", sudo=True, sudo_pass=tv_pass)
        run_remote_command(ssh, "systemctl enable --now barsi-sync.timer", sudo=True, sudo_pass=tv_pass)
        _, out, _ = run_remote_command(ssh, "systemctl list-timers barsi-sync.timer", sudo=True, sudo_pass=tv_pass)
        print("STATUS SYSTEMD TIMER:")
        print(out)
    finally:
        ssh.close()


if __name__ == "__main__":
    main()
