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
from typing import Any, Dict, Set

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.config import settings
from barsi.infra.logging import logger
from barsi.infra.security import decode_session_token

router = APIRouter(tags=["websocket"])

_clientes: Set[WebSocket] = set()
INTERVALO_SEG = 5.0


def snapshot() -> Dict[str, Any]:
    repo = BudgetRepository(settings.sqlite_db_path)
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


@router.websocket("/ws/live")
async def ws_live(ws: WebSocket) -> None:
    token = ws.cookies.get("barsi_session")
    sessao = decode_session_token(token, settings.secret_key) if token else None
    if not sessao:
        await ws.close(code=4401)
        return
    await ws.accept()
    _clientes.add(ws)
    logger.info("ws_live_conectado", clientes=len(_clientes))
    ultimo_hash = ""
    try:
        while True:
            payload = snapshot()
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
