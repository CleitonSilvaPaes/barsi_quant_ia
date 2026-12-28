(function () {
  "use strict";

  const state = {
    session: null,
    replayTimer: null,
    visibleCount: 60,
    panOffset: 0, // deslocamento a partir da direita (0 = candle mais recente)
    hoverIdx: null,
    dragging: false,
    dragStartX: 0,
    dragStartOffset: 0,
    stepInFlight: false,
  };

  function safeEsc(val) {
    if (typeof window.esc === "function") return window.esc(val);
    return String(val == null ? "" : val).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function toast(msg, kind) {
    if (typeof window.showToast === "function") {
      window.showToast(msg, kind || "info");
    }
  }

  function csrfHeaders(jsonBody) {
    const h = {};
    if (jsonBody) h["Content-Type"] = "application/json";
    if (typeof window.getCsrfToken === "function") {
      h["X-CSRF-Token"] = window.getCsrfToken();
    }
    return h;
  }

  function fmtMoney(v) {
    const num = Number(v || 0);
    return "R$ " + num.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function decimaisPorTick(tick) {
    if (!tick || tick >= 1) return 0;
    const s = String(tick);
    const idx = s.indexOf(".");
    return idx >= 0 ? s.length - idx - 1 : 2;
  }

  function fmtPreco(v) {
    const tick = state.session ? Number(state.session.tick_size || 0.01) : 0.01;
    const dec = decimaisPorTick(tick);
    return Number(v || 0).toLocaleString("pt-BR", {
      minimumFractionDigits: dec,
      maximumFractionDigits: dec,
    });
  }

  async function apiJson(url, opts) {
    const resp = await fetch(url, opts);
    if (resp.status === 401) {
      window.location.href = "/login";
      throw new Error("Não autenticado");
    }
    const data = await resp.json().catch(function () { return {}; });
    if (!resp.ok) {
      throw new Error(data.detail || ("Erro HTTP " + resp.status));
    }
    return data;
  }

  function pausarReplay() {
    if (state.replayTimer) {
      clearInterval(state.replayTimer);
      state.replayTimer = null;
    }
    const btn = document.getElementById("ts-btn-play");
    if (btn) btn.textContent = "▶ Play";
  }

  function iniciarReplay() {
    if (!state.session) return;
    if (state.session.progresso && state.session.progresso.concluida) {
      toast("Sessão já concluída. Crie uma nova sessão para continuar.", "info");
      return;
    }
    pausarReplay();
    const speed = Number(document.getElementById("ts-speed").value || 1);
    const intervalMs = Math.max(250, Math.round(1000 / speed));
    const btn = document.getElementById("ts-btn-play");
    if (btn) btn.textContent = "⏸ Pausar";
    state.replayTimer = setInterval(function () {
      if (!state.stepInFlight) avancarCandles(1);
    }, intervalMs);
  }

  function aplicarEstado(data) {
    state.session = data;
    if (data.progresso && data.progresso.concluida) {
      pausarReplay();
    }
    renderKPIs();
    renderCamada0();
    renderDOM();
    renderTape();
    renderPosicaoEOrdens();
    renderDiario();
    renderBookSimulado();
    renderRegistro();
    desenharGrafico();
  }

  function renderCamada0() {
    const el = document.getElementById("ts-camada0");
    const c = state.session && state.session.camada0;
    if (el && c) {
      el.textContent = c.regra +
        " Perda da sessão: " + fmtMoney(c.perda_sessao_atual) +
        " de " + fmtMoney(c.limite_perda_valor) +
        (c.novas_aberturas_bloqueadas ? " — NOVAS ABERTURAS BLOQUEADAS (fechar continua permitido)." : ".");
    }
    atualizarPreviewRisco();
  }

  function atualizarPreviewRisco() {
    const el = document.getElementById("ts-risco-preview");
    if (!el) return;
    const c = state.session && state.session.camada0;
    if (!c) { el.textContent = "Camada 0: crie uma sessão para ver a regra de risco."; return; }
    if (c.modo_risco === "livre") {
      el.textContent = "Camada 0 em modo livre declarado: sem stop obrigatório e sem limite de risco/perda (margem continua valendo).";
      return;
    }
    const tipo = document.getElementById("ts-order-type").value;
    const precoGatilho = Number(document.getElementById("ts-order-price").value || 0);
    const ref = tipo !== "MARKET" && precoGatilho > 0
      ? precoGatilho
      : Number((state.session.candle_atual || {}).close || 0);
    const sl = Number(document.getElementById("ts-order-sl").value || 0);
    const qtd = parseInt(document.getElementById("ts-order-qty").value || "0", 10);
    if (!sl || !ref) {
      el.textContent = "Camada 0 (avaliado): abertura/aumento sem stop é recusado. Informe o stop loss; fechar/reduzir é sempre permitido.";
      return;
    }
    const distancia = Math.abs(ref - sl);
    if (!distancia) { el.textContent = "Camada 0: stop igual ao preço de referência é inválido."; return; }
    const qtdMax = Math.floor(c.risco_maximo_valor / distancia);
    const risco = qtd * distancia;
    el.textContent = "Camada 0 (avaliado): risco planejado " + fmtMoney(risco) +
      " de no máximo " + fmtMoney(c.risco_maximo_valor) +
      " (" + c.risco_por_operacao_pct + "% do capital) · quantidade máxima pela distância ao stop: " +
      qtdMax + (qtd > qtdMax ? " — quantidade atual seria recusada." : ".");
  }

  async function criarNovaSessao() {
    pausarReplay();
    const ticker = document.getElementById("ts-ticker").value;
    const timeframe = document.getElementById("ts-timeframe").value;
    const modoFonte = document.getElementById("ts-fonte").value;
    const saldo = Number(document.getElementById("ts-saldo").value || 100000);
    try {
      const data = await apiJson("/api/trader-sim/sessions", {
        method: "POST",
        headers: csrfHeaders(true),
        body: JSON.stringify({
          ticker: ticker,
          timeframe: timeframe,
          modo_fonte: modoFonte,
          saldo_inicial: saldo,
          qtd_candles: 180,
          corretagem_por_ordem: Number(document.getElementById("ts-corretagem").value || 0),
          modo_risco: document.getElementById("ts-modo-risco").value,
          risco_por_operacao_pct: Number(document.getElementById("ts-risco-pct").value || 1),
          limite_perda_sessao_pct: Number(document.getElementById("ts-limite-perda-pct").value || 3),
        }),
      });
      state.panOffset = 0;
      state.hoverIdx = null;
      const stepEl = document.getElementById("ts-order-price");
      const slEl = document.getElementById("ts-order-sl");
      const tpEl = document.getElementById("ts-order-tp");
      if (stepEl) stepEl.step = String(data.tick_size || 0.01);
      if (slEl) slEl.step = String(data.tick_size || 0.01);
      if (tpEl) tpEl.step = String(data.tick_size || 0.01);
      aplicarEstado(data);
      carregarSessoes();
      toast("Sessão " + data.ticker + " (" + data.modo_fonte + ") iniciada!", "success");
    } catch (err) {
      toast("Falha ao criar sessão: " + err.message, "error");
    }
  }

  async function carregarSessao(sessionId) {
    pausarReplay();
    try {
      const data = await apiJson("/api/trader-sim/sessions/" + encodeURIComponent(sessionId));
      state.panOffset = 0;
      state.hoverIdx = null;
      aplicarEstado(data);
      toast("Sessão " + data.ticker + " carregada.", "info");
    } catch (err) {
      toast("Erro ao carregar sessão: " + err.message, "error");
    }
  }

  async function avancarCandles(passos) {
    if (!state.session || state.stepInFlight) return;
    state.stepInFlight = true;
    try {
      const data = await apiJson(
        "/api/trader-sim/sessions/" + encodeURIComponent(state.session.session_id) + "/step",
        {
          method: "POST",
          headers: csrfHeaders(true),
          body: JSON.stringify({ passos: passos || 1 }),
        }
      );
      aplicarEstado(data);
      if (data.executados_agora && data.executados_agora.length > 0) {
        data.executados_agora.forEach(function (tr) {
          toast("Trade " + tr.motivo_saida.toUpperCase() + ": " + fmtMoney(tr.pnl_liquido), tr.pnl_liquido >= 0 ? "success" : "error");
        });
      }
    } catch (err) {
      pausarReplay();
      toast("Erro ao avançar candle: " + err.message, "error");
    } finally {
      state.stepInFlight = false;
    }
  }

  async function enviarOrdem(lado) {
    if (!state.session) return;
    const qtd = parseInt(document.getElementById("ts-order-qty").value || "0", 10);
    const tipo = document.getElementById("ts-order-type").value;
    const precoRaw = document.getElementById("ts-order-price").value;
    const slRaw = document.getElementById("ts-order-sl").value;
    const tpRaw = document.getElementById("ts-order-tp").value;

    const payload = {
      lado: lado,
      tipo: tipo,
      quantidade: qtd,
    };
    if (tipo !== "MARKET") payload.preco_gatilho = precoRaw ? Number(precoRaw) : null;
    if (slRaw) payload.stop_loss = Number(slRaw);
    if (tpRaw) payload.take_profit = Number(tpRaw);
    payload.motivo = document.getElementById("ts-order-motivo").value;
    const motivoTexto = document.getElementById("ts-order-motivo-texto").value.trim();
    if (motivoTexto) payload.motivo_texto = motivoTexto;

    try {
      const data = await apiJson(
        "/api/trader-sim/sessions/" + encodeURIComponent(state.session.session_id) + "/orders",
        {
          method: "POST",
          headers: csrfHeaders(true),
          body: JSON.stringify(payload),
        }
      );
      aplicarEstado(data);
      toast("Ordem " + lado + " " + tipo + " registrada (" + qtd + ").", "success");
    } catch (err) {
      toast("Erro na ordem: " + err.message, "error");
    }
  }

  async function cancelarOrdem(orderId) {
    if (!state.session) return;
    try {
      const data = await apiJson(
        "/api/trader-sim/sessions/" +
          encodeURIComponent(state.session.session_id) +
          "/orders/" +
          encodeURIComponent(orderId),
        {
          method: "DELETE",
          headers: csrfHeaders(false),
        }
      );
      aplicarEstado(data);
      toast("Ordem cancelada.", "info");
    } catch (err) {
      toast("Erro ao cancelar: " + err.message, "error");
    }
  }

  async function zerarPosicao() {
    if (!state.session) return;
    try {
      const data = await apiJson(
        "/api/trader-sim/sessions/" + encodeURIComponent(state.session.session_id) + "/flatten",
        {
          method: "POST",
          headers: csrfHeaders(false),
        }
      );
      aplicarEstado(data);
      toast("Posição zerada e ordens canceladas.", "info");
    } catch (err) {
      toast("Erro ao zerar: " + err.message, "error");
    }
  }

  async function carregarSessoes() {
    const tbody = document.getElementById("ts-sessions-body");
    if (!tbody) return;
    try {
      const res = await apiJson("/api/trader-sim/sessions");
      const list = res.sessions || [];
      if (list.length === 0) {
        tbody.innerHTML = '<tr><td colspan="8" style="text-align:center; color:var(--text-muted);">Nenhuma sessão salva ainda.</td></tr>';
        return;
      }
      tbody.innerHTML = list.map(function (s) {
        const retCls = s.retorno_pct >= 0 ? "ts-pos-green" : "ts-pos-red";
        return (
          "<tr>" +
          "<td><strong>" + safeEsc(s.ticker) + "</strong></td>" +
          "<td>" + safeEsc(s.timeframe) + "</td>" +
          "<td>" + safeEsc(s.modo_fonte) + "</td>" +
          "<td>" + safeEsc(s.total_trades) + "</td>" +
          '<td class="' + retCls + '">' + safeEsc(Number(s.retorno_pct).toFixed(2)) + "%</td>" +
          "<td>" + safeEsc(Number(s.drawdown_max_pct).toFixed(2)) + "%</td>" +
          "<td>" + safeEsc(s.status) + "</td>" +
          '<td><button type="button" class="btn btn-outline ts-load-session" data-id="' + safeEsc(s.id) + '" style="padding:0.2rem 0.5rem; font-size:0.74rem;">Abrir</button></td>' +
          "</tr>"
        );
      }).join("");
      tbody.querySelectorAll(".ts-load-session").forEach(function (btn) {
        btn.addEventListener("click", function () {
          carregarSessao(btn.getAttribute("data-id"));
        });
      });
    } catch (err) {
      tbody.innerHTML = '<tr><td colspan="8" style="text-align:center; color:#f87171;">Erro ao listar sessões.</td></tr>';
    }
  }

  function renderKPIs() {
    const s = state.session;
    if (!s) return;
    const st = s.estatisticas || {};
    const pos = s.posicao || {};
    document.getElementById("ts-fonte-badge").textContent =
      "Fonte: " + s.modo_fonte + " · Banco isolado: trader_sim.db";
    document.getElementById("ts-progresso").textContent =
      s.progresso.total
        ? "Candle " + s.progresso.atual + " / " + s.progresso.total + " (" + s.progresso.pct + "%)"
        : "Candle " + s.progresso.atual + " · replay contínuo";

    document.getElementById("ts-kpi-patrimonio").textContent = fmtMoney(st.patrimonio_liquido);
    document.getElementById("ts-kpi-retorno").textContent =
      "Retorno: " + (st.retorno_pct >= 0 ? "+" : "") + Number(st.retorno_pct || 0).toFixed(2) + "%";

    const pnlAbEl = document.getElementById("ts-kpi-pnl-aberto");
    const pnlAb = Number(pos.pnl_aberto || 0);
    pnlAbEl.textContent = fmtMoney(pnlAb);
    pnlAbEl.style.color = pnlAb > 0 ? "#34d399" : pnlAb < 0 ? "#f87171" : "var(--text)";
    const qtd = Number(pos.quantidade || 0);
    document.getElementById("ts-kpi-pos-resumo").textContent =
      qtd === 0
        ? "Zerado"
        : (qtd > 0 ? "LONG " : "SHORT ") + Math.abs(qtd) + " @ " + fmtPreco(pos.preco_medio);

    const pnlReEl = document.getElementById("ts-kpi-pnl-realizado");
    const pnlRe = Number(st.pnl_realizado || 0);
    pnlReEl.textContent = fmtMoney(pnlRe);
    pnlReEl.style.color = pnlRe > 0 ? "#34d399" : pnlRe < 0 ? "#f87171" : "var(--text)";
    document.getElementById("ts-kpi-taxas").textContent = "Taxas: " + fmtMoney(st.taxas_totais || 0);

    document.getElementById("ts-kpi-drawdown").textContent =
      Number(st.drawdown_max_pct || 0).toFixed(2) + "%";
    document.getElementById("ts-kpi-trades-count").textContent = (st.total_trades || 0) + " trades";
  }

  function renderDomLista(container, items, sideClass) {
    const rows = items.map(function (lvl) {
      const minha = lvl.minha_ordem ? " ts-minha" : "";
      return (
        '<div class="ts-dom-row ' + sideClass + minha + '" data-price="' + safeEsc(lvl.preco) + '">' +
        '<div class="ts-dom-bar" style="width:' + Math.min(100, Number(lvl.pct_bar || 0)) + '%;"></div>' +
        '<span class="ts-dom-ord">' + safeEsc(lvl.ordens) + "</span>" +
        '<span class="ts-dom-qty">' + safeEsc(lvl.quantidade) + "</span>" +
        '<span class="ts-dom-price">' + safeEsc(fmtPreco(lvl.preco)) + "</span>" +
        "</div>"
      );
    });
    container.innerHTML = rows.join("");
    container.querySelectorAll(".ts-dom-row").forEach(function (row) {
      row.addEventListener("click", function () {
        const p = row.getAttribute("data-price");
        document.getElementById("ts-order-type").value = "LIMIT";
        document.getElementById("ts-order-price").value = p;
        toast("Preço LIMIT preenchido: " + fmtPreco(Number(p)), "info");
      });
    });
  }

  function renderDOM() {
    const s = state.session;
    if (!s || !s.book) return;
    const book = s.book;
    // Asks exibidos do maior (topo) para menor (próximo ao spread)
    const asksDesc = (book.asks || []).slice().reverse();
    renderDomLista(document.getElementById("ts-dom-asks"), asksDesc, "ask");
    renderDomLista(document.getElementById("ts-dom-bids"), book.bids || [], "bid");

    const spreadEl = document.getElementById("ts-dom-spread");
    spreadEl.innerHTML =
      "<span>Spread: " + safeEsc(fmtPreco(book.spread)) + "</span>" +
      "<span>Último: " + safeEsc(fmtPreco(s.candle_atual.close)) + "</span>";

    const imb = Number(book.imbalance || 0);
    const pctBuy = Math.max(0, Math.min(100, Math.round((imb + 1) * 50)));
    document.getElementById("ts-imbalance-fill").style.width = pctBuy + "%";
    document.getElementById("ts-dom-imbalance-label").textContent =
      "Pressão: " + (imb >= 0 ? "+" : "") + Math.round(imb * 100) + "%";
  }

  function renderTape() {
    const tapeEl = document.getElementById("ts-trades-tape");
    const s = state.session;
    if (!s || !s.book || !tapeEl) return;
    const negs = s.book.negocios || [];
    tapeEl.innerHTML = negs.map(function (n) {
      const isBuy = n.agressor === "COMPRADOR";
      const cls = isBuy ? "ts-pos-green" : "ts-pos-red";
      return (
        '<div class="ts-tape-row">' +
        '<span style="color:var(--text-muted);">' + safeEsc(n.hora) + "</span>" +
        '<span class="' + cls + '" style="font-weight:700;">' + safeEsc(fmtPreco(n.preco)) + "</span>" +
        '<span style="text-align:right;">' + safeEsc(n.quantidade) + "</span>" +
        '<span class="' + cls + '" style="text-align:right; font-weight:700;">' + (isBuy ? "C" : "V") + "</span>" +
        "</div>"
      );
    }).join("");
  }

  function renderPosicaoEOrdens() {
    const s = state.session;
    if (!s) return;
    const pos = s.posicao || {};
    const posBox = document.getElementById("ts-pos-box");
    const qtd = Number(pos.quantidade || 0);
    if (qtd === 0) {
      posBox.innerHTML = '<span style="color:var(--text-muted);">Nenhuma posição aberta.</span>';
    } else {
      const lado = qtd > 0 ? "COMPRADO (LONG)" : "VENDIDO (SHORT)";
      const cor = qtd > 0 ? "#34d399" : "#f87171";
      posBox.innerHTML =
        '<strong style="color:' + cor + ';">' + lado + " · " + Math.abs(qtd) + " un.</strong>" +
        " &nbsp;|&nbsp; PM: <strong>" + safeEsc(fmtPreco(pos.preco_medio)) + "</strong>" +
        " &nbsp;|&nbsp; SL: <strong>" + (pos.stop_loss ? safeEsc(fmtPreco(pos.stop_loss)) : "—") + "</strong>" +
        " &nbsp;|&nbsp; TP: <strong>" + (pos.take_profit ? safeEsc(fmtPreco(pos.take_profit)) : "—") + "</strong>" +
        " &nbsp;|&nbsp; P&L: <strong class='" + (pos.pnl_aberto >= 0 ? "ts-pos-green" : "ts-pos-red") + "'>" + safeEsc(fmtMoney(pos.pnl_aberto)) + "</strong>";
    }

    const tbody = document.getElementById("ts-orders-body");
    const ordens = s.ordens_pendentes || [];
    if (ordens.length === 0) {
      tbody.innerHTML = '<tr><td colspan="7" style="text-align:center; color:var(--text-muted);">Nenhuma ordem pendente.</td></tr>';
      return;
    }
    tbody.innerHTML = ordens.map(function (o) {
      const sltp = (o.stop_loss ? fmtPreco(o.stop_loss) : "—") + " / " + (o.take_profit ? fmtPreco(o.take_profit) : "—");
      return (
        "<tr>" +
        "<td><code>" + safeEsc(o.id) + "</code></td>" +
        '<td class="' + (o.lado === "BUY" ? "ts-pos-green" : "ts-pos-red") + '"><strong>' + safeEsc(o.lado) + "</strong></td>" +
        "<td>" + safeEsc(o.tipo) + "</td>" +
        "<td>" + safeEsc(o.quantidade) + "</td>" +
        "<td>" + safeEsc(fmtPreco(o.preco_gatilho)) + "</td>" +
        "<td>" + safeEsc(sltp) + "</td>" +
        '<td><button type="button" class="btn btn-outline ts-cancel-order" data-oid="' + safeEsc(o.id) + '" style="padding:0.15rem 0.45rem; font-size:0.72rem;">Cancelar</button></td>' +
        "</tr>"
      );
    }).join("");
    tbody.querySelectorAll(".ts-cancel-order").forEach(function (btn) {
      btn.addEventListener("click", function () {
        cancelarOrdem(btn.getAttribute("data-oid"));
      });
    });
  }

  function renderDiario() {
    const s = state.session;
    if (!s) return;
    const st = s.estatisticas || {};
    document.getElementById("ts-stat-total").textContent = String(st.total_trades || 0);
    document.getElementById("ts-stat-winrate").textContent = Number(st.win_rate_pct || 0).toFixed(1) + "%";
    document.getElementById("ts-stat-payoff").textContent = st.payoff != null ? Number(st.payoff).toFixed(2) : "—";
    document.getElementById("ts-stat-pf").textContent = st.profit_factor != null ? Number(st.profit_factor).toFixed(2) : "—";
    document.getElementById("ts-stat-wl").textContent = (st.vencedores || 0) + " / " + (st.perdedores || 0);

    const tbody = document.getElementById("ts-journal-body");
    const trades = s.trades || [];
    if (trades.length === 0) {
      tbody.innerHTML = '<tr><td colspan="9" style="text-align:center; color:var(--text-muted);">Nenhum trade encerrado nesta sessão.</td></tr>';
      return;
    }
    tbody.innerHTML = trades.map(function (tr) {
      const cls = tr.pnl_liquido >= 0 ? "ts-pos-green" : "ts-pos-red";
      return (
        "<tr>" +
        "<td><strong>" + safeEsc(tr.lado) + "</strong></td>" +
        "<td>" + safeEsc(tr.quantidade) + "</td>" +
        "<td>" + safeEsc(fmtPreco(tr.preco_entrada)) + "</td>" +
        "<td>" + safeEsc(fmtPreco(tr.preco_saida)) + "</td>" +
        "<td>" + safeEsc(fmtMoney(tr.pnl_bruto)) + "</td>" +
        "<td>" + safeEsc(fmtMoney(tr.taxas)) + "</td>" +
        '<td class="' + cls + '"><strong>' + safeEsc(fmtMoney(tr.pnl_liquido)) + "</strong></td>" +
        "<td>" + safeEsc(tr.motivo_saida) + "</td>" +
        "<td>" + safeEsc(tr.fechado_em) + "</td>" +
        "</tr>"
      );
    }).join("");
  }

  function atualizarHud(candle) {
    const hud = document.getElementById("ts-chart-hud");
    if (!hud || !state.session || !candle) return;
    hud.innerHTML =
      "<span><b>" + safeEsc(state.session.ticker) + " · " + safeEsc(state.session.timeframe) + "</b> (" + safeEsc(candle.label) + ")</span>" +
      "<span><b>O</b> " + safeEsc(fmtPreco(candle.open)) + "</span>" +
      "<span><b>H</b> " + safeEsc(fmtPreco(candle.high)) + "</span>" +
      "<span><b>L</b> " + safeEsc(fmtPreco(candle.low)) + "</span>" +
      "<span><b>C</b> " + safeEsc(fmtPreco(candle.close)) + "</span>" +
      "<span><b>V</b> " + safeEsc(candle.volume) + "</span>";
  }

  function obterJanela() {
    const s = state.session;
    if (!s || !s.candles || s.candles.length === 0) return { start: 0, end: 0 };
    const total = s.candles.length;
    const vis = Math.max(20, Math.min(state.visibleCount, total));
    const maxOffset = Math.max(0, total - vis);
    if (state.panOffset > maxOffset) state.panOffset = maxOffset;
    if (state.panOffset < 0) state.panOffset = 0;
    const end = total - state.panOffset;
    const start = Math.max(0, end - vis);
    return { start: start, end: end };
  }

  function desenharGrafico() {
    const canvas = document.getElementById("ts-chart-canvas");
    if (!canvas || !state.session) return;
    const wrap = canvas.parentElement;
    const cssW = wrap.clientWidth || 720;
    const cssH = wrap.clientHeight || 500;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(cssW * dpr);
    canvas.height = Math.round(cssH * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // Fundo
    ctx.fillStyle = "#0a101d";
    ctx.fillRect(0, 0, cssW, cssH);

    const s = state.session;
    const candles = s.candles || [];
    if (candles.length === 0) return;

    const jan = obterJanela();
    const slice = candles.slice(jan.start, jan.end);
    if (slice.length === 0) return;

    const padTop = 18;
    const padRight = 78;
    const padBottom = 26;
    const padLeft = 10;
    const volH = Math.round((cssH - padTop - padBottom) * 0.18);
    const plotW = cssW - padLeft - padRight;
    const priceH = cssH - padTop - padBottom - volH - 8;
    const volTop = padTop + priceH + 8;

    let minP = Infinity;
    let maxP = -Infinity;
    let maxV = 1;
    slice.forEach(function (c) {
      if (c.low < minP) minP = c.low;
      if (c.high > maxP) maxP = c.high;
      if (c.volume > maxV) maxV = c.volume;
    });

    // Inclui linhas de posição/ordens se próximas do range
    const pos = s.posicao || {};
    const extraLevels = [];
    if (pos.quantidade && pos.preco_medio) {
      extraLevels.push({ price: pos.preco_medio, color: "#38bdf8", label: "PM " + fmtPreco(pos.preco_medio), dash: [5, 4] });
    }
    if (pos.stop_loss) {
      extraLevels.push({ price: pos.stop_loss, color: "#ef4444", label: "SL " + fmtPreco(pos.stop_loss), dash: [4, 4] });
    }
    if (pos.take_profit) {
      extraLevels.push({ price: pos.take_profit, color: "#10b981", label: "TP " + fmtPreco(pos.take_profit), dash: [4, 4] });
    }
    (s.ordens_pendentes || []).forEach(function (o) {
      extraLevels.push({
        price: o.preco_gatilho,
        color: o.lado === "BUY" ? "#22c55e" : "#fb7185",
        label: o.tipo + " " + fmtPreco(o.preco_gatilho),
        dash: [2, 3],
      });
    });

    if (maxP <= minP) {
      maxP += s.tick_size * 10;
      minP -= s.tick_size * 10;
    }
    const margin = (maxP - minP) * 0.08;
    minP -= margin;
    maxP += margin;
    const rangeP = maxP - minP;

    function yPrice(p) {
      return padTop + ((maxP - p) / rangeP) * priceH;
    }
    const slotW = plotW / slice.length;
    const bodyW = Math.max(2, Math.floor(slotW * 0.66));
    function xCenter(i) {
      return padLeft + i * slotW + slotW / 2;
    }

    // Grid horizontal e eixo Y
    ctx.strokeStyle = "rgba(148,163,184,0.12)";
    ctx.lineWidth = 1;
    ctx.font = "11px ui-monospace, Menlo, Consolas, monospace";
    ctx.fillStyle = "#94a3b8";
    const gridSteps = 5;
    for (let g = 0; g <= gridSteps; g++) {
      const pVal = minP + (rangeP * g) / gridSteps;
      const y = yPrice(pVal);
      ctx.beginPath();
      ctx.moveTo(padLeft, y);
      ctx.lineTo(padLeft + plotW, y);
      ctx.stroke();
      ctx.fillText(fmtPreco(pVal), padLeft + plotW + 6, y + 4);
    }

    // Volume
    slice.forEach(function (c, i) {
      const h = (c.volume / maxV) * volH;
      const x = xCenter(i) - bodyW / 2;
      ctx.fillStyle = c.close >= c.open ? "rgba(16,185,129,0.28)" : "rgba(239,68,68,0.28)";
      ctx.fillRect(x, volTop + (volH - h), bodyW, h);
    });

    // Candles
    slice.forEach(function (c, i) {
      const up = c.close >= c.open;
      const cor = up ? "#10b981" : "#ef4444";
      const cx = xCenter(i);
      ctx.strokeStyle = cor;
      ctx.beginPath();
      ctx.moveTo(cx, yPrice(c.high));
      ctx.lineTo(cx, yPrice(c.low));
      ctx.stroke();

      const yO = yPrice(c.open);
      const yC = yPrice(c.close);
      const top = Math.min(yO, yC);
      const h = Math.max(1.5, Math.abs(yC - yO));
      ctx.fillStyle = cor;
      ctx.fillRect(cx - bodyW / 2, top, bodyW, h);
    });

    // EMAs
    function drawEma(arr, color) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      let started = false;
      for (let i = 0; i < slice.length; i++) {
        const val = arr[jan.start + i];
        if (val == null) continue;
        const x = xCenter(i);
        const y = yPrice(val);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      }
      ctx.stroke();
      ctx.lineWidth = 1;
    }
    if (document.getElementById("ts-toggle-ema9").checked && s.ema9) {
      drawEma(s.ema9, "#38bdf8");
    }
    if (document.getElementById("ts-toggle-ema21").checked && s.ema21) {
      drawEma(s.ema21, "#f59e0b");
    }

    // Linhas de preço (PM, SL, TP, Ordens Pendentes)
    extraLevels.forEach(function (lv) {
      if (lv.price < minP || lv.price > maxP) return;
      const y = yPrice(lv.price);
      ctx.save();
      ctx.setLineDash(lv.dash);
      ctx.strokeStyle = lv.color;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(padLeft, y);
      ctx.lineTo(padLeft + plotW, y);
      ctx.stroke();
      ctx.restore();
      ctx.fillStyle = lv.color;
      ctx.fillRect(padLeft + plotW + 2, y - 9, padRight - 4, 18);
      ctx.fillStyle = "#0b1220";
      ctx.font = "bold 10px ui-monospace, Menlo, Consolas, monospace";
      ctx.fillText(lv.label, padLeft + plotW + 5, y + 3);
    });

    // Etiqueta do preço atual
    const last = s.candle_atual;
    if (last && last.close >= minP && last.close <= maxP) {
      const yL = yPrice(last.close);
      const corL = last.close >= last.open ? "#10b981" : "#ef4444";
      ctx.fillStyle = corL;
      ctx.fillRect(padLeft + plotW + 2, yL - 9, padRight - 4, 18);
      ctx.fillStyle = "#052e16";
      ctx.font = "bold 11px ui-monospace, Menlo, Consolas, monospace";
      ctx.fillText(fmtPreco(last.close), padLeft + plotW + 5, yL + 4);
    }

    // Eixo X (labels espaçados)
    ctx.fillStyle = "#94a3b8";
    ctx.font = "10px ui-monospace, Menlo, Consolas, monospace";
    const stepLbl = Math.max(1, Math.floor(slice.length / 6));
    for (let i = 0; i < slice.length; i += stepLbl) {
      ctx.fillText(slice[i].label, Math.max(padLeft, xCenter(i) - 20), cssH - 8);
    }

    // Crosshair + HUD
    if (state.hoverIdx != null && state.hoverIdx >= 0 && state.hoverIdx < slice.length) {
      const cx = xCenter(state.hoverIdx);
      const cH = slice[state.hoverIdx];
      const cy = yPrice(cH.close);
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "rgba(226,232,240,0.45)";
      ctx.beginPath();
      ctx.moveTo(cx, padTop);
      ctx.lineTo(cx, cssH - padBottom);
      ctx.moveTo(padLeft, cy);
      ctx.lineTo(padLeft + plotW, cy);
      ctx.stroke();
      ctx.restore();
      atualizarHud(cH);
    } else {
      atualizarHud(last);
    }
  }



  function renderMedicao(m) {
    // Etapa 2 do robo ML: medicao do criterio, sem modelo e sem
    // vantagem afirmada antes do criterio pre-declarado.
    if (!m || !m.total_operacoes) {
      return "<br><br><b>📐 Medição do critério (Etapa 2)</b><br>" +
        "<span style='color:var(--text-muted);'>" +
        safeEsc(m.afirmacao || "Sem operações registradas com contexto ainda.") +
        "</span>";
    }
    const base = m.baselines || {};
    const contra = base.contrafactual_regra_fixa || {};
    const tudo = base.operar_tudo_avaliado || {};
    function quebra(titulo, grupos) {
      const nomes = Object.keys(grupos || {});
      if (!nomes.length) return "";
      return "<br>" + titulo + ": " + nomes.map(function (nome) {
        const g = grupos[nome];
        return safeEsc(nome) + " " + safeEsc(g.total) + " op · exp. " +
          fmtMoney(g.expectativa_liquida) + " · acerto " +
          (g.taxa_acerto_pct == null ? "—" : safeEsc(g.taxa_acerto_pct) + "%");
      }).join(" · ");
    }
    return "<br><br><b>📐 Medição do critério (Etapa 2)</b>" +
      "<br>Expectativa líquida/operação: <b>" + fmtMoney(m.expectativa_liquida) + "</b>" +
      " · IC 95%: [" + fmtMoney(m.ic95_inferior) + " , " + fmtMoney(m.ic95_superior) + "]" +
      " (" + safeEsc(m.metodo) + ", " + safeEsc(m.sessoes) + " sessões)" +
      (m.ic_cruza_zero ? " · <b>IC cruza o zero: vantagem não provada</b>" : "") +
      "<br>Taxa de acerto: <b>" + safeEsc(m.taxa_acerto_pct) + "%</b>" +
      " · IC 95% (Wilson): [" + safeEsc(m.ic95_inferior_pct) + "% , " +
      safeEsc(m.ic95_superior_pct) + "%]" +
      "<br>Baselines: não operar " + fmtMoney((base.nao_operar || {}).expectativa_liquida) +
      " · contrafactual regra fixa " +
      (contra.expectativa_liquida == null ? "sem concluídas" :
        fmtMoney(contra.expectativa_liquida) + " (" + safeEsc(contra.total) + " op)") +
      " · operar tudo avaliado " +
      (tudo.expectativa_liquida == null ? "—" :
        fmtMoney(tudo.expectativa_liquida) + " (" + safeEsc(tudo.total) + " op)") +
      quebra("Por motivo", m.por_motivo) +
      quebra("Por modo", m.por_modo) +
      "<br><span style='color:var(--text-muted);'>" + safeEsc(m.afirmacao || "") + "</span>";
  }

  function renderRegistro() {
    const el = document.getElementById("ts-registro-painel");
    const tbody = document.getElementById("ts-registro-body");
    if (!el || !state.session) return;
    const p = state.session.painel_registro || {};
    const vol = p.volume || {};
    const opp = p.oportunidades || {};
    const marco = document.getElementById("ts-registro-marco");
    if (marco) marco.textContent = vol.rotulo ? "(" + vol.rotulo + ")" : "";
    el.innerHTML =
      "Operações registradas: <b>" + safeEsc(p.total_operacoes || 0) + "</b>" +
      (p.trades_antigos_sem_contexto ? " (+" + safeEsc(p.trades_antigos_sem_contexto) + " antigos sem contexto)" : "") +
      " · Taxa de acerto: <b>" + (p.taxa_acerto_pct == null ? "—" : safeEsc(p.taxa_acerto_pct) + "% ±" + safeEsc(p.incerteza_pp) + " p.p.") + "</b>" +
      " · Expectativa líquida/operação: <b>" + (p.expectativa_liquida == null ? "—" : fmtMoney(p.expectativa_liquida)) + "</b>" +
      "<br>Bruto: " + fmtMoney(p.pnl_bruto_total) + " · Taxas: " + fmtMoney(p.taxas_total) +
      " · Corretagem: " + fmtMoney(p.corretagem_total) + " · Spread pago (já nos preços): " + fmtMoney(p.spread_pago_total) +
      " · Imposto simulado: " + fmtMoney(p.imposto_simulado_total) +
      " · <b>Líquido final: " + fmtMoney(p.pnl_liquido_final_total) + "</b>" +
      "<br>Com stop declarado: " + (p.com_stop_pct == null ? "—" : safeEsc(p.com_stop_pct) + "%") +
      " · Aderência ao plano: " + (p.aderencia_pct == null ? "—" : safeEsc(p.aderencia_pct) + "% de " + safeEsc(p.com_plano) + " com plano") +
      (vol.faltam ? " · Faltam " + safeEsc(vol.faltam) + " operações para o próximo marco" : "") +
      "<br>Oportunidades não operadas: " + safeEsc(opp.total || 0) +
      " (" + safeEsc(opp.pendentes || 0) + " pendentes, " + safeEsc(opp.concluidas || 0) + " concluídas)" +
      (opp.expectativa_contrafactual == null ? "" :
        " · expectativa contrafactual: " + fmtMoney(opp.expectativa_contrafactual)) +
      "<br><span style='color:var(--text-muted);'>" + safeEsc(p.afirmacao || "") + "</span>" +
      renderMedicao(p.medicao || {});
    if (!tbody) return;
    const recentes = p.recentes || [];
    if (recentes.length === 0) {
      tbody.innerHTML = '<tr><td colspan="9" style="text-align:center; color:var(--text-muted);">Nenhuma operação registrada com contexto ainda. Opere e feche uma posição.</td></tr>';
      return;
    }
    tbody.innerHTML = recentes.map(function (r) {
      const cls = Number(r.pnl_liquido_final || 0) >= 0 ? "ts-pos-green" : "ts-pos-red";
      return "<tr><td><strong>" + safeEsc(r.ticker) + "</strong></td>" +
        "<td>" + safeEsc(r.lado) + "</td>" +
        "<td>" + safeEsc(r.motivo_entrada) + "</td>" +
        "<td>" + fmtMoney(r.pnl_bruto) + "</td>" +
        "<td>" + fmtMoney(r.taxas) + "</td>" +
        "<td>" + fmtMoney(r.spread_pago) + "</td>" +
        "<td>" + fmtMoney(r.imposto) + " (" + safeEsc(r.regime_imposto) + ")</td>" +
        '<td class="' + cls + '"><strong>' + fmtMoney(r.pnl_liquido_final) + "</strong></td>" +
        "<td>" + safeEsc(r.aderencia) + "</td></tr>";
    }).join("");
  }

  async function registrarOportunidade() {
    if (!state.session) return;
    try {
      const data = await apiJson(
        "/api/trader-sim/sessions/" + encodeURIComponent(state.session.session_id) + "/oportunidade",
        {
          method: "POST",
          headers: csrfHeaders(true),
          body: JSON.stringify({
            motivo: document.getElementById("ts-order-motivo").value,
            motivo_texto: document.getElementById("ts-order-motivo-texto").value.trim() || null,
            quantidade_ref: parseInt(document.getElementById("ts-order-qty").value || "100", 10),
          }),
        }
      );
      aplicarEstado(data);
      toast("Oportunidade não operada registrada; contrafactual anda com o replay.", "success");
    } catch (err) {
      toast("Erro ao registrar oportunidade: " + err.message, "error");
    }
  }

  function renderBookSimulado() {
    const el = document.getElementById("ts-book-simulado");
    if (!el || !state.session) return;
    const b = state.session.book_simulado || {};
    el.innerHTML =
      "Entradas: <b>" + safeEsc(b.entradas) + "</b> · Execuções: <b>" + safeEsc(b.execucoes) +
      "</b> · Cancelamentos: <b>" + safeEsc(b.cancelamentos) + "</b> (" +
      Math.round((b.taxa_cancelamento || 0) * 100) + "%) · Spread: <b>" +
      safeEsc(b.spread_ticks) + " ticks</b> · Imbalance: <b>" + safeEsc(b.imbalance) + "</b>" +
      (b.noticia ? " · <b>Choque de notícia simulado neste passo</b>" : "") +
      "<br><span style='color:var(--text-muted);'>" + safeEsc(b.rotulo || "") + "</span>";
  }

  function renderCurso(data) {
    const prog = document.getElementById("ts-curso-progresso");
    if (prog) prog.textContent = "(" + data.concluidas + "/" + data.total + " concluídas)";
    const box = document.getElementById("ts-curso-licoes");
    if (!box) return;
    box.innerHTML = (data.licoes || []).map(function (l) {
      const opcoes = (l.opcoes || []).map(function (op, i) {
        return "<button type='button' class='btn btn-outline ts-licao-opcao' data-licao='" +
          safeEsc(l.id) + "' data-opcao='" + i + "' style='margin:0.15rem;'>" +
          safeEsc(op) + "</button>";
      }).join("");
      return "<details style='margin-bottom:0.5rem;'><summary><b>" + safeEsc(l.titulo) + "</b>" +
        (l.concluida ? " ✅" : "") + "</summary>" +
        "<p style='font-size:0.83rem;'>" + safeEsc(l.conceito) + "</p>" +
        "<p style='font-size:0.83rem;'><b>Exemplo:</b> " + safeEsc(l.exemplo) + "</p>" +
        "<p style='font-size:0.83rem;'><b>Exercício no replay:</b> " + safeEsc(l.exercicio) + "</p>" +
        "<p style='font-size:0.83rem;'><b>Conferência:</b> " + safeEsc(l.pergunta) + "</p>" +
        opcoes + "</details>";
    }).join("");
    box.querySelectorAll(".ts-licao-opcao").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        try {
          const res = await apiJson("/api/trader-sim/curso/" + btn.getAttribute("data-licao") + "/concluir", {
            method: "POST", headers: csrfHeaders(true),
            body: JSON.stringify({ opcao: Number(btn.getAttribute("data-opcao")) }),
          });
          toast(res.correta ? "Lição concluída!" : "Não é essa; relê o conceito e tenta de novo.",
                res.correta ? "success" : "error");
          renderCurso(res);
        } catch (err) { toast("Falha no curso: " + err.message, "error"); }
      });
    });
  }

  async function carregarCurso() {
    try { renderCurso(await apiJson("/api/trader-sim/curso")); }
    catch (err) { /* curso e complementar; nao trava o simulador */ }
  }

  async function rodarEstudoBook() {
    const el = document.getElementById("ts-estudo-book");
    const ticker = document.getElementById("ts-ticker").value;
    el.textContent = "Rodando estudo no book simulado...";
    try {
      const r = await apiJson("/api/trader-sim/estudo-book?ticker=" + encodeURIComponent(ticker));
      el.innerHTML =
        "<b>" + safeEsc(r.ticker) + "</b> · calibração: " + safeEsc(r.fonte_calibracao) +
        "<br>Amostras: " + safeEsc(r.amostras) + " (treino " + safeEsc(r.treino) +
        ", teste fora da amostra " + safeEsc(r.teste) + ")" +
        "<br>Acurácia no teste: <b>" + safeEsc(r.acuracia_teste_pct) + "%</b> · baseline trivial: " +
        safeEsc(r.baseline_sempre_alta_pct) + "%" +
        "<br>Operações no teste: " + safeEsc(r.operacoes_teste) +
        " · retorno médio líquido/operação: <b>" + safeEsc(r.retorno_medio_liquido_pct) + "%</b>" +
        " · total líquido: " + safeEsc(r.retorno_total_liquido_pct) + "%" +
        "<br><b>Conclusão:</b> " + safeEsc(r.conclusao) +
        "<br><span style='color:var(--text-muted);'>" + safeEsc(r.criterio_declarado) + "</span>";
    } catch (err) { el.textContent = "Falha no estudo: " + err.message; }
  }

  function setupEventos() {
    document.getElementById("ts-btn-nova").addEventListener("click", criarNovaSessao);
    ["ts-order-qty", "ts-order-sl", "ts-order-price", "ts-order-type"].forEach(function (id) {
      const el = document.getElementById(id);
      if (el) { el.addEventListener("input", atualizarPreviewRisco); el.addEventListener("change", atualizarPreviewRisco); }
    });
    document.getElementById("ts-btn-step").addEventListener("click", function () { avancarCandles(1); });
    document.getElementById("ts-btn-play").addEventListener("click", function () {
      if (state.replayTimer) pausarReplay();
      else iniciarReplay();
    });
    document.getElementById("ts-speed").addEventListener("change", function () {
      if (state.replayTimer) iniciarReplay();
    });
    document.getElementById("ts-toggle-ema9").addEventListener("change", desenharGrafico);
    document.getElementById("ts-toggle-ema21").addEventListener("change", desenharGrafico);

    document.getElementById("ts-btn-buy").addEventListener("click", function () { enviarOrdem("BUY"); });
    document.getElementById("ts-btn-sell").addEventListener("click", function () { enviarOrdem("SELL"); });
    document.getElementById("ts-btn-flatten").addEventListener("click", zerarPosicao);
    document.getElementById("ts-btn-oportunidade").addEventListener("click", registrarOportunidade);

    document.querySelectorAll(".ts-qty-chips button").forEach(function (btn) {
      btn.addEventListener("click", function () {
        document.getElementById("ts-order-qty").value = btn.getAttribute("data-qty");
      });
    });

    document.querySelectorAll(".ts-tab-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        document.querySelectorAll(".ts-tab-btn").forEach(function (b) { b.classList.remove("active"); });
        btn.classList.add("active");
        const alvo = btn.getAttribute("data-tab");
        document.getElementById("ts-tab-posicao").style.display = alvo === "posicao" ? "block" : "none";
        document.getElementById("ts-tab-diario").style.display = alvo === "diario" ? "block" : "none";
        document.getElementById("ts-tab-sessoes").style.display = alvo === "sessoes" ? "block" : "none";
        if (alvo === "sessoes") carregarSessoes();
      });
    });

    document.getElementById("ts-zoom-in").addEventListener("click", function () {
      state.visibleCount = Math.max(20, state.visibleCount - 15);
      desenharGrafico();
    });
    document.getElementById("ts-zoom-out").addEventListener("click", function () {
      state.visibleCount = Math.min(250, state.visibleCount + 15);
      desenharGrafico();
    });
    document.getElementById("ts-zoom-reset").addEventListener("click", function () {
      state.visibleCount = 60;
      state.panOffset = 0;
      desenharGrafico();
    });

    const canvas = document.getElementById("ts-chart-canvas");
    canvas.addEventListener("mousemove", function (e) {
      const rect = canvas.getBoundingClientRect();
      const x = e.clientX - rect.left;
      if (state.dragging) {
        const dx = e.clientX - state.dragStartX;
        const deltaBars = Math.round(dx / 10);
        state.panOffset = Math.max(0, state.dragStartOffset + deltaBars);
        desenharGrafico();
        return;
      }
      const jan = obterJanela();
      const len = jan.end - jan.start;
      if (len <= 0) return;
      const plotW = rect.width - 88;
      const rel = (x - 10) / Math.max(plotW, 1);
      if (rel >= 0 && rel <= 1) {
        state.hoverIdx = Math.min(len - 1, Math.max(0, Math.floor(rel * len)));
      } else {
        state.hoverIdx = null;
      }
      desenharGrafico();
    });
    canvas.addEventListener("mousedown", function (e) {
      state.dragging = true;
      state.dragStartX = e.clientX;
      state.dragStartOffset = state.panOffset;
    });
    window.addEventListener("mouseup", function () { state.dragging = false; });
    canvas.addEventListener("mouseleave", function () {
      state.hoverIdx = null;
      desenharGrafico();
    });
    canvas.addEventListener("wheel", function (e) {
      e.preventDefault();
      state.visibleCount = Math.max(20, Math.min(250, state.visibleCount + (e.deltaY > 0 ? 10 : -10)));
      desenharGrafico();
    }, { passive: false });

    window.addEventListener("resize", desenharGrafico);
    document.getElementById("ts-btn-estudo-book").addEventListener("click", rodarEstudoBook);
  }

  async function inicializar() {
    setupEventos();
    try {
      const res = await apiJson("/api/trader-sim/sessions");
      const list = res.sessions || [];
      if (list.length > 0 && list[0].status === "ativa") {
        await carregarSessao(list[0].id);
      } else {
        await criarNovaSessao();
      }
      carregarSessoes();
      carregarCurso();
    } catch (err) {
      toast("Falha ao inicializar simulador: " + err.message, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", inicializar);
})();
