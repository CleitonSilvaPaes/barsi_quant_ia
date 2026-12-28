"""Roteador HTTP do Simulador de Treino de Trader (MT5 / Book & Replay).

Todas as rotas exigem sessão autenticada e operam em SQLite isolado
(`trader_sim.db`), filtrando estritamente por `user_id` (multi-tenant).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from barsi.api.common import get_current_user
from barsi.config import settings
from barsi.services.trader_sim_service import TraderSimService

router = APIRouter(tags=["trader-sim"])


def _get_service() -> TraderSimService:
    return TraderSimService(settings.sqlite_db_path)


def _require_user_id(request: Request) -> int:
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    return int(user["uid"])


class CreateSessionRequest(BaseModel):
    ticker: str = Field(default="BBAS3", min_length=2, max_length=12)
    timeframe: str = Field(default="M5")
    saldo_inicial: float = Field(default=100000.0, ge=1000.0, le=100_000_000.0)
    qtd_candles: int = Field(default=180, ge=60, le=500)
    modo_fonte: str = Field(default="sintetico")
    seed: Optional[int] = None
    corretagem_por_ordem: float = Field(default=0.0, ge=0.0, le=1000.0)
    # Camada 0 de risco: avaliado (padrão) ou livre declarado.
    modo_risco: str = Field(default="avaliado", max_length=20)
    risco_por_operacao_pct: float = Field(default=1.0, ge=0.1, le=5.0)
    limite_perda_sessao_pct: float = Field(default=3.0, ge=0.5, le=20.0)


class StepSessionRequest(BaseModel):
    passos: int = Field(default=1, ge=1, le=20)


class CreateOrderRequest(BaseModel):
    lado: str
    tipo: str = Field(default="MARKET")
    quantidade: int = Field(gt=0, le=1_000_000)
    preco_gatilho: Optional[float] = Field(default=None, gt=0)
    stop_loss: Optional[float] = Field(default=None, gt=0)
    take_profit: Optional[float] = Field(default=None, gt=0)
    motivo: Optional[str] = Field(default=None, max_length=40)
    motivo_texto: Optional[str] = Field(default=None, max_length=200)


@router.get("/api/trader-sim/sessions")
async def list_trader_sim_sessions(request: Request) -> Dict[str, Any]:
    uid = _require_user_id(request)
    svc = _get_service()
    sessoes: List[Dict[str, Any]] = svc.listar_sessoes(user_id=uid, limit=25)
    return {"sessions": sessoes}


@router.post("/api/trader-sim/sessions")
async def create_trader_sim_session(
    body: CreateSessionRequest, request: Request
) -> Dict[str, Any]:
    uid = _require_user_id(request)
    svc = _get_service()
    try:
        return svc.criar_sessao(
            user_id=uid,
            ticker=body.ticker,
            timeframe=body.timeframe,
            saldo_inicial=body.saldo_inicial,
            qtd_candles=body.qtd_candles,
            modo_fonte=body.modo_fonte,
            seed=body.seed,
            corretagem_por_ordem=body.corretagem_por_ordem,
            modo_risco=body.modo_risco,
            risco_por_operacao_pct=body.risco_por_operacao_pct,
            limite_perda_sessao_pct=body.limite_perda_sessao_pct,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/trader-sim/sessions/{session_id}")
async def get_trader_sim_session(session_id: str, request: Request) -> Dict[str, Any]:
    uid = _require_user_id(request)
    svc = _get_service()
    try:
        return svc.obter_estado(session_id=session_id, user_id=uid)
    except KeyError:
        raise HTTPException(status_code=404, detail="Sessão de treino não encontrada")


@router.post("/api/trader-sim/sessions/{session_id}/step")
async def step_trader_sim_session(
    session_id: str, body: StepSessionRequest, request: Request
) -> Dict[str, Any]:
    uid = _require_user_id(request)
    svc = _get_service()
    try:
        return svc.avancar(session_id=session_id, user_id=uid, passos=body.passos)
    except KeyError:
        raise HTTPException(status_code=404, detail="Sessão de treino não encontrada")


@router.post("/api/trader-sim/sessions/{session_id}/orders")
async def create_trader_sim_order(
    session_id: str, body: CreateOrderRequest, request: Request
) -> Dict[str, Any]:
    uid = _require_user_id(request)
    svc = _get_service()
    try:
        return svc.enviar_ordem(
            session_id=session_id,
            user_id=uid,
            lado=body.lado,
            tipo=body.tipo,
            quantidade=body.quantidade,
            preco_gatilho=body.preco_gatilho,
            stop_loss=body.stop_loss,
            take_profit=body.take_profit,
            motivo=body.motivo,
            motivo_texto=body.motivo_texto,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Sessão de treino não encontrada")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/trader-sim/sessions/{session_id}/orders/{order_id}")
async def cancel_trader_sim_order(
    session_id: str, order_id: str, request: Request
) -> Dict[str, Any]:
    uid = _require_user_id(request)
    svc = _get_service()
    try:
        return svc.cancelar_ordem(session_id=session_id, user_id=uid, order_id=order_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/trader-sim/sessions/{session_id}/flatten")
async def flatten_trader_sim_session(session_id: str, request: Request) -> Dict[str, Any]:
    uid = _require_user_id(request)
    svc = _get_service()
    try:
        return svc.zerar_posicao(session_id=session_id, user_id=uid)
    except KeyError:
        raise HTTPException(status_code=404, detail="Sessão de treino não encontrada")


class ConcluirLicaoRequest(BaseModel):
    opcao: int = Field(ge=0, le=5)


@router.get("/api/trader-sim/curso")
async def get_trader_sim_curso(request: Request) -> Dict[str, Any]:
    uid = _require_user_id(request)
    return _get_service().curso_estado(user_id=uid)


@router.post("/api/trader-sim/curso/{licao_id}/concluir")
async def concluir_trader_sim_licao(
    licao_id: str, body: ConcluirLicaoRequest, request: Request
) -> Dict[str, Any]:
    uid = _require_user_id(request)
    try:
        return _get_service().concluir_licao(user_id=uid, licao_id=licao_id, opcao=body.opcao)
    except KeyError:
        raise HTTPException(status_code=404, detail="Lição não encontrada")


@router.get("/api/trader-sim/estudo-book")
async def get_trader_sim_estudo_book(request: Request, ticker: str = "BBAS3") -> Dict[str, Any]:
    _require_user_id(request)
    return _get_service().estudo_book(ticker=ticker)


class OportunidadeRequest(BaseModel):
    motivo: Optional[str] = Field(default=None, max_length=40)
    motivo_texto: Optional[str] = Field(default=None, max_length=200)
    quantidade_ref: int = Field(default=100, gt=0, le=1_000_000)


@router.post("/api/trader-sim/sessions/{session_id}/oportunidade")
async def registrar_oportunidade_trader_sim(
    session_id: str, body: OportunidadeRequest, request: Request
) -> Dict[str, Any]:
    """Oportunidade avaliada e não operada, com contrafactual por regra fixa."""
    uid = _require_user_id(request)
    svc = _get_service()
    try:
        return svc.registrar_oportunidade(
            session_id=session_id,
            user_id=uid,
            motivo=body.motivo,
            motivo_texto=body.motivo_texto,
            quantidade_ref=body.quantidade_ref,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Sessão de treino não encontrada")
