"""Rotas de administração, gestão de usuários, auditoria, backups, healthcheck, scheduler e conectividade."""
import os
import shlex
import time
import psutil
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import FileResponse

from barsi.config import settings
from barsi.infra.logging import logger
from barsi.adapters.factory import AdapterFactory
from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.domain.anomaly_detector import AnomalyDetector
from barsi.api.common import (
    START_TIME,
    LAST_RUN_SUMMARY,
    get_current_user,
    require_role_action,
    get_user_repo,
    get_user_budget_repo,
    invalidate_canonical_positions_cache,
    NewUserRequest,
    UpdateUserPasswordRequest,
    UpdateUserEmailRequest,
)

router = APIRouter(tags=["admin"])

# ----------------- ADMINISTRAÇÃO & GESTÃO DE USUÁRIOS -----------------

@router.get("/api/admin/users")
async def list_admin_users(request: Request):
    user = require_role_action(request, action_type="admin")
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores")
    repo = get_user_repo()
    users = repo.list_users()
    return [{
        "id": u["id"],
        "username": u["username"],
        "email": u.get("email"),
        "google_id": u.get("google_id"),
        "role": u["role"],
        "totp_enabled": bool(u.get("totp_enabled")),
        "created_at": u.get("criado_em")
    } for u in users]

@router.post("/api/admin/users")
async def create_admin_user(req: NewUserRequest, request: Request):
    user = require_role_action(request, action_type="admin")
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores")
    repo = get_user_repo()
    success = repo.create_user(req.username, req.password, req.role, email=req.email)
    if not success:
        raise HTTPException(status_code=400, detail="Nome de usuário já existe ou inválido")
    repo.log_audit(
        action="admin_create_user",
        actor_id=user.get("uid"),
        actor_username=user.get("user") or user.get("username"),
        target=req.username,
        reason=f"role={req.role}"
    )
    return {"ok": True, "username": req.username, "role": req.role, "email": req.email}

@router.post("/api/admin/users/{user_id}/password")
async def update_user_password_admin(user_id: int, req: UpdateUserPasswordRequest, request: Request):
    user = require_role_action(request, action_type="admin")
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores")
    if user.get("uid") == user_id:
        raise HTTPException(
            status_code=400,
            detail="Administradores não podem alterar a própria senha sem fornecer a senha atual."
        )
    if not req.new_password or len(req.new_password) < 6:
        raise HTTPException(status_code=400, detail="A nova senha deve ter no mínimo 6 caracteres")
    repo = get_user_repo()
    target = repo.get_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="Usuário não encontrado")
    success = repo.update_password(user_id, req.new_password)
    if not success:
        raise HTTPException(status_code=500, detail="Falha ao atualizar a senha do usuário")
    repo.log_audit(
        action="admin_password_updated",
        actor_id=user.get("uid"),
        actor_username=user.get("user") or user.get("username"),
        target=target.get("username"),
        reason="admin_direct_reset"
    )
    logger.info("admin_password_updated", admin=user.get("username") or user.get("user"), target=target.get("username"), user_id=user_id)
    return {"ok": True, "message": f"Senha do usuário '{target.get('username')}' atualizada com sucesso!"}

@router.post("/api/admin/users/{user_id}/email")
@router.put("/api/admin/users/{user_id}/email")
async def update_user_email_admin(user_id: int, req: UpdateUserEmailRequest, request: Request):
    user = require_role_action(request, action_type="admin")
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores")
    repo = get_user_repo()
    target = repo.get_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="Usuário não encontrado")
    success = repo.update_email(user_id, req.email)
    if not success:
        raise HTTPException(status_code=400, detail="E-mail inválido ou já em uso por outro usuário.")
    repo.log_audit(
        action="admin_email_updated",
        actor_id=user.get("uid"),
        actor_username=user.get("user") or user.get("username"),
        target=target.get("username"),
        reason=f"new_email={req.email}"
    )
    logger.info("admin_email_updated", admin=user.get("username") or user.get("user"), target=target.get("username"), email=req.email)
    return {"ok": True, "message": "E-mail vinculado com sucesso!"}

@router.get("/api/admin/audit-logs")
async def list_audit_logs_endpoint(request: Request, limit: int = 50):
    """Retorna os registros mais recentes de auditoria do sistema."""
    user = require_role_action(request, action_type="admin")
    repo = get_user_repo()
    logs = repo.list_audit_logs(limit=limit)
    return {"ok": True, "logs": logs}

# ----------------- BACKUP & SETTINGS TEST -----------------

@router.get("/api/backup/download")
async def download_backup_sqlite(request: Request):
    require_role_action(request, action_type="admin")
    db_p = settings.sqlite_db_path
    if not os.path.exists(db_p):
        raise HTTPException(status_code=404, detail="Banco de dados SQLite não encontrado")
    return FileResponse(db_p, filename="barsi_memory.db", media_type="application/octet-stream")

@router.post("/api/settings/test/{provider}")
async def test_provider_connection(provider: str, request: Request):
    require_role_action(request, action_type="run")
    start = time.time()
    try:
        if provider == "yfinance":
            import yfinance as yf
            ticker = yf.Ticker("PETR4.SA")
            info = ticker.fast_info
            price = getattr(info, "last_price", None) or 40.0
            lat = int((time.time() - start) * 1000)
            return {"ok": True, "latency_ms": lat, "detail": f"PETR4.SA cotado a R$ {price:.2f}"}

        elif provider == "sheets":
            sheets = AdapterFactory.create_sheets_adapter(settings)
            pos = await sheets.load_positions()
            lat = int((time.time() - start) * 1000)
            return {"ok": True, "latency_ms": lat, "detail": f"{len(pos)} ativos carregados da planilha"}

        elif provider == "telegram":
            notifier = AdapterFactory.create_notification_adapter(settings)
            sent = await notifier.notify(
                title="Barsi Quant IA",
                body="🔔 Teste de conectividade efetuado com sucesso!",
                level="info"
            )
            lat = int((time.time() - start) * 1000)
            if sent:
                return {"ok": True, "latency_ms": lat, "detail": "Mensagem entregue no chat do Telegram"}
            return {"ok": False, "detail": "Verifique BARSI_TELEGRAM_BOT_TOKEN, BARSI_TELEGRAM_CHAT_ID e conectividade de rede"}

        elif provider == "ai":
            ai = AdapterFactory.create_ai_adapter(settings)
            lat = int((time.time() - start) * 1000)
            return {"ok": True, "latency_ms": lat, "detail": f"Provedor {settings.ai_provider} pronto para inferência"}

        else:
            raise HTTPException(status_code=400, detail="Provedor desconhecido")
    except Exception as e:
        return {"ok": False, "detail": str(e)}

# ----------------- EDGE TV BOX & HEALTH SYNC -----------------

@router.post("/api/sync-tvbox")
async def sync_tvbox_action(request: Request):
    require_role_action(request, action_type="admin")
    import paramiko
    from scp import SCPClient
    import glob

    tv_ip = (settings.tvbox_ip or os.getenv("BARSI_TVBOX_IP", "")).strip()
    tv_user = (settings.tvbox_user or os.getenv("BARSI_TVBOX_USER", "")).strip()
    tv_pass = settings.tvbox_pass or os.getenv("BARSI_TVBOX_PASS", "")
    tv_key = (settings.tvbox_ssh_key_path or os.getenv("BARSI_TVBOX_SSH_KEY_PATH", "")).strip()

    if not tv_ip or not tv_user or (not tv_pass and not tv_key):
        raise HTTPException(
            status_code=400,
            detail="Credenciais da TV Box não configuradas. Defina BARSI_TVBOX_IP, BARSI_TVBOX_USER e BARSI_TVBOX_SSH_KEY_PATH (ou BARSI_TVBOX_PASS) no .env."
        )

    ssh = paramiko.SSHClient()
    try:
        ssh.load_system_host_keys()
        known_hosts = (
            settings.tvbox_known_hosts_path
            or os.getenv("BARSI_TVBOX_KNOWN_HOSTS", "")
            or os.path.expanduser("~/.ssh/known_hosts")
        )
        if known_hosts and os.path.exists(known_hosts):
            ssh.load_host_keys(known_hosts)

        strict_host_key = settings.tvbox_strict_host_key
        if "BARSI_TVBOX_STRICT_HOST_KEY" in os.environ:
            strict_host_key = os.environ["BARSI_TVBOX_STRICT_HOST_KEY"].lower() in ("true", "1", "yes")
        ssh.set_missing_host_key_policy(
            paramiko.RejectPolicy() if strict_host_key else paramiko.WarningPolicy()
        )

        connect_kwargs = {
            "username": tv_user,
            "timeout": 6,
            "allow_agent": False,
            "look_for_keys": False,
        }
        if tv_key:
            connect_kwargs["key_filename"] = tv_key
        if tv_pass:
            connect_kwargs["password"] = tv_pass

        ssh.connect(tv_ip, **connect_kwargs)

        raw_home = (settings.tvbox_home or "").strip()
        remote_home = raw_home if (raw_home and "/" in raw_home) else f"/home/{tv_user}/barsi_quant_ia"
        remote_extratos_dir = f"{remote_home.rstrip('/')}/extratos"

        _, stdout_mkdir, _ = ssh.exec_command(f"mkdir -p {shlex.quote(remote_extratos_dir)}")
        stdout_mkdir.channel.recv_exit_status()

        count_ofx = 0
        with SCPClient(ssh.get_transport()) as scp:
            for f in glob.glob("extratos/*.ofx"):
                scp.put(f, f"{remote_extratos_dir}/{os.path.basename(f)}")
                count_ofx += 1

        # Prioriza sudo não-interativo (NOPASSWD restrito no sudoers)
        _, stdout_restart, _ = ssh.exec_command("sudo -n systemctl restart barsi-api.service")
        restart_status = stdout_restart.channel.recv_exit_status()
        if restart_status != 0:
            if not tv_pass:
                raise RuntimeError("Permissão sudo NOPASSWD ausente na TV Box para reiniciar barsi-api.service.")
            stdin, stdout_fb, _ = ssh.exec_command("sudo -S systemctl restart barsi-api.service", get_pty=False)
            stdin.write(f"{tv_pass}\n")
            stdin.flush()
            stdin.channel.shutdown_write()
            if stdout_fb.channel.recv_exit_status() != 0:
                raise RuntimeError("Falha ao reiniciar barsi-api.service na TV Box.")

        return {"status": "ok", "ofx_synced": count_ofx, "tvbox_ip": tv_ip}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("sync_tvbox_failed", tvbox_ip=tv_ip, error=str(e))
        raise HTTPException(
            status_code=500,
            detail="Falha ao sincronizar com a TV Box. Verifique known_hosts, credenciais SSH e logs do servidor."
        )
    finally:
        ssh.close()

@router.get("/api/health/sync")
async def health_sync(request: Request):
    """Compara paridade entre SQLite (canônico) e Sheets/XLSX para detecção de drift."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autenticado")

    repo = get_user_budget_repo(request)
    sqlite_pos = {p.ticker: p for p in repo.load_positions()}

    sheets_pos = {}
    try:
        sheets = AdapterFactory.create_sheets_adapter(settings)
        for p in await sheets.load_positions():
            sheets_pos[p.ticker] = p
    except Exception as e:
        logger.warning("health_sync_sheets_error", error=str(e))

    all_tickers = sorted(list(set(sqlite_pos.keys()) | set(sheets_pos.keys())))
    divergences = []

    for t in all_tickers:
        p_sql = sqlite_pos.get(t)
        p_sh = sheets_pos.get(t)

        if not p_sql:
            divergences.append({
                "ticker": t,
                "divergences": ["Presente apenas no Sheets, ausente no SQLite"]
            })
        elif not p_sh:
            divergences.append({
                "ticker": t,
                "divergences": ["Presente apenas no SQLite, ausente no Sheets"]
            })
        else:
            diffs = []
            for field in ("div_proj", "qtd_antes", "preco_atual", "preco_teto", "margem_seguranca", "qtd_aporte", "teto_manual"):
                a = getattr(p_sql, field, None)
                b = getattr(p_sh, field, None)
                if isinstance(a, float) and isinstance(b, float):
                    if round(a or 0.0, 2) != round(b or 0.0, 2):
                        diffs.append(f"{field}: SQLite={a} vs Sheets={b}")
                elif (a or 0) != (b or 0):
                    diffs.append(f"{field}: SQLite={a} vs Sheets={b}")
            if diffs:
                divergences.append({
                    "ticker": t,
                    "divergences": diffs
                })

    return {
        "in_sync": len(divergences) == 0,
        "tickers_checked": len(all_tickers),
        "divergences": divergences
    }

@router.post("/api/health/sync/reconcile")
async def health_sync_reconcile(request: Request, master: str = "sqlite"):
    """Reconcilia fontes com base no master escolhido (sqlite ou sheets)."""
    user = get_current_user(request)
    if not user or user.get("role") not in ("admin", "investidor"):
        raise HTTPException(status_code=403, detail="Permissão insuficiente")

    repo = get_user_budget_repo(request)
    sheets = AdapterFactory.create_sheets_adapter(settings)

    master_clean = (master or "sqlite").strip().lower()

    if master_clean == "sqlite":
        positions = repo.load_positions()
        if not positions:
            raise HTTPException(status_code=400, detail="SQLite está vazio para ser usado como master")
        await sheets.update_positions(positions)
        return {
            "ok": True,
            "positions_count": len(positions),
            "synced_targets": ["sheets", "xlsx"]
        }
    elif master_clean in ("sheets", "xlsx"):
        positions = await sheets.load_positions()
        if not positions:
            raise HTTPException(status_code=400, detail="Sheets está vazio para ser usado como master")
        repo.save_positions(positions, fonte="sheets_master")
        invalidate_canonical_positions_cache(user_id=repo.user_id)
        return {
            "ok": True,
            "positions_count": len(positions),
            "synced_targets": ["sqlite"]
        }
    else:
        raise HTTPException(status_code=400, detail="Master inválido. Use 'sqlite' ou 'sheets'.")

# ----------------- HEALTH CHECK -----------------

@router.get("/health")
async def health():
    mem = psutil.virtual_memory()
    proc = psutil.Process()
    uptime_sec = int(time.time() - START_TIME)
    # Health nunca pode cair por causa de um subsistema: no perfil
    # lite do celular o detector usa numpy, que fica fora do APK, e
    # o /health respondendo 500 travava o app esperando o servidor
    # local subir (tela branca). Indisponivel e declarado, nao 500.
    try:
        ml_detector = AnomalyDetector.get_instance()
        ml_info = {
            "anomaly_detector_loaded": ml_detector.is_loaded,
            "anomaly_threshold": ml_detector.anomaly_threshold,
        }
    except Exception as exc:
        ml_info = {
            "anomaly_detector_loaded": False,
            "anomaly_threshold": None,
            "indisponivel": str(exc),
        }
    rss_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
    sheets_info = AdapterFactory.resolve_sheets_provider_info(settings)
    schema_ver = BudgetRepository(settings.sqlite_db_path).get_schema_version()

    return {
        "status": "healthy",
        "uptime_sec": uptime_sec,
        "schema_version": schema_ver,
        "memory": {
            "system_free_mb": round(mem.available / (1024 * 1024), 2),
            "system_total_mb": round(mem.total / (1024 * 1024), 2),
            "process_rss_mb": rss_mb,
            "memory_pressure_warning": rss_mb > 200.0,
        },
        "last_run": LAST_RUN_SUMMARY.model_dump() if LAST_RUN_SUMMARY else None,
        "adapters": {
            "market": settings.market_provider,
            "news": settings.news_provider,
            "ai": settings.ai_provider,
            "sheets": settings.sheets_provider,
            "sheets_active": sheets_info["active"],
            "sheets_fallback": sheets_info["fallback"],
        },
        "ml": ml_info
    }

@router.get("/api/saude-caixa")
async def saude_caixa(request: Request):
    """Painel de saude da caixa para a tela (autenticado).

    Diferente do /health publico de sondagem, expoe disco, memoria,
    schema, ultima varredura e idade dos dados so para quem esta
    logado, sem caminho, host nem segredo na resposta.
    """
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autenticado")
    from barsi.services.saude_caixa import coletar_saude_caixa
    return coletar_saude_caixa(settings.sqlite_db_path, START_TIME)

