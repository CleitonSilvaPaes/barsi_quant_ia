"""Backend lite embutido no celular (Chaquopy, interface inteira).

O mesmo backend Python da TV Box roda em 127.0.0.1 dentro do app e
serve a mesma interface web. O celular continua replica: nunca vira
primario. Coleta, scan das 9h, treino de ML e escrita autoritativa
seguem na TV Box; aqui entram leitura do snapshot materializado,
calculo local, simulador/curso e a fila de eventos que sincroniza
no retorno.

Perfil lite: pandas, numpy, sklearn, yfinance, boto3, gspread,
openpyxl, Pillow, pypdf, diskcache e typer ficam FORA do APK. Os
modulos pesados sao substituidos por stubs que levantam erro claro
se alguma rota tentar usa-los (exportar planilha, cotacao ao vivo,
coleta): a tela degrada declarando indisponivel, sem fingir que
funciona. psutil ganha stub funcional minimo (telemetria local).
"""
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import types

MODULOS_FORA_DO_LITE = (
    "pandas", "numpy", "sklearn", "yfinance", "boto3", "botocore",
    "gspread", "openpyxl", "PIL", "pypdf", "diskcache", "typer",
    "curl_cffi", "paramiko",
)


class _StubIndisponivel(types.ModuleType):
    """Modulo falso: importar passa, usar levanta erro declarado."""

    def __getattr__(self, nome):
        if nome.startswith("__"):
            raise AttributeError(nome)
        # Atributos ja instalados no stub (ex.: diskcache.Cache).
        if nome in self.__dict__:
            return self.__dict__[nome]
        raise RuntimeError(
            f"{self.__name__}.{nome} indisponivel no perfil lite do "
            "celular; esta funcao roda na TV Box (primario).")


def _stub_psutil():
    mod = types.ModuleType("psutil")

    class _Mem:
        total = 0
        available = 0
        percent = 0.0
        used = 0

    class _Proc:
        def memory_info(self):
            return types.SimpleNamespace(rss=0, vms=0)

        def cpu_percent(self, interval=None):
            return 0.0

    mod.virtual_memory = lambda: _Mem()
    mod.swap_memory = lambda: _Mem()
    mod.cpu_percent = lambda interval=None: 0.0
    mod.cpu_count = lambda logical=True: os.cpu_count() or 1
    mod.Process = lambda pid=None: _Proc()
    mod.disk_usage = lambda path="/": types.SimpleNamespace(
        total=0, used=0, free=0, percent=0.0)
    mod.boot_time = lambda: 0.0
    return mod


def instalar_stubs():
    """Instala stubs dos modulos pesados antes de importar o app."""
    for nome in MODULOS_FORA_DO_LITE:
        if nome not in sys.modules:
            sys.modules[nome] = _StubIndisponivel(nome)
    # Submodulos importados no topo de alguns adapters.
    styles = types.ModuleType("openpyxl.styles")

    class _Estilo:
        def __init__(self, *a, **kw):
            pass

    styles.Font = _Estilo
    styles.Alignment = _Estilo
    styles.PatternFill = _Estilo
    styles.Border = _Estilo
    styles.Side = _Estilo
    sys.modules.setdefault("openpyxl.styles", styles)
    if "psutil" not in sys.modules:
        sys.modules["psutil"] = _stub_psutil()
    # gspread: a excecao e referenciada em except; precisa ser classe.
    gspread = sys.modules.get("gspread")
    if isinstance(gspread, _StubIndisponivel):
        gspread.SpreadsheetNotFound = type("SpreadsheetNotFound", (Exception,), {})
    diskcache = sys.modules.get("diskcache")
    if isinstance(diskcache, _StubIndisponivel):
        diskcache.Cache = type("Cache", (), {
            "__init__": lambda self, *a, **kw: (_ for _ in ()).throw(
                RuntimeError("diskcache indisponivel no perfil lite"))})


def materializar_snapshot(db_path, snapshot, user_id=1):
    """Grava o snapshot do primario no banco local do aparelho.

    Substitui posicoes, proventos anunciados/recebidos, alertas,
    caixa e aporte pelos valores do snapshot, declarando a idade
    (gerado_em) numa tabela propria. Nao toca em transacoes, fila
    de eventos nem no banco do simulador: escrita offline continua
    na fila idempotente e sobe no retorno.
    """
    from barsi.adapters.history.budget_repository import BudgetRepository

    # Snapshot inconsistente nao apaga o banco local: patrimonio
    # declarado sem posicao e copia quebrada, nao carteira vazia.
    resumo = snapshot.get("resumo") or {}
    if (float(resumo.get("patrimonio_bolsa") or 0) > 0
            and not snapshot.get("posicoes")):
        raise ValueError(
            "snapshot inconsistente: patrimonio sem posicoes")
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    BudgetRepository(db_path, user_id=user_id)  # garante schema local
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS mobile_snapshot_meta ("
            "id INTEGER PRIMARY KEY CHECK (id = 1), gerado_em TEXT,"
            " recebido_em TEXT DEFAULT (datetime('now')))")
        conn.execute("DELETE FROM positions")
        for p in snapshot.get("posicoes") or []:
            conn.execute(
                "INSERT OR REPLACE INTO positions (ticker, empresa, setor,"
                " qtd_antes, qtd_aporte, preco_atual, div_proj, preco_teto,"
                " margem_seguranca, custo_medio, user_id)"
                " VALUES (?,?,?,?,0,?,?,?,?,?,?)",
                (p.get("ticker"), p.get("empresa"), p.get("setor"),
                 int(p.get("qtd") or 0), float(p.get("preco") or 0),
                 float(p.get("div_proj") or 0),
                 float(p.get("preco_teto") or 0),
                 float(p.get("margem_seguranca") or 0),
                 float(p.get("custo_medio") or 0), user_id))
        conn.execute("DELETE FROM proventos_anunciados")
        for a in snapshot.get("proventos_anunciados") or []:
            conn.execute(
                "INSERT OR IGNORE INTO proventos_anunciados (ticker, tipo,"
                " valor_por_acao, data_com, data_pagamento, fonte)"
                " VALUES (?,?,?,?,?,?)",
                (a.get("ticker"), a.get("tipo") or "dividendo",
                 float(a.get("valor_por_acao") or 0), a.get("data_com"),
                 a.get("data_pagamento"), a.get("fonte") or "snapshot"))
        conn.execute("DELETE FROM dividends_received")
        for r in snapshot.get("proventos_recebidos") or []:
            data = str(r.get("data_pagamento") or "")[:10]
            if len(data) != 10:
                continue
            conn.execute(
                "INSERT INTO dividends_received (ticker, data_pagamento,"
                " mes_ano, valor_total, valor_por_cota, quantidade, tipo,"
                " fonte, user_id) VALUES (?,?,?,?,?,?,?,?,?)",
                (r.get("ticker"), data, data[:7],
                 float(r.get("valor_total") or 0),
                 float(r.get("valor_por_cota") or 0),
                 int(r.get("quantidade") or 0),
                 r.get("tipo") or "DIVIDENDO", r.get("fonte") or "snapshot",
                 user_id))
        conn.execute("DELETE FROM thesis_alerts")
        for a in snapshot.get("alertas_ativos") or []:
            conn.execute(
                "INSERT INTO thesis_alerts (ticker, risk_type, severity,"
                " headline, snippet, source, user_id, active, created_at)"
                " VALUES (?,?,?,?,?,'snapshot',?,1,?)",
                (a.get("ticker") or "", a.get("tipo") or "",
                 a.get("severidade") or "", a.get("titulo") or "",
                 a.get("detalhe") or "", user_id, a.get("criado_em")))
        if resumo.get("caixa") is not None:
            conn.execute("DELETE FROM saldo_caixa_registros WHERE user_id=?",
                         (user_id,))
            conn.execute(
                "INSERT INTO saldo_caixa_registros (user_id, data, valor,"
                " fonte, nota) VALUES (?, ?, ?, 'snapshot', ?)",
                (user_id,
                 str(resumo.get("caixa_data_base") or "2000-01-01")[:10],
                 float(resumo["caixa"]), resumo.get("caixa_nota")))
        if resumo.get("aporte_mensal") is not None:
            conn.execute("DELETE FROM aporte_mensal_config WHERE user_id=?",
                         (user_id,))
            conn.execute(
                "INSERT INTO aporte_mensal_config (user_id, valor,"
                " vigencia_inicio, nota) VALUES (?, ?, ?, 'snapshot')",
                (user_id, float(resumo["aporte_mensal"]),
                 str(resumo.get("aporte_vigencia_inicio")
                     or "2000-01-01")[:10]))
            prog = resumo.get("aporte_programado") or {}
            if prog.get("valor") is not None and prog.get("vigencia_inicio"):
                conn.execute(
                    "INSERT INTO aporte_mensal_config (user_id, valor,"
                    " vigencia_inicio, nota) VALUES (?, ?, ?, 'snapshot')",
                    (user_id, float(prog["valor"]),
                     str(prog["vigencia_inicio"])[:10]))
        conn.execute(
            "INSERT OR REPLACE INTO mobile_snapshot_meta (id, gerado_em)"
            " VALUES (1, ?)", (snapshot.get("gerado_em"),))
        conn.commit()
    return {"posicoes": len(snapshot.get("posicoes") or []),
            "gerado_em": snapshot.get("gerado_em")}


def _garantir_usuario_local(db_path):
    """Usuario da sessao local do aparelho.

    Com replica guardada, a sessao e do usuario do primario que veio
    na copia (mesmo id das posicoes; a copia nao traz senha nem TOTP,
    e quem autentica aqui e o token do aparelho). Sem replica ainda,
    cria o usuario local com senha aleatoria que nunca sai daqui.
    """
    from barsi.adapters.history.user_repository import UserRepository

    repo = UserRepository(db_path)
    try:
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM usuarios ORDER BY"
                " CASE WHEN role='admin' THEN 0 ELSE 1 END, id"
                " LIMIT 1").fetchone()
            if row:
                return dict(row)
    except sqlite3.Error:
        pass
    repo.create_user("local", secrets.token_urlsafe(32), role="admin")
    return repo.get_by_username("local")


def caminho_fila(db_path):
    """Fila de eventos em arquivo proprio, ao lado da replica.

    A replica e substituida a cada sincronizacao; a fila pendente
    nao pode morar dentro dela, ou lancamento offline sumiria na
    troca da copia antes de subir ao primario.
    """
    return os.path.join(
        os.path.dirname(os.path.abspath(db_path)), "barsi_fila.db")


def _migrar_fila_legada(db_path):
    """Copia a fila que morava no banco local antigo, se houver."""
    fila = caminho_fila(db_path)
    if os.path.abspath(fila) == os.path.abspath(db_path):
        return
    try:
        pendentes = listar_fila_pendente(db_path)
    except sqlite3.Error:
        return
    if pendentes:
        registrar_fila_pendente(fila, pendentes)


def criar_app_local(db_path, token_local):
    """App FastAPI completo atras de token local do aparelho.

    O servidor escuta so 127.0.0.1. O token, gerado pelo app e
    guardado so no aparelho, e trocado uma vez por cookie de sessao
    local em /__mobile_auth; sem ele, nenhuma rota responde.
    """
    instalar_stubs()
    os.environ["BARSI_SQLITE_DB_PATH"] = db_path
    os.environ["BARSI_ENV"] = "mobile-lite"
    from fastapi import Request
    from fastapi.responses import JSONResponse, RedirectResponse

    from barsi.api.common import invalidate_canonical_positions_cache
    from barsi.api.http import app
    from barsi.config import settings
    from barsi.infra.security import create_session_token

    # Aponta o app inteiro para a replica guardada, sem depender da
    # ordem de importacao: settings e singleton lido na importacao
    # de barsi.config, e a variavel de ambiente acima so vale se a
    # config ainda nao tiver sido importada neste processo. Sem
    # isto o lite lia o banco padrao vazio e o cockpit zerava (ou a
    # sessao local era recusada como usuario inexistente) mesmo com
    # a replica sincronizada no aparelho.
    settings.sqlite_db_path = db_path
    invalidate_canonical_positions_cache()

    estado = {"usuario": _garantir_usuario_local(db_path),
              "db_path": db_path}
    _migrar_fila_legada(db_path)

    @app.get("/__mobile_auth")
    def mobile_auth(request: Request):
        token = request.query_params.get("token") or ""
        if not hmac.compare_digest(token, token_local):
            return JSONResponse({"erro": "token local invalido"}, status_code=403)
        usuario = estado["usuario"]
        sessao = create_session_token(
            int(usuario["id"]), usuario["username"], usuario["role"],
            settings.secret_key,
            session_version=usuario.get("session_version", 1))
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie("barsi_session", sessao, httponly=True,
                        samesite="lax", path="/")
        resp.set_cookie("barsi_origem", "local", samesite="lax", path="/")
        return resp

    @app.get("/api/mobile/origem")
    def mobile_origem():
        gerado_em = None
        versao = None
        for tabela in ("replica_meta", "mobile_snapshot_meta"):
            try:
                with sqlite3.connect(db_path) as conn:
                    row = conn.execute(
                        f"SELECT gerado_em FROM {tabela} WHERE id=1"
                    ).fetchone()
                    if row and row[0]:
                        gerado_em = row[0]
                        break
            except sqlite3.Error:
                continue
        try:
            with sqlite3.connect(db_path) as conn:
                row = conn.execute(
                    "SELECT versao FROM replica_meta WHERE id=1"
                ).fetchone()
                versao = row[0] if row else None
        except sqlite3.Error:
            pass
        return {"origem": "servidor_local", "perfil": "lite",
                "snapshot_gerado_em": gerado_em,
                "replica_gerado_em": gerado_em,
                "replica_versao": versao,
                "fora_do_lite": list(MODULOS_FORA_DO_LITE)}

    @app.post("/api/mobile/replica/recarregar")
    async def mobile_replica_recarregar(request: Request):
        """Aponta o servidor local para a replica recem-baixada.

        O app troca o arquivo de forma atomica e chama aqui; as
        proximas requisicoes leem a copia nova sem reiniciar o
        processo. So o token do aparelho autoriza.
        """
        if not hmac.compare_digest(
                request.headers.get("x-barsi-token-local") or "", token_local):
            return JSONResponse({"erro": "token local invalido"},
                                status_code=403)
        dados = await request.json()
        novo = str(dados.get("db_path") or "")
        if not novo or not os.path.exists(novo):
            return JSONResponse({"erro": "replica nao encontrada"},
                                status_code=422)
        estado["db_path"] = novo
        estado["usuario"] = _garantir_usuario_local(novo)
        os.environ["BARSI_SQLITE_DB_PATH"] = novo
        settings.sqlite_db_path = novo
        invalidate_canonical_positions_cache()
        return {"ok": True, "usuario_id": int(estado["usuario"]["id"])}

    @app.get("/api/mobile/fila")
    def mobile_fila(request: Request):
        if not hmac.compare_digest(
                request.headers.get("x-barsi-token-local") or "", token_local):
            return JSONResponse({"erro": "token local invalido"},
                                status_code=403)
        return {"eventos": listar_fila_pendente(caminho_fila(db_path))}

    @app.post("/api/mobile/fila/ack")
    async def mobile_fila_ack(request: Request):
        if not hmac.compare_digest(
                request.headers.get("x-barsi-token-local") or "", token_local):
            return JSONResponse({"erro": "token local invalido"},
                                status_code=403)
        dados = await request.json()
        return {"confirmados": confirmar_fila(
            caminho_fila(db_path), dados.get("uuids") or [])}

    @app.middleware("http")
    async def _trava_token_local(request, call_next):
        caminho = request.url.path
        if caminho in ("/__mobile_auth", "/health", "/api/mobile/origem",
                       "/api/mobile/fila", "/api/mobile/fila/ack",
                       "/api/mobile/replica/recarregar"):
            return await call_next(request)
        cookie = request.cookies.get("barsi_session") or ""
        if not cookie:
            return JSONResponse(
                {"erro": "servidor local exige autenticacao do aparelho"},
                status_code=401)
        # Celular nunca vira primario: escrita autoritativa espera a
        # TV Box. Liberados: simulador/curso (banco isolado), fila de
        # eventos (sobe idempotente no retorno) e login local.
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            liberado = caminho.startswith((
                "/api/trader-sim", "/api/sync/eventos", "/login",
                "/api/mobile/"))
            if not liberado:
                return JSONResponse(
                    {"erro": "escrita autoritativa so na TV Box "
                             "(primario); offline use o lancamento "
                             "rapido, que entra na fila e sincroniza "
                             "no retorno"},
                    status_code=409)
            if caminho == "/api/sync/eventos":
                corpo = await request.body()
                try:
                    eventos = (json.loads(corpo or b"{}")
                               .get("eventos") or [])
                    registrar_fila_pendente(caminho_fila(db_path), eventos)
                except Exception:
                    pass
        resp = await call_next(request)
        resp.headers["X-Barsi-Origem"] = "servidor-local"
        return resp

    return app


def _garantir_fila(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS mobile_fila_pendente ("
        "uuid TEXT PRIMARY KEY, evento_json TEXT NOT NULL,"
        " criado_em TEXT DEFAULT (datetime('now')))")


def registrar_fila_pendente(db_path, eventos):
    """Guarda eventos offline para subir ao primario no retorno."""
    gravados = 0
    with sqlite3.connect(db_path) as conn:
        _garantir_fila(conn)
        for ev in eventos or []:
            if not isinstance(ev, dict) or not ev.get("uuid"):
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO mobile_fila_pendente"
                " (uuid, evento_json) VALUES (?, ?)",
                (str(ev["uuid"]), json.dumps(ev)))
            gravados += cur.rowcount
        conn.commit()
    return gravados


def listar_fila_pendente(db_path):
    with sqlite3.connect(db_path) as conn:
        _garantir_fila(conn)
        rows = conn.execute(
            "SELECT evento_json FROM mobile_fila_pendente"
            " ORDER BY criado_em, uuid").fetchall()
    return [json.loads(r[0]) for r in rows]


def confirmar_fila(db_path, uuids):
    """Remove da fila o que o primario confirmou aplicado/duplicado."""
    with sqlite3.connect(db_path) as conn:
        _garantir_fila(conn)
        removidos = 0
        for u in uuids or []:
            cur = conn.execute(
                "DELETE FROM mobile_fila_pendente WHERE uuid=?", (str(u),))
            removidos += cur.rowcount
        conn.commit()
    return removidos


def iniciar(db_path, token_local, porta=8765, snapshot_json=None):
    """Sobe o backend lite em 127.0.0.1; chamado pelo app Android."""
    if snapshot_json:
        try:
            materializar_snapshot(db_path, json.loads(snapshot_json))
        except Exception:
            pass  # snapshot ruim nao impede o servidor local de subir
    app = criar_app_local(db_path, token_local)
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(porta), log_level="warning")


def aplicar_snapshot_arquivo(db_path, caminho_snapshot):
    """Materializa snapshot salvo pelo app (cache-first).

    Garante o usuario local antes e grava no id dele: posicao em
    user_id diferente do logado some da tela (cockpit zerado).
    """
    usuario = _garantir_usuario_local(db_path)
    with open(caminho_snapshot, encoding="utf-8") as fh:
        return materializar_snapshot(
            db_path, json.load(fh), user_id=int(usuario["id"]))


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()
