"""API HTTP & Painel Web Interativo do Ecossistema Barsi Quant IA.

Ponto de entrada FastAPI, configuração de middlewares de segurança (CSP, CSRF, GZip),
arquivos estáticos e inclusão dos roteadores modulares (routers/*.py).
"""
import os
import hashlib
import secrets
import urllib.parse
from contextlib import asynccontextmanager
import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from barsi.config import settings
from barsi.infra.logging import logger
from barsi.infra.security import (
    generate_csrf_token, verify_csrf_token, decode_session_token,
    create_session_token, SESSION_TTL_SEC, SESSION_ABSOLUTE_SEC,
    SESSION_RENEW_WINDOW_SEC,
)

from barsi.domain.models import Position
from barsi.adapters.factory import AdapterFactory
from barsi.adapters.history.user_repository import UserRepository
from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.services.sync_service import SyncService
from barsi.services.ofx_service import OFXParserService
from barsi.services.b3_custodia_service import B3CustodiaService
from barsi.services.drip_service import DripService
from barsi.services.monthly_closing_service import MonthlyClosingService
from barsi.services.early_warning_service import EarlyWarningService
from barsi.services.snowball_backtest_service import SnowballBacktestService

from barsi.api.common import (
    START_TIME,
    LAST_RUN_SUMMARY,
    STATIC_DIR,
    TEMPLATES_DIR,
    CSRF_EXEMPT_PATHS,
    _user_repo_cache,
    _canonical_positions_cache,
    _benchmarks_cache,
    _benchmarks_cache_time,
    _last_telemetry_cache,
    _last_telemetry_time,
    _login_attempts,
    LOGIN_RATE_LIMIT_MAX,
    LOGIN_RATE_LIMIT_WINDOW,
    EditItem,
    CategoryRequest,
    UpdateTransacaoRequest,
    TransacaoFeedbackRequest,
    DividendItem,
    TotpConfirmRequest,
    SchedulerUpdate,
    NotifPrefUpdate,
    SaveEditsRequest,
    FeedbackRequest,
    FeedbackBatchItem,
    FeedbackBatchRequest,
    NewUserRequest,
    UpdateUserPasswordRequest,
    ChangePasswordRequest,
    UpdateUserEmailRequest,
    UpdateEmailRequest,
    ArtifactCreateRequest,
    GoalCreateRequest,
    GoalUpdateRequest,
    DripSimulateRequest,
    DripApplyItem,
    DripApplyRequest,
    SnowballSimulateRequest,
    is_request_secure,
    set_barsi_cookie,
    _cleanup_login_attempts,
    _get_client_ip,
    get_user_repo,
    get_sync_service,
    get_user_budget_repo,
    invalidate_canonical_positions_cache,
    get_canonical_positions,
    get_current_user,
    require_role_action,
    get_cached_system_telemetry,
    render_page,
    get_or_create_session_csrf,
)
from barsi.api.routers import (
    pages_router,
    auth_router,
    carteira_router,
    budget_router,
    analytics_router,
    admin_router,
    scheduler_router,
    artifacts_router,
    insights_router,
    telegram_router,
    wrapped_router,
    ws_router,
    sync_router,
    trader_sim_router,
    send_telegram_message,
)

_telegram_run_lock = False

__all__ = [
    "app",
    "lifespan",
    "security",
    "_telegram_run_lock",
    "START_TIME",
    "LAST_RUN_SUMMARY",
    "STATIC_DIR",
    "TEMPLATES_DIR",
    "CSRF_EXEMPT_PATHS",
    "_user_repo_cache",
    "_canonical_positions_cache",
    "_benchmarks_cache",
    "_benchmarks_cache_time",
    "_last_telemetry_cache",
    "_last_telemetry_time",
    "_login_attempts",
    "LOGIN_RATE_LIMIT_MAX",
    "LOGIN_RATE_LIMIT_WINDOW",
    "EditItem",
    "CategoryRequest",
    "UpdateTransacaoRequest",
    "TransacaoFeedbackRequest",
    "DividendItem",
    "TotpConfirmRequest",
    "SchedulerUpdate",
    "NotifPrefUpdate",
    "SaveEditsRequest",
    "FeedbackRequest",
    "FeedbackBatchItem",
    "FeedbackBatchRequest",
    "NewUserRequest",
    "UpdateUserPasswordRequest",
    "ChangePasswordRequest",
    "UpdateUserEmailRequest",
    "UpdateEmailRequest",
    "ArtifactCreateRequest",
    "GoalCreateRequest",
    "GoalUpdateRequest",
    "DripSimulateRequest",
    "DripApplyItem",
    "DripApplyRequest",
    "SnowballSimulateRequest",
    "is_request_secure",
    "set_barsi_cookie",
    "_cleanup_login_attempts",
    "_get_client_ip",
    "get_user_repo",
    "get_sync_service",
    "get_user_budget_repo",
    "invalidate_canonical_positions_cache",
    "get_canonical_positions",
    "get_current_user",
    "require_role_action",
    "get_cached_system_telemetry",
    "render_page",
    "send_telegram_message",
    "Position",
    "AdapterFactory",
    "UserRepository",
    "BudgetRepository",
    "SyncService",
    "OFXParserService",
    "B3CustodiaService",
    "DripService",
    "MonthlyClosingService",
    "EarlyWarningService",
    "SnowballBacktestService",
]

@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.secret_key_is_ephemeral:
        logger.warning(
            "secret_key_ephemeral_generated",
            hint="Defina BARSI_SECRET_KEY (>=32 caracteres) no .env para manter sessões válidas entre reinicializações."
        )
    if settings.telegram_bot_token and not (settings.telegram_webhook_secret or "").strip():
        logger.warning(
            "telegram_webhook_secret_missing",
            hint="Configure BARSI_TELEGRAM_WEBHOOK_SECRET e secret_token no setWebhook para proteção extra contra spoofing."
        )
    yield

app = FastAPI(title="Barsi Quant IA - Web Suite", version="2.0.0", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1000)
security = HTTPBearer(auto_error=False)

os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

@app.middleware("http")
async def csrf_protection_middleware(request: Request, call_next):
    """Valida tokens CSRF em requisições de alteração de estado autenticadas via cookies."""
    if settings.csrf_enabled and request.method in ("POST", "PUT", "DELETE", "PATCH"):
        path = request.url.path
        if path not in CSRF_EXEMPT_PATHS:
            session_token = request.cookies.get("barsi_session")
            if session_token:
                csrf_token = (
                    request.headers.get("X-CSRF-Token")
                    or request.headers.get("X-CSRFToken")
                )
                if not csrf_token and "application/x-www-form-urlencoded" in (request.headers.get("content-type") or "").lower():
                    raw_body = (await request.body()).decode("utf-8", errors="ignore")
                    csrf_token = urllib.parse.parse_qs(raw_body).get("csrf_token", [None])[0]
                user_repo = get_user_repo()
                session_data = decode_session_token(session_token, settings.secret_key)
                session_id = session_data.get("jti") if session_data else hashlib.sha256(session_token.encode("utf-8")).hexdigest()
                expected_session_csrf = user_repo.get_session_csrf(session_id)

                if not csrf_token or not verify_csrf_token(
                    str(csrf_token),
                    session_token,
                    settings.secret_key,
                    expected_session_csrf=expected_session_csrf,
                ):
                    logger.warning("csrf_validation_failed", path=path, method=request.method)
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Falha na validação CSRF: Token CSRF ausente ou inválido."}
                    )

    response = await call_next(request)

    session_token = request.cookies.get("barsi_session")
    # Renovacao deslizante da sessao: faltando menos de 12h para o
    # exp de 24h e dentro do teto absoluto de 7 dias desde o login,
    # emite token novo com o mesmo jti (revogacao e CSRF intactos).
    # Uso diario nao pede login; token parado morre em 24h.
    _tok = request.cookies.get("barsi_session")
    if _tok and request.url.path != "/logout":
        _dados = decode_session_token(_tok, settings.secret_key)
        if _dados and "uid" in _dados:
            import time as _time
            _agora = _time.time()
            _auth = _dados.get("auth_time") or (_dados.get("exp", 0) - SESSION_ABSOLUTE_SEC)
            if (0 < _dados.get("exp", 0) - _agora < SESSION_RENEW_WINDOW_SEC
                    and _agora - float(_auth) < SESSION_ABSOLUTE_SEC):
                _novo = create_session_token(
                    _dados["uid"], _dados.get("user", ""), _dados.get("role", "leitor"),
                    settings.secret_key, jti=_dados.get("jti"),
                    session_version=_dados.get("sv"), auth_time=int(float(_auth)))
                set_barsi_cookie(response=response, key="barsi_session", value=_novo,
                                 request=request, httponly=True,
                                 max_age=SESSION_TTL_SEC, samesite="lax")

    if session_token and not request.url.path.startswith("/static") and request.url.path != "/logout":
        # Evita recriar CSRF token se a resposta estiver limpando a sessão
        set_cookie_headers = response.headers.getlist("set-cookie")
        is_session_deleted = any("barsi_session=" in h and ("Max-Age=0" in h or 'expires=' in h.lower()) for h in set_cookie_headers)
        if not is_session_deleted:
            token_csrf = get_or_create_session_csrf(session_token, settings.secret_key)
            set_barsi_cookie(
                response=response,
                key="barsi_csrf",
                value=token_csrf,
                request=request,
                httponly=False,
                samesite="lax",
                path="/"
            )
    return response

@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    raw_req_id = (request.headers.get("X-Request-ID") or "").strip()
    request_id = raw_req_id[:64] if (raw_req_id and raw_req_id.replace("-", "").replace("_", "").isalnum()) else secrets.token_hex(8)
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        request_id=request_id,
        method=request.method,
        path=request.url.path,
    )
    try:
        response = await call_next(request)
    finally:
        structlog.contextvars.clear_contextvars()
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(), camera=(), microphone=(), payment=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    # CSP apertada: script/style inline so com o nonce da resposta
    # (templates proprios) e nenhum atributo inline: handlers viraram
    # delegacao (data-on-* + lista fechada em delegacao.js) e style=
    # virou classe atomica (utilidades.css) ou data-estilo aplicado
    # via CSSOM. script-src-attr/style-src-attr 'none' fecham o vetor
    # de atributo do XSS armazenado.
    _nonce = getattr(request.state, "csp_nonce", None)
    _nonce_src = f" 'nonce-{_nonce}'" if _nonce else ""
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self'; "
        f"script-src-elem 'self'{_nonce_src}; "
        "script-src-attr 'none'; "
        "style-src 'self'; "
        f"style-src-elem 'self'{_nonce_src}; "
        "style-src-attr 'none'; "
        "font-src 'self' data:; "
        "img-src 'self' data:; "
        "media-src 'self'; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "frame-src 'none'; "
        "worker-src 'self'; "
        "manifest-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self';"
    )
    if is_request_secure(request):
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if request.url.path.startswith("/static"):
        response.headers["Cache-Control"] = "public, max-age=86400, stale-while-revalidate=604800"
    elif request.url.path not in ("/manifest.json", "/service-worker.js"):
        # API, login e paginas HTML autenticadas (com token CSRF
        # embutido) nao ficam em cache HTTP compartilhado.
        # Dado financeiro/sessao nao fica em cache HTTP compartilhado.
        response.headers["Cache-Control"] = "no-store"
    return response

# Inclusão dos roteadores modulares
app.include_router(pages_router)
app.include_router(auth_router)
app.include_router(carteira_router)
app.include_router(budget_router)
app.include_router(analytics_router)
app.include_router(admin_router)
app.include_router(scheduler_router)
app.include_router(artifacts_router)
app.include_router(insights_router)
app.include_router(telegram_router)
app.include_router(wrapped_router)
app.include_router(ws_router)
app.include_router(sync_router)
app.include_router(trader_sim_router)
