"""Interface de Linha de Comando (CLI) para o Sistema Previdenciário Barsi."""
import typer
import asyncio
import uvicorn
from pathlib import Path
from typing import Optional
from barsi.config import settings
from barsi.adapters.factory import AdapterFactory
from barsi.services.sync_service import SyncService
from barsi.infra.logging import setup_logging, logger

app = typer.Typer(name="barsi", help="Sistema Previdenciário Barsi - CLI Quant & Edge")

def _create_tvbox_ssh_client(target_ip: str, target_user: str, target_pass: str = "", timeout: int = 8):
    """Cria cliente SSH para a TV Box carregando known_hosts do sistema e validando chave de host."""
    import os
    import paramiko
    ssh = paramiko.SSHClient()
    ssh.load_system_host_keys()
    known_hosts = (
        settings.tvbox_known_hosts_path
        or os.getenv("BARSI_TVBOX_KNOWN_HOSTS", "")
        or os.path.expanduser("~/.ssh/known_hosts")
    )
    if known_hosts and os.path.exists(known_hosts):
        ssh.load_host_keys(known_hosts)
    strict = settings.tvbox_strict_host_key
    if "BARSI_TVBOX_STRICT_HOST_KEY" in os.environ:
        strict = os.environ["BARSI_TVBOX_STRICT_HOST_KEY"].lower() in ("true", "1", "yes")
    ssh.set_missing_host_key_policy(paramiko.RejectPolicy() if strict else paramiko.WarningPolicy())
    connect_kwargs = {
        "username": target_user,
        "timeout": timeout,
        "allow_agent": False,
        "look_for_keys": False,
    }
    tv_key = (settings.tvbox_ssh_key_path or os.getenv("BARSI_TVBOX_SSH_KEY_PATH", "")).strip()
    if tv_key:
        connect_kwargs["key_filename"] = tv_key
    if target_pass:
        connect_kwargs["password"] = target_pass
    ssh.connect(target_ip, **connect_kwargs)
    return ssh


def _exec_sudo_ssh(ssh, cmd: str, target_pass: str) -> tuple[str, str, int]:
    """Executa comando sudo via stdin (sem expor senha em ps/linha de comando)."""
    stdin, stdout, stderr = ssh.exec_command(f"sudo -S {cmd}", get_pty=True)
    stdin.write(f"{target_pass}\n")
    stdin.flush()
    exit_code = stdout.channel.recv_exit_status()
    out = stdout.read().decode("utf-8", errors="replace").strip()
    err = stderr.read().decode("utf-8", errors="replace").strip()
    return out, err, exit_code


def _resolve_tvbox_home(user: str) -> str:
    """Resolve o diretório home remoto na TV Box, priorizando BARSI_TVBOX_HOME."""
    home = (settings.tvbox_home or "").strip()
    if home and "/" in home:
        return home
    return f"/home/{user}/barsi_quant_ia"

@app.command()
def run(
    dry_run: bool = typer.Option(False, "--dry-run", help="Executa o cálculo sem persistir alterações"),
    ticker: Optional[str] = typer.Option(None, "--ticker", help="Executa o ciclo para um único ativo (ex: BBAS3)"),
    radar: bool = typer.Option(False, "--radar/--no-radar", help="Envia resumo consolidado de oportunidades ao finalizar (Telegram/WhatsApp)"),
    if_due: bool = typer.Option(False, "--if-due", help="Só executa se o scheduler determinar que agora é hora. Usado pelo systemd timer.")
):
    """Executa o pipeline completo de sincronização e enriquecimento Barsi."""
    setup_logging(settings.log_level)
    
    async def _main():
        from barsi.adapters.history.budget_repository import BudgetRepository
        repo = BudgetRepository(settings.sqlite_db_path)
        notify_radar = radar
        force_radar = radar and not if_due

        # Se --if-due, valida scheduler ANTES de criar Adapters (economia de recursos)
        if if_due:
            should_run, reason = repo.is_run_due()
            if not should_run:
                logger.info("scheduled_run_skipped", reason=reason)
                typer.echo(f"[i] Run não devida: {reason}")
                return
            notify_radar = repo.is_notification_enabled("radar_summary")
            force_radar = False

        market = AdapterFactory.create_market_adapter(settings)
        news = AdapterFactory.create_news_adapter(settings)
        ai = AdapterFactory.create_ai_adapter(settings)
        sheets = AdapterFactory.create_sheets_adapter(settings)
        history = AdapterFactory.create_history_adapter(settings)
        notifier = AdapterFactory.create_notification_adapter(settings)

        service = SyncService(
            market=market,
            news=news,
            ai=ai,
            sheets=sheets,
            history=history,
            notifier=notifier,
            budget_repo=repo,
            max_concurrency=settings.max_concurrency
        )
        summary = await service.execute_run(
            dry_run=dry_run,
            target_ticker=ticker,
            notify_radar=notify_radar,
            force_radar=force_radar
        )
        typer.echo(f"\n[OK] Run concluída! ID: {summary.run_id}")
        typer.echo(f"     Ativos analisados: {summary.tickers_analyzed}")
        typer.echo(f"     Duração: {summary.duration_ms} ms | RAM RSS: {summary.memory_peak_mb} MB")
        if summary.errors:
            typer.echo(f"     Erros: {summary.errors}")

    asyncio.run(_main())

@app.command()
def api(
    host: str = typer.Option("0.0.0.0", "--host", help="Host de binding"),
    port: int = typer.Option(8000, "--port", help="Porta HTTP")
):
    """Inicia o servidor HTTP minimalista para integração com Cloudflare Tunnel."""
    setup_logging(settings.log_level)
    uvicorn.run("barsi.api.http:app", host=host, port=port, reload=False, log_level="warning")

@app.command()
def extratos(
    dir_path: str = typer.Option("extratos", "--dir", help="Pasta com arquivos de extrato .ofx"),
    sync_sheet: bool = typer.Option(False, "--sync-sheet", help="Sincroniza valores consolidados na aba Budget_Manager_Fluxo"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Mostra resultado da conciliação sem persistir no SQLite nem no Sheets"),
    target_month: Optional[str] = typer.Option(
        None,
        "--target-month",
        help="Mês alvo (YYYY-MM). Compras diretas de meses anteriores são ignoradas. Padrão: MAX(mês atual, mês mais recente do extrato). Use explicitamente para fechar um mês anterior em atraso."
    ),
):
    """Lê e processa os extratos bancários da pasta extratos/ para conciliação Barsi."""
    if target_month:
        try:
            from barsi.adapters.history.budget_repository import validate_target_month
            target_month = validate_target_month(target_month)
        except ValueError as exc:
            typer.echo(f"[!] Erro no mês alvo: {exc}")
            raise typer.Exit(code=1)
    from barsi.services.ofx_service import OFXParserService
    OFXParserService.reload_keywords_from_db()
    resumos = OFXParserService.processar_diretorio_extratos(dir_path)
    if not resumos:
        typer.echo(f"[!] Nenhum extrato .ofx encontrado em '{dir_path}'")
        return

    typer.echo("\n" + "="*65)
    typer.echo("    CONCILIAÇÃO BANCÁRIA & APORTES (MÉTODO LUIZ BARSI)        ")
    typer.echo("="*65)
    
    for mes, r in sorted(resumos.items()):
        if r.total_entradas == 0 and r.total_saidas == 0:
            continue
        typer.echo(f"\n📅 MÊS DE REFERÊNCIA: {mes}")
        typer.echo(f"   (+) Salário CLT / Renda       : R$ {r.salario_entradas:>9.2f}")
        typer.echo(f"   (+) Proventos B3 / Dividendos : R$ {r.proventos_recebidos:>9.2f}")
        if r.outras_entradas > 0:
            typer.echo(f"   (+) Outras Entradas           : R$ {r.outras_entradas:>9.2f}")
        typer.echo(f"   ──> TOTAL ENTRADAS REALIZADAS : R$ {r.total_entradas:>9.2f}")
        
        typer.echo("\n   💼 INVESTIMENTOS REALIZADOS (BARSI B.E.S.T.):")
        typer.echo(f"       • Ações B.E.S.T. Total    : R$ {r.compras_acoes_barsi:>9.2f}")
        typer.echo(f"       • FIIs (Papel/Tijolo)     : R$ {r.compras_fiis:>9.2f}")
        typer.echo(f"       ──> TOTAL APORTADO B3     : R$ {r.total_investimentos:>9.2f}")
        for t, val in r.detalhes_ativos.items():
            typer.echo(f"           - {t:<6}                : R$ {val:>8.2f}")
        
        typer.echo("\n   🛡️ SAÍDAS OBRIGATÓRIAS & COLCHÃO:")
        typer.echo(f"       • Fatura Nubank Fechada   : R$ {r.faturas_cartao:>9.2f}")
        typer.echo(f"       • Moradia & Família (Pix) : R$ {r.moradia_e_familia:>9.2f}")
        typer.echo(f"       • Tributos (DAS/Sefaz)    : R$ {r.tributos_e_taxas:>9.2f}")
        if r.cooperativa_ailos > 0:
            typer.echo(f"       • Cooperativa Ailos       : R$ {r.cooperativa_ailos:>9.2f}")
        typer.echo(f"       • Colchão de Giro (RDB)   : R$ {r.reserva_rdb:>9.2f}")
        if r.despesas_variaveis > 0:
            typer.echo(f"       • Variáveis (Débito/Dia)  : R$ {r.despesas_variaveis:>9.2f}")
        typer.echo(f"   ──> TOTAL DE SAÍDAS EFETIVAS  : R$ {r.total_saidas:>9.2f}")
        typer.echo(f"   💵 SALDO LIVRE / RESIDUAL     : R$ {r.saldo_livre:>9.2f}")

    if dry_run:
        typer.echo("\n[DRY-RUN] Simulação concluída. Nada foi persistido no SQLite nem no Google Sheets.")
        return

    # Persistência no SQLite via caller (mantém SRP: parser não tem side-effects de I/O)
    try:
        from barsi.adapters.history.budget_repository import BudgetRepository
        repo = BudgetRepository(settings.sqlite_db_path)
        reconciled_count = repo.reconcile_ofx_to_positions(resumos, target_month=target_month)
        if reconciled_count > 0:
            typer.echo(f"\n[✔] {reconciled_count} ativo(s) em carteira conciliados com o OFX (qtd_aporte -> qtd_antes)!")
        todas = [t for r in resumos.values() for t in r.transacoes]
        if todas:
            repo.persist_transacoes(todas)
        BUCKETS_PERSISTIR = {
            "Salário / Renda Principal":     lambda r: r.salario_entradas,
            "Proventos B3":                 lambda r: r.proventos_recebidos,
            "Aporte Ações/FIIs":            lambda r: r.compras_acoes_barsi,
            "Fatura Cartão Nubank":         lambda r: r.faturas_cartao,
            "Reserva / RDB":                lambda r: r.reserva_rdb,
            "Tributos & Taxas":             lambda r: r.tributos_e_taxas,
            "Compromisso Familiar / Moradia": lambda r: r.moradia_e_familia,
            "Cooperativa Ailos":            lambda r: r.cooperativa_ailos,
            "Despesas Variáveis":           lambda r: r.despesas_variaveis,
        }
        for mes, res in resumos.items():
            for categoria, getter in BUCKETS_PERSISTIR.items():
                val = getter(res)
                if val > 0:
                    repo.record_budget_entry(mes, categoria, val, source="ofx")
    except Exception as exc:
        logger.warning("persist_transacoes_failed", error=str(exc))

    if sync_sheet:
        typer.echo("\n[+] Sincronizando com Google Sheets (Budget_Manager_Fluxo)...")
        from barsi.config import Settings
        from barsi.adapters.factory import AdapterFactory
        cfg = Settings()
        sheets_adapter = AdapterFactory.create_sheets_adapter(cfg)
        if hasattr(sheets_adapter, "sync_budget_manager"):
            sheets_adapter.sync_budget_manager(resumos)
            typer.echo("[✔] Sincronização orçamentária concluída com sucesso no Google Sheets!")
        else:
            typer.echo("[!] Adapter atual não suporta sync de orçamento.")

@app.command()
def sync_tvbox(
    ip: Optional[str] = typer.Option(None, "--ip", help="IP da TV Box na rede (lê de BARSI_TVBOX_IP se nulo)"),
    user: Optional[str] = typer.Option(None, "--user", help="Usuário SSH (lê de BARSI_TVBOX_USER se nulo)"),
    password: Optional[str] = typer.Option(None, "--pass", help="Senha SSH (lê de BARSI_TVBOX_PASS se nulo)"),
    upload_db: bool = typer.Option(False, "--upload-db", help="Enviar banco SQLite e XLSX local para TV Box (ATENÇÃO: sobrescreve dados na TV Box!)"),
    upload_ml: bool = typer.Option(False, "--upload-ml", help="Enviar modelos de ML locais (anomaly_model.npz e payout_weights.json) para a TV Box sem alterar o SQLite"),
    no_extratos: bool = typer.Option(False, "--no-extratos", help="Não enviar extratos OFX")
):
    """Sincroniza código fonte, templates e configurações para a TV Box (preserva dados SQLite por padrão)."""
    import os, glob, getpass, paramiko
    from scp import SCPClient

    target_ip = ip or settings.tvbox_ip
    target_user = user or settings.tvbox_user
    if not target_ip or not target_user:
        typer.echo("[!] Configure BARSI_TVBOX_IP e BARSI_TVBOX_USER no .env (ou passe --ip/--user)")
        raise typer.Exit(code=1)
    target_pass = password or settings.tvbox_pass or getpass.getpass(f"Senha SSH para {target_user}@{target_ip}: ")

    typer.echo(f"\n[+] Conectando na TV Box ({target_user}@{target_ip}) para sincronização completa...")
    try:
        ssh = _create_tvbox_ssh_client(target_ip, target_user, target_pass, timeout=8)
    except Exception as exc:
        typer.echo(f"[!] Falha na conexão SSH com a TV Box: {exc}")
        return

    pref_home = _resolve_tvbox_home(target_user)
    target_homes = [pref_home]
    alt_home = f"/home/{target_user}/barsi_quant_ia"
    if alt_home not in target_homes:
        target_homes.append(alt_home)

    root_src = "barsi_quant_ia/src/barsi" if os.path.exists("barsi_quant_ia/src/barsi") else "src/barsi"
    extratos_list = glob.glob("extratos/*.ofx") or glob.glob("barsi_quant_ia/extratos/*.ofx")
    base_dir = "barsi_quant_ia" if os.path.exists("barsi_quant_ia") else "."
    cred_p = "barsi_quant_ia/credentials.json" if os.path.exists("barsi_quant_ia/credentials.json") else "credentials.json"
    env_p = ".env" if os.path.exists(".env") else "barsi_quant_ia/.env"

    for remote_home in target_homes:
        # Garante diretórios essenciais na TV Box com permissões restritas (sem chmod 777)
        init_cmd = (
            f"bash -c \"mkdir -p '{remote_home}/extratos' '{remote_home}/src/barsi' '{remote_home}/memory' '{remote_home}/cache' "
            f"&& chown -R {target_user}:{target_user} '{remote_home}' "
            f"&& chmod 700 '{remote_home}/memory' '{remote_home}/extratos' "
            f"&& chmod 750 '{remote_home}/cache' "
            f"&& ([ -f '{remote_home}/.env' ] && chmod 600 '{remote_home}/.env' || true) "
            f"&& ([ -f '{remote_home}/memory/barsi_memory.db' ] && chmod 600 '{remote_home}/memory/barsi_memory.db' || true)\""
        )
        _exec_sudo_ssh(ssh, init_cmd, target_pass)

        # Prepara lista de arquivos do código fonte
        files_to_sync = []
        remote_dirs = set()
        for root, _, files in os.walk(root_src):
            for file in files:
                if file.endswith((".py", ".html", ".json", ".sql", ".js", ".css", ".svg", ".png", ".ico", ".webmanifest")) and "__pycache__" not in root:
                    local_p = os.path.join(root, file)
                    rel_p = os.path.relpath(local_p, root_src).replace("\\", "/")
                    remote_p = f"{remote_home}/src/barsi/{rel_p}"
                    files_to_sync.append((local_p, remote_p))
                    remote_dirs.add(os.path.dirname(remote_p))

        # Garante que todas as subpastas remotas existam antes do SCP
        for rdir in sorted(remote_dirs):
            _, out, _ = ssh.exec_command(f"mkdir -p '{rdir}'")
            out.channel.recv_exit_status()

        with SCPClient(ssh.get_transport()) as scp:
            # 1. Extratos (opcional)
            if not no_extratos:
                typer.echo(f"    - Sincronizando extratos bancários (.ofx) para {remote_home}...")
                for f in extratos_list:
                    try:
                        scp.put(f, f"{remote_home}/extratos/{os.path.basename(f)}")
                    except Exception as e:
                        typer.echo(f"    [!] Aviso ao enviar extrato {f}: {e}")
            else:
                typer.echo("    ℹ️  Extratos bancários preservados (--no-extratos ativo).")

            # 2. Código fonte principal (inclui templates HTML)
            typer.echo(f"    - Sincronizando código fonte e templates HTML para {remote_home}...")
            for local_p, remote_p in files_to_sync:
                try:
                    scp.put(local_p, remote_p)
                except Exception as e:
                    typer.echo(f"    [!] Aviso ao enviar {local_p}: {e}")

            # 3. Metadados e Docker
            for meta_file in ["pyproject.toml", "README.md", "Dockerfile", "docker-compose.yml"]:
                meta_path = os.path.join(base_dir, meta_file)
                if os.path.exists(meta_path):
                    try:
                        scp.put(meta_path, f"{remote_home}/{meta_file}")
                    except Exception:
                        pass

            # 4. Credentials se existir
            if os.path.exists(cred_p):
                try:
                    scp.put(cred_p, f"{remote_home}/credentials.json")
                except Exception:
                    pass

            # 5. .env local para TV Box
            if os.path.exists(env_p):
                try:
                    scp.put(env_p, f"{remote_home}/.env")
                except Exception:
                    pass

            # 5.1 Motor nativo Rust/C (.so para Linux ARM/x86) se compilado localmente
            native_candidates = [
                "native/rust/target/aarch64-unknown-linux-gnu/release/libbarsi_core.so",
                "native/rust/target/armv7-unknown-linux-gnueabihf/release/libbarsi_core.so",
                "native/build/libbarsi_core.so",
            ]
            for nat_p in native_candidates:
                if os.path.exists(nat_p):
                    try:
                        import hashlib
                        sha = hashlib.sha256(open(nat_p, "rb").read()).hexdigest()[:12]
                        _, out, _ = ssh.exec_command(f"mkdir -p '{remote_home}/native/build'")
                        out.channel.recv_exit_status()
                        scp.put(nat_p, f"{remote_home}/native/build/libbarsi_core.so")
                        typer.echo(f"    ⚡ Motor nativo sincronizado ({nat_p}, sha256:{sha}...) -> native/build/libbarsi_core.so")
                        break
                    except Exception as e:
                        typer.echo(f"    [!] Aviso ao sincronizar motor nativo: {e}")

            # 6. Banco SQLite e Excel (somente com flag explícita --upload-db)
            if upload_db:
                typer.echo("    ⚠️  [ATENÇÃO] Flag --upload-db ativa: Enviando banco SQLite e Excel local para TV Box...")
                db_candidates = ["memory/barsi_memory.db", "barsi_quant_ia/memory/barsi_memory.db"]
                for db_cand in db_candidates:
                    if os.path.exists(db_cand):
                        try:
                            typer.echo(f"    - Sobrescrevendo banco SQLite ({db_cand}) na TV Box...")
                            scp.put(db_cand, f"{remote_home}/memory/barsi_memory.db")
                            break
                        except Exception as e:
                            typer.echo(f"    [!] Aviso ao sincronizar SQLite memory DB: {e}")

                xlsx_candidates = ["carteira_barsi_quant_ia.xlsx", "barsi_quant_ia/carteira_barsi_quant_ia.xlsx"]
                for xlsx_cand in xlsx_candidates:
                    if os.path.exists(xlsx_cand):
                        try:
                            typer.echo("    - Sobrescrevendo carteira Excel (.xlsx) na TV Box...")
                            scp.put(xlsx_cand, f"{remote_home}/carteira_barsi_quant_ia.xlsx")
                            break
                        except Exception as e:
                            typer.echo(f"    [!] Aviso ao sincronizar XLSX: {e}")
            else:
                typer.echo("    🛡️  [Path B] Banco SQLite e XLSX remotos preservados na TV Box (use --upload-db para forçar upload).")

            # 7. Modelos de Machine Learning (Isolation Forest .npz e Payout Scorer .json)
            if upload_db or upload_ml:
                typer.echo("    🧠 Sincronizando artefatos compilados de Machine Learning (Edge Inference)...")
                # 7.1 Anomaly Model (.npz)
                anomaly_candidates = [
                    "memory/anomaly_model.npz",
                    "barsi_quant_ia/memory/anomaly_model.npz",
                ]
                anomaly_synced = False
                for a_cand in anomaly_candidates:
                    if os.path.exists(a_cand):
                        try:
                            size_kb = os.path.getsize(a_cand) // 1024
                            typer.echo(f"    - Enviando modelo de anomalia ({a_cand}, {size_kb} KB)...")
                            scp.put(a_cand, f"{remote_home}/memory/anomaly_model.npz")
                            anomaly_synced = True
                            break
                        except Exception as e:
                            typer.echo(f"    [!] Aviso ao sincronizar modelo de anomalia: {e}")
                if not anomaly_synced:
                    typer.echo("    ℹ️  Nenhum modelo de anomalia (.npz) encontrado localmente.")

                # 7.2 Payout Weights (.json)
                payout_candidates = [
                    "memory/payout_weights.json",
                    "barsi_quant_ia/memory/payout_weights.json",
                ]
                payout_synced = False
                for p_cand in payout_candidates:
                    if os.path.exists(p_cand):
                        try:
                            size_kb = max(1, os.path.getsize(p_cand) // 1024)
                            typer.echo(f"    - Enviando pesos de sustentabilidade ({p_cand}, ~{size_kb} KB)...")
                            scp.put(p_cand, f"{remote_home}/memory/payout_weights.json")
                            payout_synced = True
                            break
                        except Exception as e:
                            typer.echo(f"    [!] Aviso ao sincronizar pesos de payout: {e}")
                if not payout_synced:
                    typer.echo("    ℹ️  Nenhum modelo de pesos de payout (.json) encontrado localmente.")

    typer.echo("    - Reiniciando serviço barsi-api na TV Box...")
    _exec_sudo_ssh(ssh, "systemctl restart barsi-api.service", target_pass)
    ssh.close()
    typer.echo("[✔] TV Box sincronizada com sucesso e serviço reiniciado!\n")

@app.command()
def pull_db(
    ip: Optional[str] = typer.Option(None, "--ip", help="IP da TV Box na rede (lê de BARSI_TVBOX_IP se nulo)"),
    user: Optional[str] = typer.Option(None, "--user", help="Usuário SSH (lê de BARSI_TVBOX_USER se nulo)"),
    password: Optional[str] = typer.Option(None, "--pass", help="Senha SSH (lê de BARSI_TVBOX_PASS se nulo)")
):
    """Baixa o banco SQLite canônico da TV Box para o PC local com backup de segurança."""
    import os, getpass, paramiko, shutil
    from datetime import datetime
    from scp import SCPClient

    target_ip = ip or settings.tvbox_ip
    target_user = user or settings.tvbox_user
    if not target_ip or not target_user:
        typer.echo("[!] Configure BARSI_TVBOX_IP e BARSI_TVBOX_USER no .env (ou passe --ip/--user)")
        raise typer.Exit(code=1)
    target_pass = password or settings.tvbox_pass or getpass.getpass(f"Senha SSH para {target_user}@{target_ip}: ")

    typer.echo(f"\n[+] Conectando na TV Box ({target_user}@{target_ip}) para baixar SQLite canônico...")
    try:
        ssh = _create_tvbox_ssh_client(target_ip, target_user, target_pass, timeout=8)
    except Exception as exc:
        typer.echo(f"[!] Falha na conexão SSH com a TV Box: {exc}")
        return

    remote_home = _resolve_tvbox_home(target_user)
    remote_db = f"{remote_home}/memory/barsi_memory.db"
    local_db = "memory/barsi_memory.db" if os.path.exists("memory") else "barsi_quant_ia/memory/barsi_memory.db"
    os.makedirs(os.path.dirname(local_db), exist_ok=True)

    # 1. Faz backup local antes de substituir
    if os.path.exists(local_db):
        bak_name = f"{local_db}.bak.{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        shutil.copy2(local_db, bak_name)
        typer.echo(f"    - Backup local criado: {bak_name}")

    with SCPClient(ssh.get_transport()) as scp:
        typer.echo(f"    - Baixando {remote_db} -> {local_db}...")
        scp.get(remote_db, local_db)

    ssh.close()
    typer.echo(f"[✔] Banco SQLite baixado com sucesso da TV Box para {local_db}!\n")

@app.command()
def scheduler_install(
    ip: Optional[str] = typer.Option(None, "--ip", help="IP da TV Box na rede (lê de BARSI_TVBOX_IP se nulo)"),
    user: Optional[str] = typer.Option(None, "--user", help="Usuário SSH (lê de BARSI_TVBOX_USER se nulo)"),
    password: Optional[str] = typer.Option(None, "--pass", help="Senha SSH (lê de BARSI_TVBOX_PASS se nulo)"),
    venv_python: str = typer.Option(".venv/bin/python", "--venv-python", help="Caminho do python no venv da TV Box (relativo a ~/barsi_quant_ia ou absoluto)")
):
    """Reinstala o barsi-sync.timer como heartbeat de 5 min com execução condicional --if-due."""
    import getpass, paramiko

    target_ip = ip or settings.tvbox_ip
    target_user = user or settings.tvbox_user
    if not target_ip or not target_user:
        typer.echo("[!] Configure BARSI_TVBOX_IP e BARSI_TVBOX_USER no .env")
        raise typer.Exit(code=1)
    target_pass = password or settings.tvbox_pass or getpass.getpass(f"Senha SSH para {target_user}@{target_ip}: ")

    remote_home = _resolve_tvbox_home(target_user)
    python_bin = venv_python if venv_python.startswith("/") else f"{remote_home}/{venv_python}"
    typer.echo(f"[+] Conectando em {target_user}@{target_ip} para instalar scheduler heartbeat...")

    service_content = f"""[Unit]
Description=Execucao Barsi Sync Worker (Scheduler Hibrido)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User={target_user}
WorkingDirectory={remote_home}
ExecStart={python_bin} -m barsi run --if-due
StandardOutput=journal
StandardError=journal
MemoryMax=250M
"""

    timer_content = """[Unit]
Description=Barsi Scheduler Heartbeat (logica condicional no app)

[Timer]
OnCalendar=*:0/5
Persistent=true
RandomizedDelaySec=15

[Install]
WantedBy=timers.target
"""

    try:
        ssh = _create_tvbox_ssh_client(target_ip, target_user, target_pass, timeout=8)

        def run_sudo(cmd):
            out, err, _ = _exec_sudo_ssh(ssh, cmd, target_pass)
            return out, err

        s_cmd = f"bash -c \"cat << 'EOF' > /etc/systemd/system/barsi-sync.service\n{service_content}\nEOF\""
        t_cmd = f"bash -c \"cat << 'EOF' > /etc/systemd/system/barsi-sync.timer\n{timer_content}\nEOF\""

        run_sudo(s_cmd)
        run_sudo(t_cmd)
        run_sudo("systemctl daemon-reload")
        run_sudo("systemctl enable --now barsi-sync.timer")
        out, _ = run_sudo("systemctl list-timers barsi-sync.timer")
        typer.echo("[✔] Scheduler instalado com sucesso!\n")
        typer.echo(out)
    except Exception as exc:
        typer.echo(f"[!] Falha na instalação do scheduler: {exc}")
    finally:
        ssh.close()


@app.command()
def tvbox(
    ip: Optional[str] = typer.Option(None, "--ip", help="IP da TV Box na rede (lê de BARSI_TVBOX_IP se nulo)"),
    user: Optional[str] = typer.Option(None, "--user", help="Usuário SSH (lê de BARSI_TVBOX_USER se nulo)"),
    password: Optional[str] = typer.Option(None, "--pass", help="Senha SSH (lê de BARSI_TVBOX_PASS se nulo)")
):
    """Consulta a telemetria ao vivo da TV Box (Temperatura, RAM, Uptime e Timer)."""
    import getpass, paramiko

    target_ip = ip or settings.tvbox_ip
    target_user = user or settings.tvbox_user
    if not target_ip or not target_user:
        typer.echo("[!] Configure BARSI_TVBOX_IP e BARSI_TVBOX_USER no .env")
        raise typer.Exit(code=1)
    target_pass = password or settings.tvbox_pass or getpass.getpass(f"Senha SSH para {target_user}@{target_ip}: ")

    typer.echo(f"\n[+] Conectando na TV Box ({target_user}@{target_ip})...")
    try:
        ssh = _create_tvbox_ssh_client(target_ip, target_user, target_pass, timeout=5)
    except Exception as exc:
        typer.echo(f"[!] Falha na conexão SSH com a TV Box: {exc}")
        return

    # Consulta temperatura
    _, stdout, _ = ssh.exec_command("cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null || vcgencmd measure_temp")
    temp_raw = stdout.read().decode().strip()
    try:
        temp_c = f"{float(temp_raw)/1000.0:.1f} °C" if temp_raw.isdigit() else temp_raw
    except Exception:
        temp_c = "N/D"

    # Consulta memória RAM
    _, stdout, _ = ssh.exec_command("free -h | awk '/Mem:/ {print $3 \" usados de \" $2 \" (\" $7 \" disponíveis)\"}'")
    ram_info = stdout.read().decode().strip()

    # Consulta Uptime
    _, stdout, _ = ssh.exec_command("uptime -p")
    uptime_info = stdout.read().decode().strip()

    # Consulta status do timer
    _, stdout, _ = ssh.exec_command("systemctl is-active barsi-sync.timer 2>/dev/null")
    timer_status = stdout.read().decode().strip()

    # Consulta última execução do service
    _, stdout, _ = ssh.exec_command("systemctl show barsi.service --property=ActiveEnterTimestamp,ExecMainExitTimestamp,SubState --no-pager")
    service_props = stdout.read().decode().strip()

    ssh.close()

    typer.echo("="*55)
    typer.echo("      TELEMETRIA DA TV BOX (DEBIAN ARM64 - S905W)      ")
    typer.echo("="*55)
    typer.echo(f"🌡️  Temperatura CPU : {temp_c}")
    typer.echo(f"🧠 Memória RAM     : {ram_info}")
    typer.echo(f"⏱️  Tempo de Atividade: {uptime_info}")
    typer.echo(f"⏰ Systemd Timer   : {'● ATIVO (Seg-Sex 09h-18h)' if timer_status == 'active' else '○ INATIVO'}")
    typer.echo("\n📋 Última Execução:")
    for line in service_props.splitlines():
        if line:
            typer.echo(f"   • {line}")
    typer.echo("="*55 + "\n")

@app.command("user-add")
@app.command("user_add")
def user_add(
    username: str = typer.Argument(..., help="Nome de usuário"),
    password: str = typer.Argument(..., help="Senha de acesso"),
    role: str = typer.Option("leitor", "--role", help="Perfil: admin | investidor | leitor")
):
    """Cria um usuário criptografado no banco SQLite com perfil de acesso (RBAC)."""
    from barsi.adapters.history.user_repository import UserRepository
    repo = UserRepository(settings.sqlite_db_path)
    if role not in ["admin", "investidor", "leitor"]:
        typer.echo("[!] Perfil inválido! Escolha: admin | investidor | leitor")
        return
    ok = repo.create_user(username, password, role=role)
    if ok:
        repo.log_audit(
            action="cli_user_add",
            target=username,
            reason=f"role={role}",
            actor_username="cli"
        )
        typer.echo(f"[✔] Usuário '{username}' criado com sucesso no banco SQLite! Perfil: {role.upper()}")
    else:
        typer.echo(f"[!] Erro: Usuário '{username}' já existe no banco.")

@app.command("user-list")
@app.command("user_list")
def user_list():
    """Lista todos os usuários e perfis cadastrados no banco de dados SQLite."""
    from barsi.adapters.history.user_repository import UserRepository
    repo = UserRepository(settings.sqlite_db_path)
    rows = repo.list_users()

    typer.echo("\n=======================================================")
    typer.echo("     USUÁRIOS E PERFIS DE ACESSO (SQLITE RBAC)        ")
    typer.echo("=======================================================")
    if not rows:
        typer.echo("Nenhum usuário cadastrado.")
    for r in rows:
        totp_status = "2FA: ON" if r.get("totp_enabled") else "2FA: off"
        typer.echo(f" • ID: {r['id']} | Usuário: {r['username']:<12} | Perfil: {r['role'].upper():<10} | {totp_status:<9} | Permissões: {r['permissoes']}")
    typer.echo("=======================================================\n")

@app.command("user-pass-reset")
def user_pass_reset(
    username: str = typer.Argument(..., help="Nome de usuário alvo"),
    password: Optional[str] = typer.Option(None, "--password", help="Nova senha (se omitida, solicita via prompt seguro)"),
    force: bool = typer.Option(False, "--force", help="Pula confirmação interativa")
):
    """Reseta a senha de um usuário via terminal (Emergency Recovery). Preserva 2FA se ativo."""
    import getpass
    from barsi.adapters.history.user_repository import UserRepository
    repo = UserRepository(settings.sqlite_db_path)
    user = repo.get_by_username(username)
    if not user:
        typer.echo(f"[!] Usuário '{username}' não encontrado no banco SQLite.")
        raise typer.Exit(code=1)

    new_pass = password
    if not new_pass:
        new_pass = getpass.getpass(f"Digite a nova senha para '{username}': ")
        confirm_pass = getpass.getpass("Confirme a nova senha: ")
        if new_pass != confirm_pass:
            typer.echo("[!] Erro: As senhas não conferem.")
            raise typer.Exit(code=1)

    if len(new_pass) < 6:
        typer.echo("[!] Erro: A senha deve ter no mínimo 6 caracteres.")
        raise typer.Exit(code=1)

    if not force:
        typer.confirm(f"Confirma a redefinição da senha para o usuário '{username}'?", abort=True)

    ok = repo.update_password(user["id"], new_pass)
    if ok:
        repo.log_audit(
            action="cli_pass_reset",
            target=username,
            reason="recuperacao_emergencial_senha",
            actor_username="cli"
        )
        typer.echo(f"[✔] Senha de '{username}' atualizada com sucesso no banco SQLite! (2FA mantido)")
    else:
        typer.echo(f"[!] Falha ao atualizar a senha de '{username}'.")
        raise typer.Exit(code=1)

@app.command("user-disable-2fa")
def user_disable_2fa(
    username: str = typer.Argument(..., help="Nome de usuário alvo"),
    reason: str = typer.Option("recuperacao_emergencial_2fa", "--reason", help="Motivo da desativação para o audit log"),
    force: bool = typer.Option(False, "--force", help="Pula confirmação interativa")
):
    """Desativa 2FA de emergência para um usuário (requer acesso SSH/root)."""
    from barsi.adapters.history.user_repository import UserRepository
    repo = UserRepository(settings.sqlite_db_path)
    user = repo.get_by_username(username)
    if not user:
        typer.echo(f"[!] Usuário '{username}' não encontrado no banco SQLite.")
        raise typer.Exit(code=1)

    if not user.get("totp_enabled"):
        typer.echo(f"[i] Usuário '{username}' já não possui 2FA ativo.")
        return

    if not force:
        typer.echo(f"[!] ATENÇÃO: Você está desativando o 2FA do usuário '{username}' ({user['role'].upper()}).")
        typer.echo(f"    Motivo registrado: {reason}")
        typer.confirm("Deseja prosseguir?", abort=True)

    ok = repo.disable_totp(user["id"], bypass_verification=True)
    if ok:
        repo.log_audit(
            action="cli_disable_2fa",
            target=username,
            reason=reason,
            actor_username="cli"
        )
        typer.echo(f"[✔] 2FA e códigos de backup desativados para '{username}'. O usuário poderá reconfigurar no próximo acesso.")
    else:
        typer.echo(f"[!] Falha ao desativar 2FA de '{username}'.")
        raise typer.Exit(code=1)

@app.command("maintenance-cleanup")
def maintenance_cleanup():
    """Executa limpeza preventiva periódica de revogações, tentativas e tokens CSRF expirados no banco SQLite."""
    from barsi.adapters.history.user_repository import UserRepository
    repo = UserRepository(settings.sqlite_db_path)
    n1 = repo.clean_expired_session_revocations()
    n2 = repo.clean_expired_login_attempts()
    n3 = repo.clean_expired_session_csrf()
    typer.echo(f"[✔] Manutenção concluída: {n1} revogações expiradas, {n2} tentativas antigas de login e {n3} tokens CSRF órfãos removidos.")

@app.command("ml-retrain-anomaly")
def ml_retrain_anomaly(
    output: Optional[str] = typer.Option(None, "--output", help="Caminho do .npz (padrão: memory/anomaly_model.npz)"),
    contamination: Optional[float] = typer.Option(None, "--contamination", help="Taxa esperada de anomalias (padrão: settings)"),
    trees: Optional[int] = typer.Option(None, "--trees", help="Número de árvores (padrão: settings)"),
):
    """Retreina o Isolation Forest de anomalias OFX (requer scikit-learn — rodar no PC, não na TV Box)."""
    from barsi.domain.anomaly_detector import _default_model_path
    from barsi.training.anomaly_trainer import train_and_export_model
    try:
        m = train_and_export_model(
            db_path=settings.sqlite_db_path,
            output_path=output or _default_model_path(),
            contamination=contamination,
            n_estimators=trees,
        )
    except RuntimeError as exc:
        typer.echo(f"[!] {exc}")
        raise typer.Exit(code=1)
    typer.echo(
        f"[✔] Modelo exportado: {m['output_path']} ({m['file_size_kb']} KB) | "
        f"{m['n_real']} reais + {m['n_baseline']} baseline | threshold={m['anomaly_threshold']} | "
        f"sinalizadas no treino={m['flagged_pct']}%"
    )

@app.command("ml-retrain-payout")
def ml_retrain_payout(
    output: Optional[str] = typer.Option(None, "--output", help="Caminho do JSON de pesos (padrão: memory/payout_weights.json)"),
    db_path: Optional[str] = typer.Option(None, "--db", help="Path do SQLite com RLHF (padrão: settings)"),
    c_param: float = typer.Option(1.0, "--c-param", help="Regularização inversa L2 (padrão: 1.0)"),
):
    """Retreina o modelo de sustentabilidade de dividendos via Regressão Logística + RLHF (Sprint ML-2)."""
    from barsi.training.payout_trainer import train_and_export_payout_model
    out_target = output or "memory/payout_weights.json"
    db_target = db_path or settings.sqlite_db_path
    typer.echo("[+] Treinando modelo de sustentabilidade de dividendos v2 (Logistic Regression L2)...")
    res = train_and_export_payout_model(db_path=db_target, output_path=out_target, c_param=c_param)
    m = res["metrics"]
    typer.echo(
        f"[✔] Modelo exportado: {out_target} | "
        f"{m['n_samples']} amostras ({m['rlhf_samples']} via RLHF) | "
        f"Acurácia={m['accuracy']:.1%} | LogLoss={m['log_loss']:.3f} | Intercept={res['intercept']}"
    )
    typer.echo("\n--- Pesos das Características (Explicabilidade Barsi) ---")
    for fname, info in res["feature_summary"].items():
        typer.echo(f" • {fname:<18}: {info['weight']:>+6.3f} ({info['direction']})")
    typer.echo("--------------------------------------------------------\n")

@app.command("user-audit-logs")
def user_audit_logs(
    limit: int = typer.Option(20, "--limit", help="Quantidade de registros a exibir")
):
    """Exibe o histórico recente de ações administrativas e auditoria de segurança (audit_log)."""
    from barsi.adapters.history.user_repository import UserRepository
    repo = UserRepository(settings.sqlite_db_path)
    logs = repo.list_audit_logs(limit=limit)

    typer.echo("\n=======================================================")
    typer.echo("          HISTÓRICO DE AUDITORIA (AUDIT LOG)          ")
    typer.echo("=======================================================")
    if not logs:
        typer.echo("Nenhum registro de auditoria encontrado.")
    for l in logs:
        typer.echo(
            f" • [{l['created_at']}] {l['action']:<18} | Alvo: {str(l.get('target')):<12} "
            f"| Ator: {str(l.get('actor_username')):<8} | Host: {str(l.get('hostname') or '')} "
            f"| Motivo: {str(l.get('reason') or '-')}"
        )
    typer.echo("=======================================================\n")

budget_app = typer.Typer(name="budget", help="Gestão e reconciliação de orçamento e despesas recorrentes (Zero Magic Numbers)")
app.add_typer(budget_app)

@budget_app.command("seed")
def budget_seed():
    """Popula as despesas recorrentes iniciais no banco SQLite."""
    from barsi.adapters.history.budget_repository import BudgetRepository
    repo = BudgetRepository(settings.sqlite_db_path)
    count = repo.seed_defaults()
    typer.echo(f"[✔] {count} despesas recorrentes semeadas com sucesso no banco SQLite!")

@budget_app.command("list")
def budget_list():
    """Lista todas as despesas recorrentes e vigências cadastradas no banco SQLite."""
    from barsi.adapters.history.budget_repository import BudgetRepository
    repo = BudgetRepository(settings.sqlite_db_path)
    rows = repo.list_recurring()
    typer.echo("\n" + "="*80)
    typer.echo("       DESPESAS RECORRENTES & ORÇAMENTO (SQLITE SOURCE OF TRUTH)        ")
    typer.echo("="*80)
    if not rows:
        typer.echo("Nenhuma despesa recorrente cadastrada.")
    for r in rows:
        v_to = r['valid_to'] or 'VIGENTE'
        typer.echo(f" • [{r['kind']:<9}] {r['category']:<32} : R$ {r['amount']:>8.2f} (de {r['valid_from']} até {v_to})")
    typer.echo("="*80 + "\n")

@budget_app.command("set")
def budget_set(
    category: str = typer.Argument(..., help="Nome da categoria (ex: 'Aluguel')"),
    amount: float = typer.Argument(..., help="Valor mensal da despesa (ex: 550.00)"),
    valid_from: str = typer.Argument(..., help="Data de início da vigência no formato YYYY-MM-DD (ex: '2027-01-01')"),
    valid_to: Optional[str] = typer.Option(None, "--valid-to", help="Data de fim da vigência (opcional)"),
    kind: str = typer.Option("fixa", "--kind", help="Tipo: fixa | variavel | tributo | reserva | investimento | entrada"),
    notes: Optional[str] = typer.Option(None, "--notes", help="Observações")
):
    """Cria ou atualiza uma despesa recorrente, fechando automaticamente a vigência anterior."""
    from barsi.adapters.history.budget_repository import BudgetRepository
    repo = BudgetRepository(settings.sqlite_db_path)
    repo.upsert_recurring(category, amount, valid_from, valid_to=valid_to, kind=kind, source="manual", notes=notes)
    typer.echo(f"[✔] Despesa '{category}' configurada para R$ {amount:.2f} a partir de {valid_from}!")

@budget_app.command("sync")
def budget_sync(
    dir_path: str = typer.Option("extratos", "--dir", help="Pasta com extratos .ofx"),
    target_month: Optional[str] = typer.Option(
        None,
        "--target-month",
        help="Mês alvo (YYYY-MM). Compras diretas de meses anteriores são ignoradas. Padrão: MAX(mês atual, mês mais recente do extrato). Use explicitamente para fechar um mês anterior em atraso."
    ),
):
    """Executa a conciliação completa de extratos e sincroniza a aba Budget_Manager_Fluxo."""
    if target_month:
        try:
            from barsi.adapters.history.budget_repository import validate_target_month
            target_month = validate_target_month(target_month)
        except ValueError as exc:
            typer.echo(f"[!] Erro no mês alvo: {exc}")
            raise typer.Exit(code=1)
    from barsi.services.ofx_service import OFXParserService
    from barsi.adapters.factory import AdapterFactory
    resumos = OFXParserService.processar_diretorio_extratos(dir_path)
    if not resumos:
        typer.echo(f"[!] Nenhum extrato encontrado em '{dir_path}'")
        return

    # Persistência no SQLite via caller
    try:
        from barsi.adapters.history.budget_repository import BudgetRepository
        repo = BudgetRepository(settings.sqlite_db_path)
        reconciled_count = repo.reconcile_ofx_to_positions(resumos, target_month=target_month)
        if reconciled_count > 0:
            typer.echo(f"\n[✔] {reconciled_count} ativo(s) em carteira conciliados com o OFX (qtd_aporte -> qtd_antes)!")
        todas = [t for r in resumos.values() for t in r.transacoes]
        if todas:
            repo.persist_transacoes(todas)
        BUCKETS_PERSISTIR = {
            "Salário / Renda Principal":     lambda r: r.salario_entradas,
            "Proventos B3":                 lambda r: r.proventos_recebidos,
            "Aporte Ações/FIIs":            lambda r: r.compras_acoes_barsi,
            "Fatura Cartão Nubank":         lambda r: r.faturas_cartao,
            "Reserva / RDB":                lambda r: r.reserva_rdb,
            "Tributos & Taxas":             lambda r: r.tributos_e_taxas,
            "Compromisso Familiar / Moradia": lambda r: r.moradia_e_familia,
            "Cooperativa Ailos":            lambda r: r.cooperativa_ailos,
            "Despesas Variáveis":           lambda r: r.despesas_variaveis,
        }
        for mes, res in resumos.items():
            for categoria, getter in BUCKETS_PERSISTIR.items():
                val = getter(res)
                if val > 0:
                    repo.record_budget_entry(mes, categoria, val, source="ofx")
    except Exception as exc:
        logger.warning("persist_transacoes_failed", error=str(exc))

    sheets_adapter = AdapterFactory.create_sheets_adapter(settings)
    if hasattr(sheets_adapter, "sync_budget_manager"):
        sheets_adapter.sync_budget_manager(resumos)
        typer.echo("[✔] Orçamento sincronizado com o Google Sheets com base nas despesas do SQLite!")

@budget_app.command("audit")
def budget_audit(
    mes_ano: str = typer.Argument(..., help="Competência para auditoria no formato YYYY-MM (ex: '2026-10')")
):
    """Verifica integridade cruzada: transações dos extratos × budget_entries (conciliado)."""
    from barsi.adapters.history.budget_repository import BudgetRepository
    repo = BudgetRepository(settings.sqlite_db_path)

    INCOME_CATEGORIES = {
        "Salário / Renda Principal",
        "Proventos B3",
        "Rendimento NuConta",
        "Outras Entradas",
    }
    CATEGORY_MAPPING = {
        "Despesas Gerais": "Despesas Variáveis",
        "Transferência Familiar": "Compromisso Familiar / Moradia",
    }

    with repo._conn() as conn:
        # 1. Totalizações em budget_entries para o mês
        rows_be = conn.execute(
            """
            SELECT c.name as categoria, b.amount
              FROM budget_entries b
              JOIN expense_categories c ON c.id = b.category_id
             WHERE b.mes_ano = ?
            """,
            (mes_ano,)
        ).fetchall()
        soma_be = {r["categoria"]: round(float(r["amount"]), 2) for r in rows_be}

        # Fallback para recurring se não houver registros em budget_entries
        if not soma_be:
            soma_be = repo.get_all_expenses(mes_ano)

        # 2. Transações dos extratos
        rows_tx = conn.execute(
            """
            SELECT tipo, categoria, valor
              FROM transacoes
             WHERE mes_ano = ?
            """,
            (mes_ano,)
        ).fetchall()

    soma_tx: dict[str, float] = {}
    for r in rows_tx:
        raw_cat = r["categoria"]
        cat = CATEGORY_MAPPING.get(raw_cat, raw_cat)
        val = float(r["valor"])
        if cat in INCOME_CATEGORIES:
            if val > 0:
                soma_tx[cat] = round(soma_tx.get(cat, 0.0) + val, 2)
        else:
            if val < 0:
                soma_tx[cat] = round(soma_tx.get(cat, 0.0) + abs(val), 2)

    typer.echo("\n" + "=" * 80)
    typer.echo(f"   AUDITORIA DE INTEGRIDADE ORÇAMENTÁRIA — COMPETÊNCIA {mes_ano}   ")
    typer.echo("=" * 80)
    all_cats = sorted(set(soma_tx) | set(soma_be))
    if not all_cats:
        typer.echo(f"[!] Nenhum registro de extrato ou orçamento encontrado para o mês {mes_ano}.")
        typer.echo("=" * 80 + "\n")
        return

    typer.echo(f" {'STATUS':<6} | {'CATEGORIA':<34} | {'EXTRATOS':>12} | {'ORÇAMENTO':>12} | {'DELTA':>10}")
    typer.echo("-" * 80)
    total_delta = 0.0
    for cat in all_cats:
        tx = soma_tx.get(cat, 0.0)
        be = soma_be.get(cat, 0.0)
        delta = round(be - tx, 2)
        total_delta += abs(delta)
        status = "  ✓   " if abs(delta) < 0.05 else "  ⚠️  "
        typer.echo(f" {status} | {cat:<34} | R$ {tx:>9.2f} | R$ {be:>9.2f} | R$ {delta:>+7.2f}")
    typer.echo("=" * 80)
    if total_delta < 0.05:
        typer.echo(" [✔] 100% CONCILIADO — Nenhuma divergência significativa entre extratos e orçamento.\n")
    else:
        typer.echo(f" [!] Detectada divergência acumulada de R$ {total_delta:.2f} entre extratos e orçamento.\n")


keywords_app = typer.Typer(help="Gerenciamento de palavras-chave para classificação automática de extratos")
app.add_typer(keywords_app, name="keywords")

@keywords_app.command("list")
def keywords_list():
    """Lista todas as palavras-chave cadastradas para classificação de transações."""
    from barsi.adapters.history.budget_repository import BudgetRepository
    repo = BudgetRepository(settings.sqlite_db_path)
    kws = repo.get_keywords()
    typer.echo("\n" + "="*75)
    typer.echo("   PALAVRAS-CHAVE DE CLASSIFICAÇÃO AUTOMÁTICA (KEYWORD TRIE)   ")
    typer.echo("="*75)
    typer.echo(f" {'PRIO':<6} | {'PALAVRA-CHAVE':<24} | {'CATEGORIA':<26} | {'BUCKET':<10}")
    typer.echo("-" * 75)
    for kw, cat, bucket, prio in kws:
        typer.echo(f" {prio:<6} | {kw:<24} | {cat:<26} | {bucket:<10}")
    typer.echo("="*75 + "\n")

@keywords_app.command("add")
def keywords_add(
    keyword: str = typer.Argument(..., help="Palavra ou termo a identificar no extrato"),
    category: str = typer.Argument(..., help="Categoria atribuída (ex: 'Despesas Variáveis')"),
    bucket: str = typer.Option("variavel", "--bucket", help="Bucket: variavel | tributo | fixa | entrada | reserva | investimento"),
    priority: int = typer.Option(100, "--priority", help="Prioridade no casamento (maior = mais prioritário)")
):
    """Adiciona ou atualiza uma palavra-chave no banco de dados para classificação automática."""
    from barsi.adapters.history.budget_repository import BudgetRepository
    from barsi.services.ofx_service import OFXParserService
    repo = BudgetRepository(settings.sqlite_db_path)
    repo.upsert_keyword(keyword, category, bucket=bucket, priority=priority)
    OFXParserService.reload_keywords_from_db()
    typer.echo(f"[✔] Palavra-chave '{keyword.upper()}' associada à categoria '{category}' (prioridade {priority})!")

@keywords_app.command("remove")
def keywords_remove(
    keyword: str = typer.Argument(..., help="Palavra-chave a remover")
):
    """Remove uma palavra-chave do banco de dados."""
    from barsi.adapters.history.budget_repository import BudgetRepository
    from barsi.services.ofx_service import OFXParserService
    repo = BudgetRepository(settings.sqlite_db_path)
    removido = repo.delete_keyword(keyword)
    if removido:
        OFXParserService.reload_keywords_from_db()
        typer.echo(f"[✔] Palavra-chave '{keyword.upper()}' removida com sucesso!")
    else:
        typer.echo(f"[!] Palavra-chave '{keyword.upper()}' não encontrada no banco.")

@keywords_app.command("test")
def keywords_test(
    memo: str = typer.Argument(..., help="Texto ou descrição do extrato para testar classificação"),
    valor: float = typer.Option(-100.0, "--valor", help="Valor da transação (positivo=crédito, negativo=débito)"),
):
    """Testa qual categoria o classificador atribui a uma descrição de extrato."""
    from barsi.services.ofx_service import OFXParserService, _classify_transaction
    OFXParserService.reload_keywords_from_db()
    trie = OFXParserService._get_trie()
    tipo = "CREDIT" if valor > 0 else "DEBIT"
    cat, ticker = _classify_transaction(
        memo_upper=memo.upper(),
        valor=valor,
        tipo=tipo,
        titular_nomes=settings.titular_nomes,
        familiar_keywords=settings.familiar_keywords,
        trie=trie,
    )
    typer.echo("\n🔍 TESTE DE CLASSIFICAÇÃO:")
    typer.echo(f"   Memo analisado : '{memo}'")
    typer.echo(f"   Valor / Tipo   : R$ {valor:.2f} ({tipo})")
    typer.echo(f"   [✔] Categoria  : {cat.value}")
    if ticker:
        typer.echo(f"   [✔] Ticker     : {ticker}")
    typer.echo("")

notify_app = typer.Typer(help="Envio e teste de notificações proativas (Telegram e WhatsApp)")
app.add_typer(notify_app, name="notify")

@notify_app.command("test")
def notify_test(
    title: str = typer.Option("Teste de Notificação Barsi", "--title", help="Título do alerta"),
    message: str = typer.Option("Alerta de teste enviado pelo Sistema Barsi Quant IA.", "--msg", help="Corpo da mensagem"),
    level: str = typer.Option("info", "--level", help="Nível: info | alert | warn | success"),
):
    """Envia uma mensagem de teste para os canais de notificação configurados no .env."""
    import asyncio
    from barsi.adapters.factory import AdapterFactory
    from barsi.adapters.notifications import NoOpNotifier

    notifier = AdapterFactory.create_notification_adapter(settings)
    if isinstance(notifier, NoOpNotifier):
        typer.echo("\n[!] Nenhum canal de notificação está habilitado ou configurado no .env.")
        typer.echo("    Habilite BARSI_TELEGRAM_ALERTS_ENABLED=true ou BARSI_WHATSAPP_ALERTS_ENABLED=true.\n")
        return

    typer.echo(f"\n[+] Disparando notificação de teste ({level.upper()})...")
    ok = asyncio.run(notifier.notify(title=title, body=message, level=level))
    if ok:
        typer.echo("[✔] Notificação entregue com sucesso aos canais configurados!\n")
    else:
        typer.echo("[❌] Falha no envio. Verifique as credenciais no .env e a conectividade de rede.\n")

@notify_app.command("get-chat-id")
def notify_get_chat_id():
    """Consulta os updates do bot do Telegram para capturar o chat_id e salvar no .env."""
    import os
    import httpx
    import re
    token = settings.telegram_bot_token
    if not token:
        typer.echo("[!] BARSI_TELEGRAM_BOT_TOKEN não configurado no .env.")
        return

    url = f"https://api.telegram.org/bot{token}/getUpdates"
    typer.echo("\n[+] Consultando mensagens enviadas ao seu bot no Telegram...")
    try:
        resp = httpx.get(url, timeout=10.0)
        data = resp.json()
        results = data.get("result", [])
        if not results:
            bot_username = "seu_bot"
            try:
                me_resp = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=5.0).json()
                bot_username = me_resp.get("result", {}).get("username", "seu_bot")
            except Exception:
                pass
            typer.echo("\n[!] Nenhuma mensagem encontrada ainda!")
            typer.echo(f"    1. Abra o link do seu bot: https://t.me/{bot_username}")
            typer.echo("    2. Clique em 'Começar' ou envie '/start'")
            typer.echo("    3. Execute este comando novamente: python -m barsi notify get-chat-id\n")
            return

        last_update = results[-1]
        msg = last_update.get("message") or last_update.get("channel_post") or {}
        chat = msg.get("chat", {})
        chat_id = str(chat.get("id"))

        if not chat_id or chat_id == "None":
            typer.echo("[!] Não foi possível identificar o chat_id no retorno da API.\n")
            return

        typer.echo(f"[✔] Chat identificado com sucesso! ID: {chat_id}")

        # Atualiza ou insere BARSI_TELEGRAM_CHAT_ID no .env
        env_path = ".env" if os.path.exists(".env") else "barsi_quant_ia/.env"
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                content = f.read()
            if "BARSI_TELEGRAM_CHAT_ID=" in content:
                content = re.sub(r"BARSI_TELEGRAM_CHAT_ID=.*", f"BARSI_TELEGRAM_CHAT_ID={chat_id}", content)
            else:
                content += f"\nBARSI_TELEGRAM_CHAT_ID={chat_id}\n"
            with open(env_path, "w", encoding="utf-8") as f:
                f.write(content)
            typer.echo("[✔] BARSI_TELEGRAM_CHAT_ID salvo com segurança no seu arquivo .env local!")

        # Envia mensagem de boas-vindas teste
        from barsi.adapters.notifications import TelegramNotifier
        import asyncio
        notifier = TelegramNotifier(bot_token=token, chat_id=chat_id)
        typer.echo("[+] Enviando alerta de confirmação para o seu Telegram...")
        asyncio.run(notifier.notify("Barsi Quant IA Conectado!", "Seu bot de alertas proativos está 100% configurado e ativo.", level="success"))
        typer.echo("[✔] Alerta de teste entregue no seu Telegram!\n")
    except Exception as exc:
        typer.echo(f"[!] Erro ao consultar API do Telegram: {exc}\n")

@app.command("export-sheets")
def export_sheets_cli():
    """Exporta unidirecionalmente as posições e métricas do SQLite para o Google Sheets."""
    from barsi.adapters.history.budget_repository import BudgetRepository
    from barsi.adapters.factory import AdapterFactory
    repo = BudgetRepository(settings.sqlite_db_path)
    positions = repo.load_positions()
    if not positions:
        typer.echo("[!] Nenhuma posição encontrada no banco SQLite local.")
        return
    sheets = AdapterFactory.create_sheets_adapter(settings)
    asyncio.run(sheets.update_positions(positions, invalidate=True))
    typer.echo(f"[✔] {len(positions)} ativos exportados com sucesso para o Google Sheets!")

@app.command("export-xlsx")
def export_xlsx_cli(dest: str = "carteira_barsi_quant_ia.xlsx"):
    """Exporta as posições do SQLite para planilha Excel local (.xlsx)."""
    from barsi.adapters.history.budget_repository import BudgetRepository
    from barsi.adapters.sheets.xlsx_adapter import XLSXAdapter
    repo = BudgetRepository(settings.sqlite_db_path)
    positions = repo.load_positions()
    if not positions:
        typer.echo("[!] Nenhuma posição encontrada no banco SQLite local.")
        return
    adapter = XLSXAdapter(dest)
    asyncio.run(adapter.update_positions(positions))
    typer.echo(f"[✔] {len(positions)} ativos exportados para '{dest}' com sucesso!")

@app.command("history-sync")
def history_sync_cli():
    """Baixa o histórico diário real via YFinance para todos os ativos e recalcula a curva no SQLite."""
    from barsi.adapters.history.budget_repository import BudgetRepository
    repo = BudgetRepository(settings.sqlite_db_path)
    typer.echo("[+] Sincronizando cotações históricas diárias via YFinance...")
    count = repo.sync_yfinance_history()
    typer.echo(f"[✔] {count} pregões salvos na tabela price_history!")
    snapshots = repo.build_real_portfolio_snapshots()
    typer.echo(f"[✔] Curva patrimonial real recalculada com {len(snapshots)} meses históricos!\n")

@app.command("train-dss")
def train_dss_cli(
    db_path: Optional[str] = typer.Option(None, "--db", help="Path do SQLite (default: settings)"),
    output: str = typer.Option("memory/dss_weights.json", "--output"),
    use_system_data: bool = typer.Option(True, "--use-system/--no-system"),
):
    """Treina o modelo DSS com dataset base + feedbacks RLHF do sistema."""
    from barsi.training.train_dss import train_full_pipeline
    typer.echo("[+] Iniciando treinamento do modelo DSS (TinyMLP)...")
    metrics = train_full_pipeline(
        db_path=db_path or settings.sqlite_db_path,
        output_path=output,
        use_system_data=use_system_data,
    )
    typer.echo("[✔] Treinamento concluído com sucesso!")
    typer.echo(f"    - Exemplos de treino: {metrics['n_train']}, validação: {metrics['n_val']} (total: {metrics['total_examples']})")
    typer.echo(f"    - Acurácia na validação: {metrics['best_val_acc']:.1%}")
    typer.echo(f"    - Pesos salvos em: {output}")
    typer.echo("💡 Servidor em execução? Recarregue via: sudo systemctl restart barsi-api.service ou POST /api/dss/reload")

@app.command("clean-test-data")
def clean_test_data_cli(
    confirm: bool = typer.Option(False, "--yes", "-y", help="Pula a confirmação interativa"),
    db_path: Optional[str] = typer.Option(None, "--db", help="Path do SQLite (default: settings.sqlite_db_path)")
):
    """Remove dados operacionais de teste e reseta as sequências AUTOINCREMENT (sqlite_sequence)."""
    import sqlite3
    from barsi.adapters.history.budget_repository import BudgetRepository

    target_db = db_path or settings.sqlite_db_path

    if not confirm:
        typer.confirm(f"⚠️ Isso apagará dados transacionais do banco SQLite ({target_db}) e resetará os IDs. Continuar?", abort=True)

    repo = BudgetRepository(target_db)

    tabelas = [
        "positions",
        "transacoes",
        "dividends_received",
        "historico_analises",
        "portfolio_snapshots",
        "runs",
        "notification_log",
        "budget_entries",
        "custom_artifacts",
        "pending_sheets_writes",
        "sheets_positions_cache",
        "price_history",
    ]

    with repo._conn() as c:
        for tabela in tabelas:
            try:
                c.execute(f"DELETE FROM {tabela};")
            except sqlite3.OperationalError:
                pass
            try:
                c.execute("DELETE FROM sqlite_sequence WHERE name = ?;", (tabela,))
            except sqlite3.OperationalError:
                pass

    typer.echo("[✔] Dados limpos e sequências AUTOINCREMENT (sqlite_sequence) reiniciadas com sucesso!")

@app.command("send-monthly-closing")
def send_monthly_closing_cli(
    mes_ano: Optional[str] = typer.Option(None, "--mes-ano", help="Mês de referência YYYY-MM")
):
    """Gera e despacha o Fechamento Executivo Barsi via Telegram."""
    import asyncio
    from barsi.adapters.history.budget_repository import BudgetRepository
    from barsi.adapters.factory import AdapterFactory
    from barsi.services.monthly_closing_service import MonthlyClosingService

    repo = BudgetRepository(settings.sqlite_db_path)
    notifier = AdapterFactory.create_notification_adapter(settings)
    service = MonthlyClosingService(repo)

    async def _send():
        ok = await service.send_closing_via_telegram(notifier, mes_ano=mes_ano)
        if ok:
            typer.echo("[✔] Fechamento mensal despachado com sucesso via Telegram!")
        else:
            typer.echo("[!] Falha ao despachar fechamento mensal via Telegram.")

    asyncio.run(_send())

@app.command("test-telegram")
def test_telegram_cli(
    msg: str = typer.Option("Teste de conectividade Barsi Quant IA", "--msg")
):
    """Envia uma mensagem de teste para o Telegram configurado no .env."""
    import asyncio
    from barsi.adapters.factory import AdapterFactory

    notifier = AdapterFactory.create_notification_adapter(settings)
    async def _send():
        ok = await notifier.notify(title="Teste de Conectividade", body=msg, level="success")
        if ok:
            typer.echo("[✔] Mensagem enviada com sucesso para o Telegram!")
        else:
            typer.echo("[!] Erro no envio para o Telegram. Verifique BARSI_TELEGRAM_BOT_TOKEN e BARSI_TELEGRAM_CHAT_ID.")

    asyncio.run(_send())

@app.command("tvbox-headless")
def tvbox_headless_cli(
    ip: Optional[str] = typer.Option(None, "--ip"),
    user: Optional[str] = typer.Option(None, "--user"),
    password: Optional[str] = typer.Option(None, "--pass")
):
    """Remove a interface gráfica (X11/LightDM/Desktop) da TV Box para liberar memória RAM."""
    import getpass, paramiko

    target_ip = ip or settings.tvbox_ip
    target_user = user or settings.tvbox_user
    target_pass = password or settings.tvbox_pass or getpass.getpass(f"Senha SSH para {target_user}@{target_ip}: ")

    typer.echo(f"\n[+] Conectando na TV Box ({target_user}@{target_ip}) para remover ambiente gráfico...")
    try:
        ssh = _create_tvbox_ssh_client(target_ip, target_user, target_pass, timeout=8)

        def run_sudo(cmd: str):
            out, _, _ = _exec_sudo_ssh(ssh, cmd, target_pass)
            return out

        typer.echo("    - Definindo boot padrão para modo console headless (multi-user.target)...")
        run_sudo("systemctl set-default multi-user.target")
        typer.echo("    - Parando serviços gráficos (lightdm, gdm, nodm)...")
        run_sudo("systemctl stop lightdm gdm3 nodm 2>/dev/null || true")
        run_sudo("systemctl disable lightdm gdm3 nodm 2>/dev/null || true")
        typer.echo("[✔] Interface gráfica desativada com sucesso! Memória RAM otimizada para o Barsi Quant.")
    except Exception as exc:
        typer.echo(f"[!] Falha: {exc}")
    finally:
        ssh.close()

@app.command("radar-screening")
def radar_screening_cli(
    margem_min: float = typer.Option(20.0, "--margem", help="Margem de segurança mínima percentual"),
    notify: bool = typer.Option(True, "--notify/--no-notify", help="Dispara notificação via Telegram/WhatsApp"),
):
    """Screening ampliado de ativos líquidos da B3 no radar B.E.S.T. com Margem >= 20%."""
    import asyncio
    from barsi.adapters.factory import AdapterFactory
    from barsi.services.radar_screening_service import RadarScreeningService
    from barsi.adapters.history.budget_repository import BudgetRepository

    market = AdapterFactory.create_market_adapter(settings)
    notifier = AdapterFactory.create_notification_adapter(settings) if notify else None
    repo = BudgetRepository(settings.sqlite_db_path)

    async def _screen():
        typer.echo(f"[+] Iniciando screening ampliado de ativos da B3 (margem >= {margem_min:.0f}%)...")
        res = await RadarScreeningService.execute_and_notify(
            market_adapter=market,
            notifier=notifier,
            repo=repo,
            margem_min=margem_min,
            force=True
        )
        total = res.get("total_oportunidades", 0)
        if total > 0:
            typer.echo(f"[✔] Encontradas {total} oportunidades no radar B3!")
            for op in res.get("oportunidades", []):
                tag = " (na carteira)" if op.get("na_carteira") else ""
                typer.echo(f"   • {op['ticker']:<6} ({op['setor']}){tag}: R$ {op['preco_atual']:>6.2f} (Teto R$ {op['preco_teto']:>6.2f} | Margem +{op['margem_seguranca']:>5.1f}%)")
        else:
            typer.echo(f"[i] Nenhuma oportunidade com margem >= {margem_min:.0f}% no momento.")

    asyncio.run(_screen())

@app.command("rebalanceamento")
def rebalanceamento_cli(
    max_concentracao: float = typer.Option(35.0, "--max-setor", help="Limite prudencial de concentração por setor (%)"),
    notify: bool = typer.Option(False, "--notify/--no-notify", help="Dispara alerta se houver concentração excessiva"),
):
    """Diagnóstico de concentração setorial e diretrizes de rebalanceamento passivo B.E.S.T."""
    import asyncio
    from barsi.api.common import get_canonical_positions
    from barsi.services.portfolio_balance_service import PortfolioBalanceService
    from barsi.adapters.factory import AdapterFactory
    from barsi.adapters.history.budget_repository import BudgetRepository

    async def _diag():
        positions = await get_canonical_positions()
        analise = PortfolioBalanceService.analyze_sector_allocation(positions, max_concentration=max_concentracao)
        typer.echo("\n" + "=" * 65)
        typer.echo("    DIAGNÓSTICO SETORIAL & CONCENTRAÇÃO B.E.S.T. (BARSI)    ")
        typer.echo("=" * 65)
        typer.echo(f"Patrimônio Total Analisado: R$ {analise['patrimonio_total']:,.2f}")
        typer.echo(f"Teto Máximo por Setor     : {analise['concentracao_maxima']:.0f}%\n")

        for s in analise["setores"]:
            alerta = " [!] HIPERCONCENTRADO" if s["percentual"] > max_concentracao else ""
            best_tag = "B.E.S.T." if s["is_best"] else "Outros"
            typer.echo(f"• {s['setor']:<15} ({best_tag:<6}): {s['percentual']:>5.1f}% | R$ {s['valor_total']:>10.2f}{alerta}")

        typer.echo(f"\n💡 DIRETRIZ: {analise['recomendacao']}")

        if notify and analise.get("tem_alerta"):
            notifier = AdapterFactory.create_notification_adapter(settings)
            repo = BudgetRepository(settings.sqlite_db_path)
            await PortfolioBalanceService.check_and_notify_imbalance(positions, notifier, repo, force=True)
            typer.echo("[✔] Alerta de concentração disparado via notificador!")

    asyncio.run(_diag())

@app.command("wrapped")
def wrapped_cli(
    ano: Optional[int] = typer.Option(None, "--ano", help="Ano da retrospectiva (ex: 2026)"),
    save_img: bool = typer.Option(False, "--img", help="Gera e salva imagem PNG no formato Stories/WhatsApp"),
    out_dir: str = typer.Option(".", "--out", help="Pasta de saída para a imagem gerada"),
):
    """Gera o Barsi Wrapped (Retrospectiva Anual de Dividendos e Conquistas)."""
    import asyncio
    from datetime import datetime
    from barsi.api.common import get_canonical_positions
    from barsi.services.wrapped_service import WrappedService
    from barsi.services.wrapped_image_service import WrappedImageService
    from barsi.adapters.history.budget_repository import BudgetRepository

    ano_alvo = ano or (datetime.now().year - 1 if datetime.now().month == 1 else datetime.now().year)

    async def _wrapped():
        repo = BudgetRepository(settings.sqlite_db_path)
        positions = await get_canonical_positions()
        data = WrappedService.get_annual_retrospective(ano_alvo, repo, positions)
        card = WrappedService.generate_telegram_card(data)
        typer.echo(card)

        if save_img:
            img_bytes = WrappedImageService.generate_image_bytes(data)
            if img_bytes:
                out_path = Path(out_dir) / f"barsi_wrapped_{ano_alvo}.png"
                out_path.write_bytes(img_bytes)
                typer.echo(f"\n[✔] Card visual PNG salvo com sucesso em: {out_path.resolve()}")
            else:
                typer.echo("\n[!] Falha ao gerar imagem visual (Pillow indisponível ou erro na renderização).")

    asyncio.run(_wrapped())

@app.command("import-b3")
def import_b3(
    file_path: Path = typer.Argument(..., help="Caminho do arquivo Excel de custódia da Área do Investidor da B3 (.xlsx)"),
):
    """Importa e concilia a custódia oficial da Área do Investidor da B3 (.xlsx) para o SQLite canônico."""
    from barsi.services.b3_custodia_service import B3CustodiaService
    from barsi.adapters.history.budget_repository import BudgetRepository

    if not file_path.exists():
        typer.echo(f"[-] Arquivo não encontrado: {file_path}")
        raise typer.Exit(code=1)

    repo = BudgetRepository(settings.sqlite_db_path)
    service = B3CustodiaService(repo)
    typer.echo(f"[+] Lendo custódia da B3 em: {file_path}...")
    res = service.sync_custodia_to_sqlite(file_path)
    typer.echo(f"[✔] {res['message']}")
    typer.echo(f"    Patrimônio apurado: R$ {res['patrimonio_total']:,.2f}")
    for at in res.get("ativos", []):
        typer.echo(f"    • {at['ticker']:<7} ({at['setor']:<14}): {at['qtd']:<5} cotas @ R$ {at['preco']:<6.2f} [{at['status']}]")

if __name__ == "__main__":
    app()

