"""Sincronizacao offline-first: snapshot para a replica e fila de eventos.

A TV Box e o primario; o celular guarda o snapshot (leitura offline com
selo de idade) e enfileira lancamentos com UUID, aplicados aqui de forma
idempotente quando o primario volta. Ver services/sync_offline.py.
"""
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.api.common import get_current_user
from barsi.config import settings
from barsi.services.sync_offline import (
    DY_MINIMO_PADRAO,
    MAX_EVENTOS_LOTE,
    ORCAMENTO_PADRAO,
    aplicar_eventos,
    montar_snapshot,
)

router = APIRouter(tags=["sync"])

MAX_CORPO_EVENTOS = 64 * 1024


def _repo(request: Request) -> BudgetRepository:
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    return BudgetRepository(
        settings.sqlite_db_path,
        user_id=user.get("uid", user.get("id", 1)))


@router.get("/api/sync/snapshot")
async def get_snapshot(request: Request,
                       orcamento: float = ORCAMENTO_PADRAO,
                       dy_minimo: float = DY_MINIMO_PADRAO):
    """Snapshot completo da replica (posicoes, proventos, alertas,
    alocacao sugerida, DY medio/renda, patrimonio), com gerado_em/versao."""
    if not (0 <= orcamento <= 1_000_000) or not (0 <= dy_minimo <= 30):
        raise HTTPException(status_code=422,
                            detail="Parametros fora dos limites.")
    repo = _repo(request)
    return JSONResponse(content=montar_snapshot(
        repo, orcamento=float(orcamento), dy_minimo=float(dy_minimo)))


@router.post("/api/sync/eventos")
async def post_eventos(request: Request):
    """Aplica a fila offline da replica (idempotente por UUID e pela
    chave natural) e devolve o snapshot novo para a replica convergir."""
    repo = _repo(request)
    corpo = await request.body()
    if len(corpo) > MAX_CORPO_EVENTOS:
        raise HTTPException(status_code=413, detail="Payload acima de 64 KB.")
    try:
        dados = json.loads(corpo or b"{}")
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=422, detail="JSON invalido.")
    eventos = dados.get("eventos") if isinstance(dados, dict) else None
    if not isinstance(eventos, list):
        raise HTTPException(status_code=422,
                            detail="Esperado {\"eventos\": [...]}.")
    if len(eventos) > MAX_EVENTOS_LOTE:
        raise HTTPException(
            status_code=422,
            detail=f"Lote acima de {MAX_EVENTOS_LOTE} eventos.")
    resultados = aplicar_eventos(repo, eventos)
    return JSONResponse(content={
        "resultados": resultados,
        "snapshot": montar_snapshot(repo),
    })
