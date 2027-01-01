/**
 * Barsi Quant IA - Lógica dos Insights da IA (RLHF & Chain-of-Thought)
 */

let insightsData = [];
let filtroDecisao = 'TODOS';
let pendingFeedback = {};
let feedbackDebounceTimer = null;
const PAGE_SIZE = 10;
let currentPage = 0;

async function carregarInsights() {
  try {
    const res = await fetch("/api/insights");
    const data = await res.json();
    insightsData = data.items || [];

    document.getElementById("stat-concordancia").innerText = `${data.taxa_concordancia}%`;
    document.getElementById("stat-concordancia-sub").innerText = `${data.validados_count} de ${data.total_count} análises validadas`;
    document.getElementById("stat-total-insights").innerText = data.total_count;
    document.getElementById("stat-acumular").innerText = data.acumular_count;
    document.getElementById("stat-aguardar").innerText = data.aguardar_count;

    // P4: Restaura filtro persistido no localStorage
    try {
      const salvo = localStorage.getItem('insights_filter');
      if (salvo && ['TODOS', 'ACUMULAR', 'AGUARDAR'].includes(salvo)) {
        filtroDecisao = salvo;
      }
    } catch (e) { }
    atualizarBotoesFiltro(filtroDecisao);

    renderizarCards();
  } catch (err) {
    document.getElementById("cards-container").innerHTML = `<div class="e36">Erro ao carregar insights: ${esc(err)}</div>`;
  }
}

function filtrarCards(decisao, btnEl) {
  filtroDecisao = decisao;
  currentPage = 0;
  try {
    localStorage.setItem('insights_filter', decisao);
  } catch (e) { }
  atualizarBotoesFiltro(decisao);
  renderizarCards();
}

function atualizarBotoesFiltro(decisao) {
  document.querySelectorAll('.actions-bar .btn-filter').forEach(b => {
    const d = b.getAttribute('data-decisao');
    if (d === decisao) {
      b.style.borderColor = 'var(--accent)';
      b.style.color = '#fff';
    } else {
      b.style.borderColor = 'var(--border)';
      b.style.color = 'var(--text-muted)';
    }
  });
}

function mudarPagina(delta) {
  currentPage += delta;
  renderizarCards();
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

function renderizarCards() {
  const container = document.getElementById("cards-container");
  const paginationEl = document.getElementById("pagination-controls");
  container.innerHTML = "";

  const filtrados = insightsData.filter(item => {
    if (filtroDecisao === 'TODOS') return true;
    return item.acao_sugerida === filtroDecisao;
  });

  if (filtrados.length === 0) {
    container.innerHTML = `<div class="e38 e299 e276 e159">Nenhum insight encontrado para este filtro.</div>`;
    if (paginationEl) paginationEl.innerHTML = "";
    return;
  }

  const totalPages = Math.ceil(filtrados.length / PAGE_SIZE);
  if (currentPage >= totalPages) currentPage = totalPages - 1;
  if (currentPage < 0) currentPage = 0;

  const start = currentPage * PAGE_SIZE;
  const pageItems = filtrados.slice(start, start + PAGE_SIZE);

  pageItems.forEach(item => {
    const isAcumular = item.acao_sugerida === "ACUMULAR";
    const badgeClass = isAcumular ? "badge-acumular" : "badge-aguardar";
    const margemColor = item.margem >= 0 ? "var(--green)" : "var(--red)";

    const feedbackAtual = item.feedback_usuario || "";
    const isConcordo = feedbackAtual.toUpperCase().includes("CONCORDO");
    const isDiscordo = feedbackAtual.toUpperCase().includes("DISCORDO");

    const card = document.createElement("div");
    card.className = "card";
    card.style.margin = "0";
    card.style.display = "flex";
    card.style.flexDirection = "column";
    card.style.justifyContent = "space-between";

    card.innerHTML = `
      <div>
        <div class="e105 e365 e282 e344">
          <div>
            <strong class="e189 e30">${esc(item.ticker)}</strong>
            <div class="e177 e38">${esc(item.empresa || '')} • <span class="e32">${esc(item.setor || 'B.E.S.T.')}</span></div>
          </div>
          <span class="${esc(badgeClass)} e184">${esc(item.acao_sugerida)}</span>
        </div>

        <div class="e106 e369 e225 e335 e141 e344 e276">
          <div>
            <div class="e178 e38">COTAÇÃO</div>
            <div class="e294">R$ ${item.preco.toFixed(2)}</div>
          </div>
          <div>
            <div class="e178 e38">PREÇO TETO</div>
            <div class="e294">R$ ${item.teto.toFixed(2)}</div>
          </div>
          <div>
            <div class="e178 e38">MARGEM</div>
            <div data-estilo="font-weight: 700; color: ${margemColor};">${item.margem.toFixed(1)}%</div>
          </div>
        </div>

        <div class="e105 e365 e279 e224 e77 e335 e134 e345 e176">
          <span class="e38">Sustentabilidade Proventos (ML-2):</span>
          <span id="payout-pill-${esc(item.ticker)}" data-ticker="${esc(item.ticker)}" data-on-click="abrirModalPayout" data-on-click-args='["@dataset.ticker"]' class="e83 e105 e279 e2 e118 e337 e294 e240 e173" title="Clique para ver explicabilidade matemática dos fatores">
            ⏳ Carregando...
          </span>
        </div>

        <div class="e349">
          <div class="e173 e360 e38 e338 e295">Raciocínio da IA (Chain-of-Thought):</div>
          <p class="e180 e22 e304 e218 e139 e335 e77">
            ${esc(item.insight_ia || 'Margem de segurança atrativa para acúmulo previdenciário com base no Método Barsi.')}
          </p>
        </div>
      </div>

      <div>
        <div class="e173 e360 e38 e341 e295">
          Validação Humana (RLHF):
          ${feedbackAtual ? `<span class="e35 e359 e297 e311">✓ Atual: ${esc(feedbackAtual)}</span>` : ''}
        </div>

        <div class="e105 e7 e342">
          <button data-ticker="${esc(item.ticker)}" data-on-click="enviarFeedback" data-on-click-args='["@dataset.ticker","CONCORDO"]' class="btn ${isConcordo ? 'btn-green' : 'btn-outline'} e15 e363 e184">
            👍 Concordo
          </button>
          <button data-ticker="${esc(item.ticker)}" data-on-click="enviarFeedback" data-on-click-args='["@dataset.ticker","DISCORDO"]' class="btn ${isDiscordo ? 'btn-amber' : 'btn-outline'} e15 e363 e184">
            👎 Discordo
          </button>
        </div>

        <div class="e105 e2">
          <input type="text" id="custom-fb-${esc(item.ticker)}" class="tbl-input e177" placeholder="Justificativa ou nota personalizada..." value="${(feedbackAtual !== 'CONCORDO' && feedbackAtual !== 'DISCORDO') ? esc(feedbackAtual) : ''}" />
          <button data-ticker="${esc(item.ticker)}" data-on-click="enviarCustomFeedback" data-on-click-args='["@dataset.ticker"]' class="btn btn-outline e122 e175">Salvar</button>
        </div>
      </div>
    `;

    container.appendChild(card);
  });

  if (paginationEl) {
    if (totalPages > 1) {
      paginationEl.innerHTML = `
        <button class="btn btn-outline e110 e82" data-on-click="mudarPagina" data-on-click-args='[-1]' ${currentPage === 0 ? 'disabled' : ''}>◀ Anterior</button>
        <span class="e181 e38">Página <strong>${currentPage + 1}</strong> de <strong>${totalPages}</strong> (${filtrados.length} análises)</span>
        <button class="btn btn-outline e110 e82" data-on-click="mudarPagina" data-on-click-args='[1]' ${currentPage >= totalPages - 1 ? 'disabled' : ''}>Próxima ▶</button>
      `;
    } else {
      paginationEl.innerHTML = "";
    }
  }

  // Carrega assincronamente os pills de probabilidade de proventos (ML-2)
  carregarPillsPayoutParaPagina(pageItems);
}

const PAYOUT_FEATURE_MAP_INSIGHTS = {
  "payout_ratio": { label: "Sustentabilidade Payout", icon: "⚖️" },
  "dividend_yield": { label: "Yield Projetado (>6%)", icon: "💰" },
  "debt_ebitda_inv": { label: "Saúde Financeira (Dívida)", icon: "⚠️" },
  "roe": { label: "Rentabilidade (ROE)", icon: "📈" },
  "perenidade_setor": { label: "Perenidade (B.E.S.T.)", icon: "🏛️" },
  "margem_seguranca": { label: "Margem de Segurança", icon: "🛡️" },
  "anos_pagando": { label: "Histórico de Pagamento", icon: "🌱" },
  "volatilidade_inv": { label: "Estabilidade de Preço", icon: "📊" }
};

const _payoutCache = {};

function getCachedPayout(ticker) {
  const entry = _payoutCache[ticker];
  if (!entry) return null;
  if (Date.now() - entry.ts > 5 * 60 * 1000) {
    delete _payoutCache[ticker];
    return null;
  }
  return entry.data;
}

function setCachedPayout(ticker, data) {
  _payoutCache[ticker] = { data, ts: Date.now() };
}

async function carregarPillsPayoutParaPagina(pageItems) {
  await Promise.all(pageItems.map(async (item) => {
    const el = document.getElementById(`payout-pill-${item.ticker}`);
    if (!el) return;
    try {
      let data = getCachedPayout(item.ticker);
      if (!data) {
        const res = await fetch(`/api/payout/score/${encodeURIComponent(item.ticker)}`);
        if (!res.ok) return;
        data = await res.json();
        setCachedPayout(item.ticker, data);
      }
      const scorePct = (data.score * 100).toFixed(0);
      let bg = "rgba(16, 185, 129, 0.15)";
      let color = "#34d399";
      let border = "1px solid rgba(16, 185, 129, 0.35)";
      if (data.score < 0.40) {
        bg = "rgba(239, 68, 68, 0.15)";
        color = "#f87171";
        border = "1px solid rgba(239, 68, 68, 0.35)";
      } else if (data.score < 0.70) {
        bg = "rgba(245, 158, 11, 0.15)";
        color = "#fbbf24";
        border = "1px solid rgba(245, 158, 11, 0.35)";
      }
      el.title = "Score DSS: alto = sem sinal de corte, não certeza (95%+ sustentou 96,9% fora da amostra; 90–95%, 84,0%)";
      el.innerHTML = `<span>${esc(data.badge || '🟢')}</span> <span>${scorePct}% ${esc(data.label || '')}</span>`;
      el.style.background = bg;
      el.style.color = color;
      el.style.border = border;
    } catch (e) {
      if (el) el.innerHTML = `<span class="e38">Indisponível</span>`;
    }
  }));
}

async function abrirModalPayout(ticker) {
  const modal = document.getElementById("modal-payout-insights");
  const loading = document.getElementById("modal-payout-loading");
  const body = document.getElementById("modal-payout-body");
  if (!modal) return;

  modal.style.display = "flex";
  loading.style.display = "block";
  body.style.display = "none";

  document.getElementById("modal-payout-ticker").innerText = ticker;
  const item = insightsData.find(i => i.ticker === ticker);
  document.getElementById("modal-payout-empresa").innerText = item ? `${item.empresa || ''} • Setor: ${item.setor || 'B.E.S.T.'}` : '';

  try {
    let data = getCachedPayout(ticker);
    if (!data) {
      const res = await fetch(`/api/payout/score/${encodeURIComponent(ticker)}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      data = await res.json();
      setCachedPayout(ticker, data);
    }

    loading.style.display = "none";
    body.style.display = "block";

    const scorePct = (data.score * 100).toFixed(1);
    const scoreEl = document.getElementById("modal-payout-score");
    const labelEl = document.getElementById("modal-payout-label");
    const statusEl = document.getElementById("modal-payout-status-modelo");

    scoreEl.innerText = `${scorePct}%`;
    document.getElementById("modal-payout-badge").innerText = data.badge || "🟢";
    labelEl.innerText = data.label || "SUSTENTÁVEL";
    document.getElementById("modal-payout-logit").innerText = data.logit !== undefined ? data.logit.toFixed(2) : "0.00";
    document.getElementById("modal-payout-intercept").innerText = data.intercept !== undefined ? data.intercept.toFixed(2) : "0.00";

    if (data.score >= 0.70) {
      scoreEl.style.color = "var(--green)";
      labelEl.style.background = "rgba(16, 185, 129, 0.15)";
      labelEl.style.color = "#34d399";
      labelEl.style.border = "1px solid rgba(16, 185, 129, 0.35)";
    } else if (data.score >= 0.40) {
      scoreEl.style.color = "var(--amber)";
      labelEl.style.background = "rgba(245, 158, 11, 0.15)";
      labelEl.style.color = "#fbbf24";
      labelEl.style.border = "1px solid rgba(245, 158, 11, 0.35)";
    } else {
      scoreEl.style.color = "var(--red)";
      labelEl.style.background = "rgba(239, 68, 68, 0.15)";
      labelEl.style.color = "#f87171";
      labelEl.style.border = "1px solid rgba(239, 68, 68, 0.35)";
    }

    statusEl.innerText = data.model_version === "gbm_walk_forward" ? "🟢 GBM walk-forward" : (data.is_loaded ? "🟢 Modelo Treinado (LR)" : "🟡 Baseline Barsi");

    renderizarBarrasPayoutModal(data.contributions || {});
  } catch (err) {
    loading.style.display = "block";
    loading.innerHTML = `<span class="e38">Erro ao obter dados de sustentabilidade: ${err.message}</span>`;
  }
}

function fecharModalPayout() {
  const modal = document.getElementById("modal-payout-insights");
  if (modal) modal.style.display = "none";
}

function renderizarBarrasPayoutModal(contribs) {
  const container = document.getElementById("modal-payout-bars");
  if (!container) return;
  container.innerHTML = "";

  const entries = Object.entries(contribs);
  if (entries.length === 0) {
    container.innerHTML = `<div class="e175 e38">Sem fatores decompostos.</div>`;
    return;
  }

  entries.sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]));
  const maxVal = Math.max(...entries.map(e => Math.abs(e[1])), 1.0);

  entries.forEach(([key, val]) => {
    const meta = PAYOUT_FEATURE_MAP_INSIGHTS[key] || { label: key, icon: "•" };
    const isPositive = val >= 0;
    const widthPct = Math.min(100, Math.max(8, Math.round((Math.abs(val) / maxVal) * 100)));
    const color = isPositive ? "#10b981" : "#ef4444";
    const sign = isPositive ? "+" : "";

    const row = document.createElement("div");
    row.style.display = "flex";
    row.style.flexDirection = "column";
    row.style.gap = "0.2rem";
    row.style.fontSize = "0.75rem";

    row.innerHTML = `
      <div class="e105 e365 e279">
        <span class="e22">${esc(meta.icon)} ${esc(meta.label)}</span>
        <strong data-estilo="color:${color}; font-family:monospace;">${sign}${val.toFixed(2)}</strong>
      </div>
      <div class="e42 e93 e240 e333 e166">
        <div data-estilo="height:100%; width:${widthPct}%; background:${color}; border-radius:3px;"></div>
      </div>
    `;
    container.appendChild(row);
  });
}

function enviarFeedback(ticker, voto) {
  // 1. Atualização Otimista na Interface
  pendingFeedback[ticker] = voto;
  const item = insightsData.find(i => i.ticker === ticker);
  if (item) {
    item.feedback_usuario = voto;
    renderizarCards();
  }
  showToast(`Gravado ${voto} para ${ticker} (salvando em lote...)`);

  // 2. Debounce de 2000ms para envio consolidado em batch
  if (feedbackDebounceTimer) clearTimeout(feedbackDebounceTimer);
  feedbackDebounceTimer = setTimeout(enviarBatchFeedback, 2000);
}

async function enviarBatchFeedback() {
  const tickers = Object.keys(pendingFeedback);
  if (tickers.length === 0) return;

  const payload = {
    items: tickers.map(t => ({ ticker: t, feedback: pendingFeedback[t] }))
  };
  pendingFeedback = {};

  try {
    const res = await fetch("/api/insights/feedback/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const out = await res.json();
    showToast(`✓ ${out.count} feedback(s) salvos com sucesso no SQLite!`, "success");
  } catch (err) {
    showToast("Erro ao sincronizar feedbacks em lote: " + err, "error");
  }
}

function enviarCustomFeedback(ticker) {
  const input = document.getElementById(`custom-fb-${ticker}`);
  const texto = (input.value || "").trim();
  if (!texto) return;
  enviarFeedback(ticker, texto);
}

window.addEventListener("beforeunload", () => {
  const tickers = Object.keys(pendingFeedback);
  if (tickers.length > 0) {
    const payload = {
      items: tickers.map(t => ({ ticker: t, feedback: pendingFeedback[t] }))
    };
    fetch("/api/insights/feedback/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      keepalive: true
    });
  }
});

async function executarSync() {
  try {
    showToast("Executando análise completa de mercado...");
    const res = await fetch("/api/run", { method: "POST" });
    await res.json();
    showToast("Novos insights gerados com sucesso!");
    carregarInsights();
  } catch (err) {
    showToast("Erro na análise: " + err, "error");
  }
}

async function carregarAlertasTese() {
  const section = document.getElementById("thesis-alerts-section");
  const listEl = document.getElementById("thesis-alerts-list");
  if (!section || !listEl) return;

  try {
    const res = await fetch("/api/early-warning/alerts");
    if (!res.ok) return;
    const data = await res.json();
    const alerts = data.alerts || [];

    if (alerts.length === 0) {
      section.style.display = "none";
      listEl.innerHTML = "";
      return;
    }

    section.style.display = "block";
    listEl.innerHTML = "";

    alerts.forEach(alert => {
      const isCritical = alert.severity === "CRITICAL";
      const borderCol = isCritical ? "rgba(239, 68, 68, 0.4)" : "rgba(245, 158, 11, 0.4)";
      const bgCol = isCritical ? "rgba(239, 68, 68, 0.12)" : "rgba(245, 158, 11, 0.12)";
      const badgeCol = isCritical ? "#ef4444" : "#f59e0b";

      const item = document.createElement("div");
      item.style.cssText = `background: ${bgCol}; border: 1px solid ${borderCol}; border-radius: 6px; padding: 0.85rem; display: flex; justify-content: space-between; align-items: flex-start; gap: 1rem;`;
      item.innerHTML = `
        <div class="e15">
          <div class="e105 e279 e7 e339 e170">
            <strong class="e30 e186">${alert.ticker}</strong>
            <span data-estilo="background: ${badgeCol}; color: #000; font-size: 0.7rem; font-weight: 700; padding: 0.15rem 0.4rem; border-radius: 4px;">
              ${alert.severity} • ${alert.category.replace('_', ' ')}
            </span>
            <span class="e175 e38">
              Detectado em ${new Date(alert.detected_at).toLocaleDateString()}
            </span>
          </div>
          <div class="e181 e30 e339">
            ${alert.news_title}
          </div>
          <div class="e177 e38 e256">
            "${alert.snippet}"
          </div>
          ${alert.news_url ? `<div class="e261"><a href="${alert.news_url}" target="_blank" rel="noopener noreferrer" class="e175 e32">🔗 Ler notícia na fonte</a></div>` : ''}
        </div>
        <button class="btn btn-outline e175 e120 e326" data-on-click="dispensarAlertaTese" data-on-click-args='[${alert.id}]'>
          Dispensar
        </button>
      `;
      listEl.appendChild(item);
    });
  } catch (e) {
    console.warn("Erro ao buscar alertas de tese:", e);
  }
}

async function escanearAlertasTese() {
  const btn = document.getElementById("btn-scan-alerts");
  if (btn) {
    btn.disabled = true;
    btn.innerText = "⏳ Escaneando...";
  }
  try {
    showToast("Iniciando varredura de notícias via Google News RSS...");
    const res = await fetch("/api/early-warning/scan", { method: "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Erro na varredura");

    if (data.alerts_found > 0) {
      showToast(`⚠️ Atenção: ${data.alerts_found} alerta(s) de risco identificados!`, "error");
    } else {
      showToast("✓ Nenhuma ameaça de tese detectada nas notícias recentes.", "success");
    }
    await carregarAlertasTese();
  } catch (err) {
    showToast("Erro ao escanear notícias: " + err.message, "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerText = "🔍 Escanear Notícias Agora";
    }
  }
}

async function dispensarAlertaTese(id) {
  try {
    const res = await fetch(`/api/early-warning/${id}/dismiss`, { method: "POST" });
    if (!res.ok) throw new Error("Erro ao dispensar alerta");
    showToast("Alerta dispensado.");
    await carregarAlertasTese();
  } catch (e) {
    showToast(e.message, "error");
  }
}

window.addEventListener("DOMContentLoaded", () => {
  carregarInsights();
  carregarAlertasTese();
});

