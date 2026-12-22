"""WebSocket /ws/live: push de snapshot (posicoes + saude) sem polling.

O cliente conecta uma vez; o servidor envia o snapshot inicial e depois
so quando algo muda (hash do payload), com heartbeat. Na TV Box isso
troca N requisicoes HTTP repetidas por uma conexao ociosa barata.
Autenticacao: mesmo cookie de sessao (barsi_session) das paginas.
"""
import asyncio
import hashlib
import json
import time
from typing import Any, Dict, Optional, Set
from urllib.parse import urlparse

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.api.common import get_user_repo
from barsi.config import settings
from barsi.infra.logging import logger
from barsi.infra.security import decode_session_token

router = APIRouter(tags=["websocket"])

_clientes: Set[WebSocket] = set()
INTERVALO_SEG = 5.0


def snapshot(user_id: int = 1) -> Dict[str, Any]:
    repo = BudgetRepository(settings.sqlite_db_path, user_id=user_id)
    posicoes = []
    patrimonio = 0.0
    for p in repo.load_positions():
        valor = float(p.qtd_antes or 0) * float(p.preco_atual or 0.0)
        patrimonio += valor
        posicoes.append({
            "ticker": p.ticker, "preco": p.preco_atual,
            "margem": p.margem_seguranca, "qtd": p.qtd_antes,
            "valor": round(valor, 2),
        })
    return {"tipo": "snapshot", "ts": int(time.time()),
            "patrimonio": round(patrimonio, 2), "posicoes": posicoes}


def _hash(payload: Dict[str, Any]) -> str:
    sem_ts = {k: v for k, v in payload.items() if k != "ts"}
    return hashlib.sha256(json.dumps(sem_ts, sort_keys=True).encode()).hexdigest()


async def broadcast(payload: Dict[str, Any]) -> None:
    mortos = []
    for ws in list(_clientes):
        try:
            await ws.send_json(payload)
        except Exception:
            mortos.append(ws)
    for ws in mortos:
        _clientes.discard(ws)


def _validate_ws_session(ws: WebSocket) -> Optional[Dict[str, Any]]:
    """Valida origin, assinatura HMAC, revogação JTI, existência do usuário e session_version."""
    origin = ws.headers.get("origin")
    host = ws.headers.get("host")
    if origin and host:
        origin_host = urlparse(origin).netloc
        if origin_host and origin_host != host:
            logger.warning("ws_origin_rejected", origin=origin, host=host)
            return None

    token = ws.cookies.get("barsi_session")
    if not token:
        return None
    sessao = decode_session_token(token, settings.secret_key)
    if not sessao:
        return None

    user_repo = get_user_repo()
    jti = sessao.get("jti")
    if jti and user_repo.is_session_revoked(jti):
        return None
    uid = sessao.get("uid")
    if uid is not None:
        user_db = user_repo.get_by_id(int(uid))
        if not user_db:
            return None
        sv = sessao.get("sv", 1)
        if user_db.get("session_version", 1) != sv:
            return None
    return sessao


@router.websocket("/ws/live")
async def ws_live(ws: WebSocket) -> None:
    sessao = _validate_ws_session(ws)
    if not sessao:
        await ws.close(code=4401)
        return
    user_id = int(sessao.get("uid", 1))
    await ws.accept()
    _clientes.add(ws)
    logger.info("ws_live_conectado", clientes=len(_clientes), user_id=user_id)
    ultimo_hash = ""
    try:
        while True:
            payload = snapshot(user_id=user_id)
            h = _hash(payload)
            if h != ultimo_hash:
                await ws.send_json(payload)
                ultimo_hash = h
            else:
                await ws.send_json({"tipo": "ping", "ts": int(time.time())})
            await asyncio.sleep(INTERVALO_SEG)
    except WebSocketDisconnect:
        pass
    finally:
        _clientes.discard(ws)
