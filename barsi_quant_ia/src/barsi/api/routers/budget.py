"""Rotas de orçamento mensal, extratos OFX, transações, categorias, fechamento e metas."""
import os
from datetime import datetime
from typing import Any, Dict, Optional
from fastapi import APIRouter, Request, Response, HTTPException, UploadFile, File
from fastapi.responses import HTMLResponse

from barsi.config import settings
from barsi.infra.logging import logger
from barsi.adapters.factory import AdapterFactory
from barsi.adapters.history.budget_repository import BudgetRepository, validate_target_month
from barsi.services.ofx_service import OFXParserService
from barsi.services.monthly_closing_service import MonthlyClosingService
from barsi.services.early_warning_service import EarlyWarningService
from barsi.api.common import (
    aplicar_csp_nonce,
    get_current_user,
    require_role_action,
    get_user_budget_repo,
    invalidate_canonical_positions_cache,
    GoalCreateRequest,
    GoalUpdateRequest,
    UpdateTransacaoRequest,
    TransacaoFeedbackRequest,
    CategoryRequest,
)

router = APIRouter(tags=["budget"])


def _get_user_extratos_dir(user_id: int) -> str:
    """Retorna diretório de extratos isolado por usuário (mantendo 'extratos' para user_id=1)."""
    if int(user_id) == 1:
        return "extratos"
    return os.path.join("extratos", f"user_{int(user_id)}")

# ----------------- ROTAS DE ORÇAMENTO E EXTRATOS -----------------

@router.get("/api/budget")
@router.get("/api/budget/{mes_ano}")
async def get_budget_endpoint(request: Request, mes_ano: Optional[str] = None):
    """Retorna comparativo Previsto vs Realizado (Orçamento Barsi) com base em despesas e transações."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    repo = get_user_budget_repo(request)
    return repo.get_budget_overview(mes_ano=mes_ano)

@router.get("/api/extratos/transacoes")
async def get_transacoes_endpoint(
    request: Request,
    mes_ano: Optional[str] = None,
    categoria: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 10,
    offset: int = 0
):
    """Lista as transações bancárias/cartão persistidas no SQLite com paginação e busca."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    # Tamanho de pagina configuravel pelo usuario, entre 10 e 100 (padrao 10)
    limit = max(10, min(limit, 100))
    offset = max(0, offset)
    repo = get_user_budget_repo(request)
    rows = repo.list_transacoes(mes_ano=mes_ano, categoria=categoria, search=search, limit=limit, offset=offset)
    total = repo.count_transacoes(mes_ano=mes_ano, categoria=categoria, search=search)
    proximo_offset = offset + len(rows)
    return {
        "transacoes": rows,
        "count": len(rows),
        "total_count": total,
        "offset": offset,
        "limit": limit,
        "has_more": proximo_offset < total,
        "next_offset": proximo_offset if proximo_offset < total else None,
    }

@router.put("/api/extratos/transacoes/{transacao_id}")
async def update_transacao_endpoint(transacao_id: int, req: UpdateTransacaoRequest, request: Request):
    """Atualiza dados de uma transação bancária."""
    require_role_action(request, action_type="edit")
    repo = get_user_budget_repo(request)
    success = repo.update_transacao(
        transacao_id=transacao_id,
        descricao=req.descricao,
        categoria=req.categoria,
        valor=req.valor,
        data=req.data,
        tipo=req.tipo
    )
    if not success:
        raise HTTPException(status_code=404, detail="Transação não encontrada.")
    return {"status": "ok", "message": "Transação atualizada com sucesso."}

@router.delete("/api/extratos/transacoes/{transacao_id}")
async def delete_transacao_endpoint(transacao_id: int, request: Request):
    """Exclui uma transação bancária."""
    require_role_action(request, action_type="edit")
    repo = get_user_budget_repo(request)
    success = repo.delete_transacao(transacao_id)
    if not success:
        raise HTTPException(status_code=404, detail="Transação não encontrada.")
    return {"status": "ok", "message": "Transação excluída com sucesso."}

@router.post("/api/extratos/transacoes/{transacao_id}/feedback")
async def set_transacao_feedback_endpoint(transacao_id: int, req: TransacaoFeedbackRequest, request: Request):
    """Registra feedback do usuário sobre uma transação (ex: 'OK_ANOMALIA', 'NORMAL').
    
    Se feedback for 'OK_ANOMALIA', arquiva/dispensa eventuais alertas ativos vinculados a esta transação.
    """
    require_role_action(request, action_type="edit")
    repo = get_user_budget_repo(request)
    tx = repo.get_transacao_by_id(transacao_id)
    if not tx:
        raise HTTPException(status_code=404, detail="Transação não encontrada.")

    success = repo.set_transacao_feedback(transacao_id, req.feedback)
    if not success:
        raise HTTPException(status_code=500, detail="Falha ao salvar feedback.")

    # Se confirmado como OK_ANOMALIA, arquiva alertas ativos da transação
    if req.feedback.strip().upper() == "OK_ANOMALIA":
        fitid = tx.get("fitid") or f"id_{transacao_id}"
        ticker = (tx.get("ticker") or tx.get("ticker_relacionado") or "EXTRATO").strip().upper()
        active_alerts = repo.list_thesis_alerts(ticker=ticker, active_only=True)
        for a in active_alerts:
            if a["risk_type"] == "ANOMALIA_EXTRATO" and f"[{fitid}]" in a.get("snippet", ""):
                repo.dismiss_thesis_alert(a["id"])

    return {
        "status": "ok",
        "transacao_id": transacao_id,
        "feedback": req.feedback,
        "message": f"Feedback '{req.feedback}' registrado com sucesso."
    }

@router.get("/api/extratos/anomalias")
async def get_extrato_anomalies_endpoint(request: Request, limit: int = 50):
    """Executa a inferência de anomalias (Isolation Forest) sobre as transações recentes."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    limit = max(1, min(limit, 200))
    repo = get_user_budget_repo(request)
    service = EarlyWarningService(repo)
    anomalies = await service.scan_ofx_anomalies(limit=limit)
    from barsi.domain.anomaly_detector import AnomalyDetector
    detector = AnomalyDetector.get_instance()
    return {
        "anomalies": anomalies,
        "count": len(anomalies),
        "model_loaded": detector.is_loaded,
        "model_path": os.path.basename(detector.model_path) if detector.is_loaded else None,
        "threshold": detector.anomaly_threshold if detector.is_loaded else None,
    }

# ----------------- CRUD DE CATEGORIAS DE DESPESA -----------------

@router.get("/api/categories")
async def list_categories_endpoint(request: Request, active_only: bool = False):
    """Lista as categorias de despesa cadastradas."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    repo = get_user_budget_repo(request)
    cats = repo.list_categories(active_only=active_only)
    return {"categories": cats, "count": len(cats)}

@router.post("/api/categories")
async def create_category_endpoint(req: CategoryRequest, request: Request):
    """Cria uma nova categoria de despesa."""
    require_role_action(request, action_type="edit")
    repo = get_user_budget_repo(request)
    try:
        cat = repo.create_category(req.name, req.kind)
        return {"status": "ok", "category": cat}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Erro ao criar categoria: {str(e)}")

@router.put("/api/categories/{category_id}")
async def update_category_endpoint(category_id: int, req: CategoryRequest, request: Request):
    """Atualiza uma categoria de despesa existente."""
    require_role_action(request, action_type="edit")
    repo = get_user_budget_repo(request)
    success = repo.update_category(category_id, req.name, req.kind, req.active)
    if not success:
        raise HTTPException(status_code=404, detail="Categoria não encontrada.")
    return {"status": "ok", "message": "Categoria atualizada com sucesso."}

@router.delete("/api/categories/{category_id}")
async def delete_category_endpoint(category_id: int, request: Request):
    """Exclui uma categoria de despesa."""
    require_role_action(request, action_type="edit")
    repo = get_user_budget_repo(request)
    success = repo.delete_category(category_id)
    if not success:
        raise HTTPException(status_code=404, detail="Categoria não encontrada.")
    return {"status": "ok", "message": "Categoria excluída com sucesso."}

# ----------------- PROCESSAMENTO & UPLOAD DE EXTRATOS -----------------

@router.post("/api/extratos")
async def trigger_extratos_web(request: Request, target_month: Optional[str] = None):
    require_role_action(request, action_type="sync")
    try:
        target_month = validate_target_month(target_month)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    repo = get_user_budget_repo(request)
    extratos_dir = _get_user_extratos_dir(repo.user_id)
    OFXParserService.reload_keywords_from_db()
    resumos = OFXParserService.processar_diretorio_extratos(extratos_dir)

    todas = [t for r in resumos.values() for t in r.transacoes]
    if todas:
        try:
            repo.persist_transacoes(todas)
        except Exception as e:
            logger.warning("persist_transacoes_failed", error=str(e))

        try:
            await EarlyWarningService(repo).scan_ofx_anomalies(todas)
        except Exception as e:
            logger.warning("ofx_anomaly_scan_failed", error=str(e))

    reconciled_count = repo.reconcile_ofx_to_positions(resumos, target_month=target_month)
    prov_res: Dict[str, Any] = {"conciliados": 0, "pendentes_sem_credito": []}
    try:
        from barsi.services.reconciliacao_proventos import reconciliar_anunciados_com_ofx
        prov_res = reconciliar_anunciados_com_ofx(repo)
    except Exception as e:
        logger.warning("proventos_ofx_reconcile_failed", error=str(e))
    invalidate_canonical_positions_cache(user_id=repo.user_id)

    sheets = AdapterFactory.create_sheets_adapter(settings)
    if hasattr(sheets, "sync_budget_manager"):
        sheets.sync_budget_manager(resumos)
    return {
        "status": "ok",
        "meses": list(resumos.keys()),
        "reconciled_positions": reconciled_count,
        "proventos_reconciliados": prov_res.get("conciliados", 0),
        "proventos_pendentes_sem_credito": prov_res.get("pendentes_sem_credito", []),
        "message": f"Extratos processados. {reconciled_count} ativo(s) conciliado(s) na carteira." if reconciled_count > 0 else "Extratos processados com sucesso."
    }

@router.post("/api/extratos/arquivar")
async def arquivar_extratos_api(request: Request):
    require_role_action(request, action_type="sync")
    repo = get_user_budget_repo(request)
    extratos_dir = _get_user_extratos_dir(repo.user_id)
    movidos = OFXParserService.arquivar_arquivos_processados(extratos_dir, subpasta="processados")
    return {
        "status": "ok",
        "movidos": movidos,
        "message": f"{movidos} arquivo(s) arquivado(s) em '{extratos_dir}/processados/'." if movidos > 0 else "Nenhum arquivo pendente para arquivar."
    }

@router.post("/api/upload-extrato")
async def upload_extrato(file: UploadFile = File(...), target_month: Optional[str] = None, request: Request = None):
    require_role_action(request, action_type="sync")
    try:
        target_month = validate_target_month(target_month)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    repo = get_user_budget_repo(request)
    extratos_dir = _get_user_extratos_dir(repo.user_id)
    os.makedirs(extratos_dir, exist_ok=True)

    safe_filename = os.path.basename(file.filename or "extrato.ofx")
    if not safe_filename.lower().endswith((".ofx", ".zip")):
        raise HTTPException(status_code=400, detail="Formato não suportado. Envie arquivos .ofx ou .zip.")

    # basename: filename com ../ nao pode escapar da pasta de extratos
    target_file = os.path.join(extratos_dir, safe_filename)
    contents = await file.read(10 * 1024 * 1024 + 1)
    if len(contents) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Arquivo acima de 10 MB.")
    with open(target_file, "wb") as f:
        f.write(contents)

    arquivos_enviados = [target_file]
    if safe_filename.lower().endswith(".zip"):
        try:
            arquivos_enviados = OFXParserService.safe_extract_ofx_zip(
                target_file, extratos_dir, overwrite=True
            )
        except ValueError as ve:
            if os.path.exists(target_file):
                try:
                    os.remove(target_file)
                except OSError:
                    pass
            raise HTTPException(status_code=413, detail=str(ve))
        except Exception as e:
            logger.warning("zip_extract_error", error=str(e))
            if os.path.exists(target_file):
                try:
                    os.remove(target_file)
                except OSError:
                    pass
            raise HTTPException(status_code=400, detail="Arquivo ZIP inválido ou corrompido.")

    resumos = OFXParserService.processar_diretorio_extratos(
        extratos_dir, apenas_arquivos=arquivos_enviados)
    todas = [t for r in resumos.values() for t in r.transacoes]
    if todas:
        try:
            repo.persist_transacoes(todas)
        except Exception as e:
            logger.warning("persist_transacoes_failed", error=str(e))

        try:
            await EarlyWarningService(repo).scan_ofx_anomalies(todas)
        except Exception as e:
            logger.warning("ofx_anomaly_scan_failed", error=str(e))

    reconciled_count = repo.reconcile_ofx_to_positions(resumos, target_month=target_month)
    prov_res: Dict[str, Any] = {"conciliados": 0, "pendentes_sem_credito": []}
    try:
        from barsi.services.reconciliacao_proventos import reconciliar_anunciados_com_ofx
        prov_res = reconciliar_anunciados_com_ofx(repo)
    except Exception as e:
        logger.warning("proventos_ofx_reconcile_failed", error=str(e))
    invalidate_canonical_positions_cache(user_id=repo.user_id)

    sheets = AdapterFactory.create_sheets_adapter(settings)
    if hasattr(sheets, "sync_budget_manager"):
        sheets.sync_budget_manager(resumos)

    return {
        "status": "ok",
        "filename": file.filename,
        "meses": list(resumos.keys()),
        "total_meses": len(resumos),
        "reconciled_positions": reconciled_count,
        "proventos_reconciliados": prov_res.get("conciliados", 0),
        "proventos_pendentes_sem_credito": prov_res.get("pendentes_sem_credito", []),
    }


@router.post("/api/proventos/reconciliacao")
async def post_proventos_reconciliacao(request: Request):
    """Executa a reconciliacao (escreve em dividends_received): POST com CSRF.

    GET aqui seria inseguro: prefetch ou pagina externa com o cookie da
    sessao dispararia escrita sem o investidor pedir.
    """
    require_role_action(request, action_type="sync")
    repo = get_user_budget_repo(request)
    from barsi.services.reconciliacao_proventos import reconciliar_anunciados_com_ofx
    return reconciliar_anunciados_com_ofx(repo)

# ----------------- ROTAS DE FECHAMENTO MENSAL & RELATÓRIO PDF -----------------

@router.get("/api/reports/monthly-closing")
async def download_monthly_closing_pdf(request: Request, mes_ano: Optional[str] = None):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    target_month = mes_ano or datetime.now().strftime("%Y-%m")
    repo = get_user_budget_repo(request)
    closing_service = MonthlyClosingService(repo)
    try:
        pdf_bytes = closing_service.generate_pdf_report(target_month)
        filename = f"fechamento_barsi_{target_month.replace('-', '_')}.pdf"
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'}
        )
    except Exception as e:
        logger.error("pdf_download_error", error=str(e))
        raise HTTPException(status_code=500, detail="Falha ao gerar relatório PDF de fechamento mensal.")

@router.get("/api/reports/monthly-closing/preview", response_class=HTMLResponse)
async def preview_monthly_closing_html(request: Request, mes_ano: Optional[str] = None):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    target_month = mes_ano or datetime.now().strftime("%Y-%m")
    repo = get_user_budget_repo(request)
    closing_service = MonthlyClosingService(repo)
    html = closing_service.generate_html_report(target_month)
    return HTMLResponse(content=aplicar_csp_nonce(request, html))

# ----------------- ROTAS DE METAS FINANCEIRAS -----------------

@router.get("/api/metas")
async def get_goals_api(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Não autorizado")
    repo = get_user_budget_repo(request)
    return repo.get_goals_with_progress()

@router.post("/api/metas")
async def create_goal_api(req: GoalCreateRequest, request: Request):
    require_role_action(request, action_type="edit")
    repo = get_user_budget_repo(request)
    try:
        new_id = repo.create_goal(
            tipo=req.tipo,
            titulo=req.titulo,
            valor_alvo=req.valor_alvo,
            ticker=req.ticker,
            prazo_meses=req.prazo_meses,
            notas=req.notas
        )
        return {"status": "ok", "id": new_id}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.put("/api/metas/{goal_id}")
async def update_goal_api(goal_id: int, req: GoalUpdateRequest, request: Request):
    require_role_action(request, action_type="edit")
    repo = get_user_budget_repo(request)
    try:
        ok = repo.update_goal(
            goal_id=goal_id,
            tipo=req.tipo,
            titulo=req.titulo,
            valor_alvo=req.valor_alvo,
            ticker=req.ticker,
            prazo_meses=req.prazo_meses,
            notas=req.notas
        )
        if not ok:
            raise HTTPException(status_code=404, detail="Meta não encontrada")
        return {"status": "ok"}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.delete("/api/metas/{goal_id}")
async def delete_goal_api(goal_id: int, request: Request):
    require_role_action(request, action_type="edit")
    repo = get_user_budget_repo(request)
    ok = repo.delete_goal(goal_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Meta não encontrada")
    return {"status": "ok"}

