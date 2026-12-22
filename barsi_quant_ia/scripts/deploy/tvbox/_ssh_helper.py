"""Utilitário compartilhado de conexão SSH segura para scripts operacionais da TV Box.

Elimina uso de `AutoAddPolicy` e evita exposição de senhas em linha de comando (`echo pass | sudo -S`).
Prioriza autenticação por chave SSH (`BARSI_TVBOX_SSH_KEY_PATH` / `BARSI_TVBOX_SSH_KEY`)
e execução `sudo -n` (NOPASSWD no sudoers), com fallback seguro via `stdin` (`get_pty=False`).
"""
from __future__ import annotations

import getpass
import os
from typing import Optional, Tuple

import paramiko


def load_tvbox_env() -> Tuple[str, str, str, str, str]:
    """Carrega e valida parâmetros de conexão da TV Box a partir do ambiente."""
    tv_ip = os.getenv("BARSI_TVBOX_IP", "").strip()
    tv_user = os.getenv("BARSI_TVBOX_USER", "").strip()
    tv_home = os.getenv("BARSI_TVBOX_HOME", "").strip() or (
        f"/home/{tv_user}/barsi_quant_ia" if tv_user else "/opt/barsi_quant_ia"
    )
    if not tv_ip or not tv_user:
        print("[!] Configure BARSI_TVBOX_IP e BARSI_TVBOX_USER no .env")
        raise SystemExit(1)

    tv_key = (
        os.getenv("BARSI_TVBOX_SSH_KEY_PATH", "").strip()
        or os.getenv("BARSI_TVBOX_SSH_KEY", "").strip()
    )
    tv_pass = os.getenv("BARSI_TVBOX_PASS", "")
    if not tv_key and not tv_pass:
        tv_pass = getpass.getpass(f"Senha SSH para {tv_user}@{tv_ip}: ")
    return tv_ip, tv_user, tv_home, tv_key, tv_pass


def connect_tvbox_ssh(
    tv_ip: str,
    tv_user: str,
    tv_key: str = "",
    tv_pass: str = "",
    timeout: int = 10,
) -> paramiko.SSHClient:
    """Abre sessão SSH validando known_hosts (RejectPolicy por padrão)."""
    ssh = paramiko.SSHClient()
    ssh.load_system_host_keys()
    known_hosts = (
        os.getenv("BARSI_TVBOX_KNOWN_HOSTS", "").strip()
        or os.path.expanduser("~/.ssh/known_hosts")
    )
    if known_hosts and os.path.exists(known_hosts):
        ssh.load_host_keys(known_hosts)

    strict = os.getenv("BARSI_TVBOX_STRICT_HOST_KEY", "true").lower() in ("true", "1", "yes")
    ssh.set_missing_host_key_policy(
        paramiko.RejectPolicy() if strict else paramiko.WarningPolicy()
    )

    kwargs = {
        "username": tv_user,
        "timeout": timeout,
        "allow_agent": False,
        "look_for_keys": False,
    }
    if tv_key:
        kwargs["key_filename"] = tv_key
    if tv_pass:
        kwargs["password"] = tv_pass

    ssh.connect(tv_ip, **kwargs)
    return ssh


def run_remote_command(
    ssh: paramiko.SSHClient,
    cmd: str,
    sudo: bool = False,
    sudo_pass: str = "",
    stdin_payload: Optional[str] = None,
) -> Tuple[int, str, str]:
    """Executa comando remoto sem expor senha em `ps aux` ou histórico de shell."""
    if not sudo:
        stdin, stdout, stderr = ssh.exec_command(cmd, get_pty=False)
        if stdin_payload is not None:
            stdin.write(stdin_payload)
            stdin.flush()
            stdin.channel.shutdown_write()
        code = stdout.channel.recv_exit_status()
        return (
            code,
            stdout.read().decode("utf-8", errors="replace").strip(),
            stderr.read().decode("utf-8", errors="replace").strip(),
        )

    # 1. Tenta sudo não-interativo (NOPASSWD configurado no /etc/sudoers.d/)
    stdin_n, stdout_n, stderr_n = ssh.exec_command(f"sudo -n {cmd}", get_pty=False)
    if stdin_payload is not None:
        stdin_n.write(stdin_payload)
        stdin_n.flush()
        stdin_n.channel.shutdown_write()
    code_n = stdout_n.channel.recv_exit_status()
    if code_n == 0:
        return (
            code_n,
            stdout_n.read().decode("utf-8", errors="replace").strip(),
            stderr_n.read().decode("utf-8", errors="replace").strip(),
        )

    if not sudo_pass:
        return (
            code_n,
            stdout_n.read().decode("utf-8", errors="replace").strip(),
            stderr_n.read().decode("utf-8", errors="replace").strip()
            or "Permissão sudo NOPASSWD ausente e BARSI_TVBOX_PASS não informada.",
        )

    # 2. Fallback via stdin direto (sem echo em linha de comando e sem PTY)
    stdin_s, stdout_s, stderr_s = ssh.exec_command(f"sudo -S -p '' {cmd}", get_pty=False)
    stdin_s.write(f"{sudo_pass}\n")
    if stdin_payload is not None:
        stdin_s.write(stdin_payload)
    stdin_s.flush()
    stdin_s.channel.shutdown_write()
    code_s = stdout_s.channel.recv_exit_status()
    return (
        code_s,
        stdout_s.read().decode("utf-8", errors="replace").strip(),
        stderr_s.read().decode("utf-8", errors="replace").strip(),
    )
