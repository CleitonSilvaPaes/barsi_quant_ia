"""PWA offline-first etapa 1: snapshot da replica e fila de eventos.

Primario = servidor; replica = celular com snapshot + fila UUID.
Reenviar a fila nao duplica (UUID), e lancamento igual ao ja registrado
por outra rota nao entra de novo (chave natural).
"""
import uuid

from starlette.testclient import TestClient

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.api.http import app
from barsi.config import settings
from barsi.domain.models import Position
from barsi.infra.security import create_session_token


def _client(uid=1):
    client = TestClient(app)
    token = create_session_token(
        user_id=uid, username=f"sync{uid}", role="investidor",
        secret_key=settings.secret_key)
    client.cookies.set("barsi_session", token)
    return client


def _seed(uid=1):
    repo = BudgetRepository(settings.sqlite_db_path, user_id=uid)
    repo.save_positions([
        Position(ticker="MXRF11", row_index=1, empresa="Maxi Renda",
                 setor="FIIs", qtd_antes=100, preco_atual=10.0,
                 div_proj=0.96, preco_teto=11.0, margem_seguranca=10.0,
                 custo_medio=9.0),
        Position(ticker="PETR4", row_index=2, empresa="Petrobras",
                 setor="ENERGIA", qtd_antes=32, preco_atual=40.0,
                 div_proj=2.68, preco_teto=44.0, margem_seguranca=10.0),
    ])
    repo.record_dividend_received("PETR4", "2026-12-23", 38.73,
                                  valor_por_cota=1.2104, quantidade=32,
                                  tipo="DIVIDENDO", fonte="manual")
    repo.registrar_provento_anunciado(
        "PETR4", "dividendo", 0.5937, data_com="2026-12-21",
        data_pagamento="2099-02-22", fonte="teste")
    repo.record_thesis_alert("MXRF11", "acima_do_teto", "media",
                             "Acima do teto", "detalhe", source="teste")
    return repo


def test_snapshot_autenticado_e_completo():
    _seed()
    client = _client()
    resp = client.get("/api/sync/snapshot")
    assert resp.status_code == 200
    snap = resp.json()
    assert snap["versao"] == 1
    assert snap["gerado_em"]
    resumo = snap["resumo"]
    assert resumo["patrimonio_bolsa"] == 100 * 10.0 + 32 * 40.0
    # caixa sem fonte canonica: null declarado, nunca estimado
    assert resumo["caixa"] is None
    assert resumo["dy_medio_pct"] > 0
    assert resumo["renda_estimada_mes"] == round(
        (100 * 0.96 + 32 * 2.68) / 12, 2)
    tickers = {p["ticker"] for p in snap["posicoes"]}
    assert tickers == {"MXRF11", "PETR4"}
    mxrf = next(p for p in snap["posicoes"] if p["ticker"] == "MXRF11")
    assert mxrf["dy_pct"] == 9.6
    assert snap["proventos_recebidos"][0]["valor_total"] == 38.73
    anunciado = snap["proventos_anunciados"][0]
    assert anunciado["valor_estimado_posicao"] == round(0.5937 * 32, 2)
    assert snap["alertas_ativos"][0]["ticker"] == "MXRF11"
    aloc = snap["alocacao_sugerida"]
    assert aloc["orcamento"] == 750.0
    # so MXRF11 passa no piso de DY 9% com margem positiva
    assert [s["ticker"] for s in aloc["sugestoes"]] == ["MXRF11"]
    # nada de credencial/extrato bruto no snapshot
    texto = resp.text.lower()
    for proibido in ("password", "senha", "token", "fitid", "descricao"):
        assert proibido not in texto


def test_snapshot_exige_login_e_respeita_uid():
    _seed(uid=1)
    anon = TestClient(app)
    assert anon.get("/api/sync/snapshot").status_code == 401
    assert anon.post("/api/sync/eventos", json={"eventos": []}).status_code in (401, 403)
    outro = _client(uid=2)
    snap = outro.get("/api/sync/snapshot").json()
    assert snap["resumo"]["patrimonio_bolsa"] == 0.0
    assert snap["posicoes"] == []


def test_fila_idempotente_uuid_e_chave_natural():
    repo = _seed()
    client = _client()
    ev_provento = {
        "uuid": str(uuid.uuid4()), "tipo": "provento_recebido",
        "criado_em": "2026-12-25T10:00:00Z",
        "payload": {"ticker": "MXRF11", "valor_total": 9.60,
                    "data_pagamento": "2026-12-15", "tipo_provento": "RENDIMENTO"},
    }
    ev_aporte = {
        "uuid": str(uuid.uuid4()), "tipo": "aporte_registrado",
        "criado_em": "2026-12-25T10:01:00Z",
        "payload": {"ticker": "MXRF11", "valor": 750.0, "data": "2026-12-10"},
    }
    lote = {"eventos": [ev_provento, ev_aporte]}
    resp = client.post("/api/sync/eventos", json=lote)
    assert resp.status_code == 200
    dados = resp.json()
    assert [r["status"] for r in dados["resultados"]] == ["aplicado", "aplicado"]
    assert dados["snapshot"]["versao"] == 1
    recebidos = [r for r in repo.list_dividends_received(ticker="MXRF11")]
    assert len(recebidos) == 1 and recebidos[0]["valor_total"] == 9.60

    # reenvio identico da fila: duplicado por UUID, nada entra de novo
    resp2 = client.post("/api/sync/eventos", json=lote)
    assert [r["status"] for r in resp2.json()["resultados"]] == [
        "duplicado", "duplicado"]
    assert len(repo.list_dividends_received(ticker="MXRF11")) == 1
    aportes = [t for t in repo.list_transacoes(limit=50)
               if t["categoria"] == "Aporte Ações/FIIs"]
    assert len(aportes) == 1

    # UUID novo, mesmo lancamento: duplicado pela chave natural
    ev_clone = dict(ev_provento, uuid=str(uuid.uuid4()))
    resp3 = client.post("/api/sync/eventos", json={"eventos": [ev_clone]})
    assert resp3.json()["resultados"][0]["status"] == "duplicado_natural"
    assert len(repo.list_dividends_received(ticker="MXRF11")) == 1

    # provento igual ao ja lancado manualmente tambem nao duplica
    ev_manual = {
        "uuid": str(uuid.uuid4()), "tipo": "provento_recebido",
        "payload": {"ticker": "PETR4", "valor_total": 38.73,
                    "data_pagamento": "2026-12-23"},
    }
    resp4 = client.post("/api/sync/eventos", json={"eventos": [ev_manual]})
    assert resp4.json()["resultados"][0]["status"] == "duplicado_natural"
    assert len(repo.list_dividends_received(ticker="PETR4")) == 1


def test_eventos_invalidos_e_bounds():
    _seed()
    client = _client()
    resp = client.post("/api/sync/eventos", json={"eventos": [
        {"uuid": "nao-e-uuid", "tipo": "provento_recebido", "payload": {}},
        {"uuid": str(uuid.uuid4()), "tipo": "apagar_tudo", "payload": {}},
        {"uuid": str(uuid.uuid4()), "tipo": "provento_recebido",
         "payload": {"ticker": "PETR4", "valor_total": -5,
                     "data_pagamento": "2026-12-23"}},
        {"uuid": str(uuid.uuid4()), "tipo": "aporte_registrado",
         "payload": {"valor": 100.0, "data": "23/12/2026"}},
    ]})
    assert resp.status_code == 200
    assert [r["status"] for r in resp.json()["resultados"]] == ["erro"] * 4
    # lote grande e payload gigante sao barrados
    grande = {"eventos": [{"uuid": str(uuid.uuid4()),
                           "tipo": "aporte_registrado",
                           "payload": {"valor": 1.0, "data": "2026-12-01"}}
                          for _ in range(101)]}
    assert client.post("/api/sync/eventos", json=grande).status_code == 422
    assert client.post("/api/sync/eventos",
                       content=b"x" * (65 * 1024)).status_code == 413
    assert client.get("/api/sync/snapshot?orcamento=99999999").status_code == 422


def test_service_worker_e_cliente_offline():
    client = _client()
    sw = client.get("/service-worker.js")
    assert sw.status_code == 200
    assert "/api/sync/snapshot" in sw.text
    assert "fila_eventos" in sw.text
    assert "barsi-pwa-v1.25" in sw.text
    assert "/api/analytics/data" in sw.text
    assert "x-barsi-offline" in client.get("/static/js/offline.js").text
    # estatico atualiza em segundo plano: JS velho nao fica preso no cache
    assert "stale-while-revalidate" in sw.text
    assert sw.headers.get("cache-control") == "no-cache"
    js = client.get("/static/js/offline.js")
    assert js.status_code == 200
    assert "servidor offline" in js.text
    assert "SERVIDOR LOCAL" in js.text  # selo honesto no lite
    assert "/api/sync/eventos" in js.text
    home = client.get("/")
    assert home.status_code == 200
    assert 'id="sync-status"' in home.text
    assert 'id="offline-banner"' in home.text
    assert 'id="offline-registrar"' in home.text


def _seed_rdb(repo):
    # Aplicacoes (DEBIT negativo) e resgate (CREDIT) como no OFX real:
    # liquido = 1000 + 500 - 200 = 1300, sem saldo inicial/rendimento.
    with repo._conn() as c:
        for fitid, data, tipo, valor in [
                ("rdb1", "2026-11-06", "DEBIT", -1000.0),
                ("rdb2", "2026-12-01", "DEBIT", -500.0),
                ("rdb3", "2026-12-02", "CREDIT", 200.0),
                ("rdb4", "2026-12-20", "DEBIT", -300.0)]:
            c.execute(
                "INSERT INTO transacoes (fitid,data,mes_ano,tipo,valor,"
                "descricao,categoria,user_id) VALUES (?,?,?,?,?,?,?,?)",
                (fitid, data, data[:7], tipo, valor, "Movimento RDB",
                 "Reserva / RDB", repo.user_id))


def test_caixa_canonica_ancora_mais_movimentos_ofx():
    repo = _seed()
    _seed_rdb(repo)
    client = _client()
    # sem ancora: caixa null declarado, liquido OFX exposto p/ reconciliar
    snap = client.get("/api/sync/snapshot").json()
    assert snap["resumo"]["caixa"] is None
    assert snap["resumo"]["patrimonio_total"] is None
    assert snap["resumo"]["caixa_liquido_ofx_rdb"] == 1600.0
    # ancora manual em 2026-12-10: saldo real 2000 (inclui rendimento e
    # saldo inicial que o OFX nao mostra); movimento de 20/12 ajusta +300
    resp = client.post("/api/sync/caixa",
                       json={"valor": 2000.0, "data": "2026-12-10"})
    assert resp.status_code == 200
    caixa = resp.json()["caixa"]
    assert caixa["caixa"] == 2300.0
    assert caixa["data_base"] == "2026-12-10"
    assert caixa["movimentos_apos_base"] == 1
    assert caixa["ajuste_apos_base"] == 300.0
    # reconciliacao: ancora 2000 - liquido OFX ate 10/12 (1300) = 700
    assert caixa["reconciliacao_diferenca"] == 700.0
    snap2 = client.get("/api/sync/snapshot").json()
    bolsa = snap2["resumo"]["patrimonio_bolsa"]
    assert snap2["resumo"]["caixa"] == 2300.0
    assert snap2["resumo"]["patrimonio_total"] == round(bolsa + 2300.0, 2)
    assert "registro manual" in snap2["resumo"]["caixa_origem"]
    # registro invalido nao grava; anonimo nao registra
    assert client.post("/api/sync/caixa",
                       json={"valor": -1, "data": "2026-12-10"}).status_code == 422
    anon = TestClient(app)
    assert anon.post("/api/sync/caixa",
                     json={"valor": 1, "data": "2026-12-10"}).status_code in (401, 403)


def test_layout_mobile_sem_sobreposicao_do_topo():
    # Print do aparelho: topbar com height fixa + flex-wrap estourava
    # sobre o painel offline. No mobile a altura e automatica e o
    # painel fica em fluxo normal depois do cabecalho.
    from pathlib import Path
    base = Path(__file__).resolve().parents[1] / "src" / "barsi" / "api"
    css = (base / "static" / "css" / "barsi.css").read_text()
    bloco_mobile = css[css.rindex(".topbar {"):]
    assert "height: auto" in bloco_mobile
    assert "min-height: 60px" in bloco_mobile
    html = (base / "templates" / "base.html").read_text()
    assert html.index("</header>") < html.index('id="offline-banner"')
    assert 'id="offline-caixa-registrar"' in html
