"""Sincronizacao offline-first: snapshot para a replica e fila de eventos.

A TV Box e o primario; o celular guarda o snapshot (leitura offline com
selo de idade) e enfileira lancamentos com UUID, aplicados aqui de forma
idempotente quando o primario volta. Ver services/sync_offline.py.
"""
import json
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.api.common import get_current_user, require_role_action
from barsi.config import settings
from barsi.services.replica_sqlite import gerar_replica, meta_replica
from barsi.services.sync_offline import (
    DY_MINIMO_PADRAO,
    MAX_EVENTOS_LOTE,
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
                       orcamento: float = None,
                       dy_minimo: float = DY_MINIMO_PADRAO):
    """Snapshot completo da replica (posicoes, proventos, alertas,
    alocacao sugerida, DY medio/renda, patrimonio), com gerado_em/versao."""
    if (orcamento is not None and not (0 <= orcamento <= 1_000_000)) \
            or not (0 <= dy_minimo <= 30):
        raise HTTPException(status_code=422,
                            detail="Parametros fora dos limites.")
    repo = _repo(request)
    return JSONResponse(content=montar_snapshot(
        repo,
        orcamento=float(orcamento) if orcamento is not None else None,
        dy_minimo=float(dy_minimo)))


@router.get("/api/sync/replica/meta")
async def get_replica_meta(request: Request):
    """Versao atual da replica, sem gerar copia: o app so baixa
    quando a versao muda. Sem login, 401."""
    repo = _repo(request)
    return JSONResponse(content=meta_replica(
        settings.sqlite_db_path, user_id=repo.user_id))


@router.get("/api/sync/replica")
async def get_replica(request: Request):
    """Copia consistente do banco canonico (gzip) para o celular.

    Backup online sanitizado (sem segredo de autenticacao), com
    versao, gerado_em e sha256 nos cabecalhos para o app conferir
    antes de trocar a copia guardada. Sem login, 401.
    """
    repo = _repo(request)
    comprimido, meta = gerar_replica(
        settings.sqlite_db_path, user_id=repo.user_id)
    return Response(
        content=comprimido,
        media_type="application/gzip",
        headers={
            "X-Replica-Versao": meta["versao"],
            "X-Replica-Gerado-Em": meta["gerado_em"],
            "X-Replica-Sha256": meta["sha256"],
            "X-Replica-Tamanho-Db": str(meta["tamanho_db_bytes"]),
        })


@router.post("/api/sync/eventos")
async def post_eventos(request: Request):
    """Aplica a fila offline da replica (idempotente por UUID e pela
    chave natural) e devolve o snapshot novo para a replica convergir."""
    require_role_action(request, action_type="edit")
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


@router.post("/api/sync/caixa")
async def post_caixa(request: Request):
    """Registra o saldo de caixa/RDB do investidor numa data.

    Ancora auditavel da fonte canonica de caixa: o snapshot passa a
    trazer caixa real (ancora + movimentos RDB do OFX posteriores) e
    patrimonio total = bolsa + caixa. Sem registro, caixa segue null.
    """
    require_role_action(request, action_type="edit")
    repo = _repo(request)
    corpo = await request.body()
    if len(corpo) > 16 * 1024:
        raise HTTPException(status_code=413, detail="Payload acima de 16 KB.")
    try:
        dados = json.loads(corpo or b"{}")
        valor = float(dados["valor"])
        data_saldo = date.fromisoformat(str(dados["data"])).isoformat()
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=422,
            detail="Esperado {\"valor\": numero, \"data\": \"YYYY-MM-DD\"}."
        )
    if not (0 <= valor <= 10_000_000):
        raise HTTPException(status_code=422, detail="Valor fora dos limites.")
    registro = repo.registrar_saldo_caixa(
        data_saldo, valor, fonte="manual",
        nota=str(dados.get("nota") or "")[:200] or None)
    return JSONResponse(content={
        "registro": registro,
        "caixa": repo.saldo_caixa(),
        "snapshot": montar_snapshot(repo),
    })

@router.post("/api/sync/aporte")
async def post_aporte(request: Request):
    """Define o aporte mensal do investidor, com vigencia opcional.

    Sem vigencia, vale a partir de hoje; com vigencia futura, programa
    o reajuste. Snapshot e alocacao passam a usar o valor vigente.
    """
    require_role_action(request, action_type="edit")
    repo = _repo(request)
    corpo = await request.body()
    if len(corpo) > 16 * 1024:
        raise HTTPException(status_code=413, detail="Payload acima de 16 KB.")
    try:
        dados = json.loads(corpo or b"{}")
        valor = float(dados["valor"])
        vigencia = (date.fromisoformat(str(dados["vigencia_inicio"])).isoformat()
                    if dados.get("vigencia_inicio") else date.today().isoformat())
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=422,
            detail="Esperado {\"valor\": numero, "
                   "\"vigencia_inicio\": \"YYYY-MM-DD\" (opcional)}.")
    if not (0 <= valor <= 1_000_000):
        raise HTTPException(status_code=422, detail="Valor fora dos limites.")
    registro = repo.definir_aporte_mensal(
        valor, vigencia,
        nota=str(dados.get("nota") or "")[:200] or None)
    return JSONResponse(content={
        "registro": registro,
        "aporte_mensal": repo.aporte_mensal(),
        "snapshot": montar_snapshot(repo),
    })
