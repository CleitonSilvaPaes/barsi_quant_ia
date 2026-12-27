/**
 * Barsi Quant IA - Conciliação e Upload de Extratos Bancários (OFX)
 */

const CHAVE_LIMITE_EXTRATOS = "barsi-extratos-limite-por-pagina";
function limiteSalvoExtratos() {
  const salvo = parseInt(localStorage.getItem(CHAVE_LIMITE_EXTRATOS) || "", 10);
  return Number.isFinite(salvo) ? Math.max(10, Math.min(salvo, 100)) : 10;
}
let limitePorPagina = limiteSalvoExtratos();
let proximoOffset = 0;
let offsetPaginaAtual = 0;
let carregandoTransacoes = false;
let fimDasTransacoes = false;
let geracaoTransacoes = 0;
let totalTransacoes = 0;
let buscaAtual = "";
let categoriaAtual = "";
let todasCategorias = [];
let transacoesCarregadas = [];
let listaAnomalias = [];
let modeloAnomaliaCarregado = true;

function getValidTargetMonth() {
  const input = document.getElementById("target-month-input");
  const val = (input?.value || "").trim();
  if (!val) return "";
  if (!/^\d{4}-\d{2}$/.test(val)) {
    showToast("Mês alvo inválido. Use o formato YYYY-MM (ex: 2026-11).", "error");
    throw new Error("Formato inválido de mês alvo (esperado: YYYY-MM)");
  }
  const parts = val.split("-");
  const ano = parseInt(parts[0], 10);
  const mes = parseInt(parts[1], 10);
  if (ano < 2020 || ano > 2100 || mes < 1 || mes > 12) {
    showToast("Mês alvo fora da faixa permitida (2020 a 2100).", "error");
    throw new Error("Mês alvo fora da faixa permitida");
  }
  return val;
}

async function uploadExtrato(file) {
  if (!file) return;
  let targetMonth = "";
  try {
    targetMonth = getValidTargetMonth();
  } catch (e) {
    return;
  }
  const log = document.getElementById("extrato-log");
  log.style.display = "block";
  log.innerText = `[${new Date().toLocaleTimeString()}] Enviando '${file.name}' para processamento...`;

  const formData = new FormData();
  formData.append("file", file);

  try {
    const url = targetMonth ? `/api/upload-extrato?target_month=${encodeURIComponent(targetMonth)}` : "/api/upload-extrato";
    const res = await fetch(url, { method: "POST", body: formData });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(errData.detail || `Erro HTTP ${res.status}`);
    }
    const out = await res.json();
    log.innerText = `[${new Date().toLocaleTimeString()}] ✅ Arquivo '${out.filename}' recebido e processado com sucesso! Meses conciliados: ${out.meses.join(', ')}.`;
    showToast("Extrato importado com sucesso!");
    carregarExtratos();
    carregarAnomalias();
  } catch (err) {
    log.innerText = `[${new Date().toLocaleTimeString()}] ❌ Erro ao enviar extrato: ` + err;
    showToast("Falha no upload do extrato: " + err.message, "error");
  }
}

async function conciliarExtratos() {
  let targetMonth = "";
  try {
    targetMonth = getValidTargetMonth();
  } catch (e) {
    return;
  }
  const log = document.getElementById("extrato-log");
  log.style.display = "block";
  log.innerText = `[${new Date().toLocaleTimeString()}] Conciliando extratos OFX locais com o orçamento...`;
  try {
    const url = targetMonth ? `/api/extratos?target_month=${encodeURIComponent(targetMonth)}` : "/api/extratos";
    const res = await fetch(url, { method: "POST" });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(errData.detail || `Erro HTTP ${res.status}`);
    }
    const out = await res.json();
    log.innerText = `[${new Date().toLocaleTimeString()}] ✅ Conciliação concluída! Meses atualizados: ${out.meses.join(', ')}. Ativos conciliados: ${out.reconciled_positions || 0}.`;
    showToast(out.message || "Extratos conciliados com sucesso!");
    carregarExtratos();
    carregarAnomalias();
  } catch (err) {
    log.innerText = `[${new Date().toLocaleTimeString()}] ❌ Erro: ` + err;
    showToast("Erro na conciliação: " + err.message, "error");
  }
}

async function arquivarExtratos() {
  const log = document.getElementById("extrato-log");
  log.style.display = "block";
  log.innerText = `[${new Date().toLocaleTimeString()}] Arquivando extratos processados...`;
  try {
    const res = await fetch("/api/extratos/arquivar", { method: "POST" });
    const out = await res.json();
    log.innerText = `[${new Date().toLocaleTimeString()}] 📦 ${out.message}`;
    showToast(out.message);
  } catch (err) {
    log.innerText = `[${new Date().toLocaleTimeString()}] ❌ Erro ao arquivar: ` + err;
    showToast("Erro ao arquivar extratos", "error");
  }
}

async function sincronizarTVBox() {
  const log = document.getElementById("extrato-log");
  log.style.display = "block";
  log.innerText = `[${new Date().toLocaleTimeString()}] Conectando na TV Box via SSH...`;
  try {
    const res = await fetch("/api/sync-tvbox", { method: "POST" });
    const out = await res.json();
    log.innerText = `[${new Date().toLocaleTimeString()}] ✅ TV Box atualizada com sucesso! (${out.tvbox_ip})`;
    showToast("TV Box sincronizada!");
  } catch (err) {
    log.innerText = `[${new Date().toLocaleTimeString()}] ❌ Erro: ` + err;
    showToast("Erro na sincronização", "error");
  }
}

// ------------------- GESTÃO DE CATEGORIAS (CRUD) -------------------
async function carregarCategorias() {
  try {
    const res = await fetch("/api/categories");
    if (!res.ok) return;
    const data = await res.json();
    todasCategorias = data.categories || [];

    // Popula filtro de categorias na barra de busca
    const optionsHtml = todasCategorias.map(c => `<option value="${esc(c.name)}">${esc(c.name)}</option>`).join("");
    const selectFiltro = document.getElementById("filtro-cat-transacoes");
    if (selectFiltro) {
      const valorAtual = selectFiltro.value;
      selectFiltro.innerHTML = `<option value="">Todas as Categorias</option>${optionsHtml}`;
      selectFiltro.value = valorAtual;
    }

    // Popula select do modal de edição de transação
    const selectEdit = document.getElementById("edit-t-cat");
    if (selectEdit) {
      selectEdit.innerHTML = optionsHtml;
    }

    renderizarListaCategorias();
  } catch (e) {
    console.warn("Erro ao buscar categorias:", e);
  }
}

function renderizarListaCategorias() {
  const tbody = document.getElementById("categorias-lista-body");
  if (!tbody) return;

  if (todasCategorias.length === 0) {
    tbody.innerHTML = `<tr><td colspan="3" style="text-align:center; color:var(--text-muted); padding:1rem;">Nenhuma categoria encontrada.</td></tr>`;
    return;
  }

  tbody.innerHTML = todasCategorias.map(c => `
      <tr>
        <td style="padding:0.5rem 0.8rem; font-weight:600;">${esc(c.name)}</td>
        <td style="padding:0.5rem 0.8rem;"><span class="badge-aguardar" style="font-size:0.75rem; text-transform:uppercase;">${esc(c.kind)}</span></td>
        <td style="padding:0.5rem 0.8rem; text-align:center; white-space:nowrap;">
          <button class="btn btn-outline" onclick="editarCategoria(${Number(c.id) || 0}, '${esc(c.name)}', '${esc(c.kind)}')" style="padding:0.15rem 0.4rem; font-size:0.75rem;" title="Editar">✏️</button>
          <button class="btn btn-outline" onclick="excluirCategoria(${Number(c.id) || 0}, '${esc(c.name)}')" style="padding:0.15rem 0.4rem; font-size:0.75rem; color:var(--red);" title="Excluir">🗑️</button>
        </td>
      </tr>
    `).join("");
}

function abrirModalCategorias() {
  const m = document.getElementById("modal-categorias");
  if (m) {
    m.style.display = "flex";
    carregarCategorias();
  }
}

function fecharModalCategorias() {
  const m = document.getElementById("modal-categorias");
  if (m) m.style.display = "none";
}

async function adicionarCategoria(e) {
  e.preventDefault();
  const nomeInput = document.getElementById("nova-cat-nome");
  const tipoInput = document.getElementById("nova-cat-tipo");
  const name = nomeInput.value.trim();
  const kind = tipoInput.value;
  if (!name) return;

  try {
    const res = await fetch("/api/categories", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, kind })
    });
    const data = await res.json();
    if (res.ok) {
      showToast(`Categoria '${name}' adicionada com sucesso!`);
      nomeInput.value = "";
      await carregarCategorias();
    } else {
      showToast(data.detail || "Erro ao adicionar categoria", "error");
    }
  } catch (err) {
    showToast("Erro na requisição: " + err, "error");
  }
}

async function editarCategoria(id, nomeAtual, tipoAtual) {
  const novoNome = prompt("Novo nome para a categoria:", nomeAtual);
  if (novoNome === null) return;
  const nomeFinal = novoNome.trim();
  if (!nomeFinal) {
    showToast("O nome da categoria não pode ser vazio.", "error");
    return;
  }
  const novoTipo = prompt("Tipo da categoria (fixa, variavel, tributo, reserva, investimento, entrada):", tipoAtual);
  if (novoTipo === null) return;

  try {
    const res = await fetch(`/api/categories/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: nomeFinal, kind: novoTipo.trim().toLowerCase(), active: true })
    });
    const data = await res.json();
    if (res.ok) {
      showToast("Categoria atualizada com sucesso!");
      await carregarCategorias();
      carregarExtratos();
    } else {
      showToast(data.detail || "Erro ao atualizar categoria", "error");
    }
  } catch (err) {
    showToast("Erro na requisição: " + err, "error");
  }
}

async function excluirCategoria(id, nome) {
  if (!confirm(`Deseja realmente excluir a categoria '${nome}'?`)) return;
  try {
    const res = await fetch(`/api/categories/${id}`, { method: "DELETE" });
    const data = await res.json();
    if (res.ok) {
      showToast("Categoria excluída com sucesso!");
      await carregarCategorias();
    } else {
      showToast(data.detail || "Erro ao excluir categoria", "error");
    }
  } catch (err) {
    showToast("Erro na requisição: " + err, "error");
  }
}

// ------------------- LISTAGEM COM SCROLL INFINITO -------------------
// Carrega de limitePorPagina em limitePorPagina (10 a 100, preferencia
// salva no navegador); ao chegar perto do fim da lista, busca a proxima
// pagina e anexa. Requisicao paginada comum, leve para a TV Box.
let debounceTimer = null;
function onSearchInput() {
  clearTimeout(debounceTimer);
  debounceTimer = setTimeout(() => {
    buscaAtual = (document.getElementById("filtro-busca-transacoes")?.value || "").trim();
    carregarExtratos();
  }, 250);
}

function onCategoryChange() {
  categoriaAtual = document.getElementById("filtro-cat-transacoes")?.value || "";
  carregarExtratos();
}

function onLimitChange(val) {
  limitePorPagina = Math.max(10, Math.min(parseInt(val, 10) || 10, 100));
  localStorage.setItem(CHAVE_LIMITE_EXTRATOS, String(limitePorPagina));
  carregarExtratos();
}

function linhaTransacaoHtml(t) {
  const isCredit = t.tipo === "CREDIT";
  const valColor = isCredit ? "var(--green)" : "var(--red)";
  const sinal = isCredit ? "+" : "-";
  const valFormatted = (t.valor || 0).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
  return `
        <tr>
          <td>${esc(t.data || '')}</td>
          <td><strong>${esc(t.descricao || '')}</strong></td>
          <td><span class="badge-aguardar" style="font-size:0.75rem;">${esc(t.categoria || 'Geral')}</span></td>
          <td>${esc(t.tipo || 'DEBIT')}</td>
          <td style="text-align: right; color: ${valColor}; font-weight:600;">${sinal} ${valFormatted}</td>
          <td style="text-align: center;"><span class="badge-acumular">CONCILIADO</span></td>
          <td style="text-align: center; white-space:nowrap;">
            <button class="btn btn-outline" onclick="abrirModalEditarTransacao(${Number(t.id) || 0})" style="padding:0.2rem 0.45rem; font-size:0.75rem;" title="Editar">✏️</button>
            <button class="btn btn-outline" onclick="excluirTransacao(${Number(t.id) || 0}, '${esc(t.descricao || '')}')" style="padding:0.2rem 0.45rem; font-size:0.75rem; color:var(--red);" title="Excluir">🗑️</button>
          </td>
        </tr>
      `;
}

function atualizarStatusTransacoes(mensagem) {
  const infoEl = document.getElementById("paginacao-info");
  if (infoEl) {
    infoEl.innerText = `Mostrando ${transacoesCarregadas.length} de ${totalTransacoes} transações`;
  }
  const statusEl = document.getElementById("transacoes-status");
  if (statusEl) statusEl.innerHTML = mensagem || "";
  // Navegacao manual garantida, independente do scroll
  const btnPrev = document.getElementById("btn-pag-prev");
  if (btnPrev) btnPrev.disabled = carregandoTransacoes || offsetPaginaAtual <= 0;
  const btnNext = document.getElementById("btn-pag-next");
  if (btnNext) btnNext.disabled = carregandoTransacoes || fimDasTransacoes;
}

// modo "anexar": scroll infinito soma a proxima pagina a lista.
// modo "substituir": botoes Anterior/Proxima mostram so aquela pagina.
async function buscarPaginaTransacoes(geracao, offsetAlvo, modo) {
  if (carregandoTransacoes) return;
  const offset = offsetAlvo ?? proximoOffset;
  if (modo !== "substituir" && fimDasTransacoes) return;
  carregandoTransacoes = true;
  atualizarStatusTransacoes("⏳ Carregando mais transações...");
  let carregou = false;
  try {
    let url = `/api/extratos/transacoes?limit=${limitePorPagina}&offset=${offset}`;
    if (buscaAtual) url += `&search=${encodeURIComponent(buscaAtual)}`;
    if (categoriaAtual) url += `&categoria=${encodeURIComponent(categoriaAtual)}`;
    const res = await fetch(url);
    if (!res.ok) throw new Error(`Erro HTTP ${res.status}`);
    const data = await res.json();
    if (geracao !== geracaoTransacoes) return; // filtro mudou no meio
    const tbody = document.getElementById("transacoes-body");
    if (!tbody) return;
    const novas = data.transacoes || [];
    totalTransacoes = data.total_count ?? totalTransacoes;
    if (offset === 0 && novas.length === 0) {
      transacoesCarregadas = [];
      tbody.innerHTML = `<tr><td colspan="7" style="text-align: center; color: var(--text-muted); padding: 2rem;">Nenhuma transação encontrada com os filtros informados.</td></tr>`;
    } else if (modo === "substituir" || offset === 0) {
      tbody.innerHTML = novas.map(linhaTransacaoHtml).join("");
      transacoesCarregadas = novas.slice();
    } else {
      tbody.insertAdjacentHTML("beforeend", novas.map(linhaTransacaoHtml).join(""));
      transacoesCarregadas = transacoesCarregadas.concat(novas);
    }
    offsetPaginaAtual = offset;
    proximoOffset = data.next_offset ?? (offset + novas.length);
    fimDasTransacoes = data.has_more === false || novas.length === 0
      || proximoOffset >= totalTransacoes;
    carregou = true;
    atualizarStatusTransacoes(fimDasTransacoes && totalTransacoes > 0
      ? "Fim da lista."
      : "");
  } catch (e) {
    if (geracao !== geracaoTransacoes) return;
    console.warn("Erro ao buscar transações:", e);
    atualizarStatusTransacoes(
      `⚠️ Falha ao carregar transações. <button class="btn btn-outline" onclick="tentarNovamenteTransacoes()" style="padding:0.15rem 0.5rem; font-size:0.78rem;">Tentar de novo</button>`);
  } finally {
    if (geracao === geracaoTransacoes) {
      carregandoTransacoes = false;
      atualizarStatusTransacoes(document.getElementById("transacoes-status")?.innerHTML || "");
      // A sentinela pode continuar visivel apos anexar (pagina curta ou
      // tela alta): o IntersectionObserver so dispara na travessia, entao
      // sem esta conferencia a lista trava com a sentinela na tela.
      if (carregou && modo !== "substituir") verificarSentinelaTransacoes();
    }
  }
}

function tentarNovamenteTransacoes() {
  buscarPaginaTransacoes(geracaoTransacoes, proximoOffset, "anexar");
}

function proximaPaginaTransacoes() {
  if (fimDasTransacoes || carregandoTransacoes) return;
  buscarPaginaTransacoes(geracaoTransacoes, proximoOffset, "substituir");
}

function paginaAnteriorTransacoes() {
  if (offsetPaginaAtual <= 0 || carregandoTransacoes) return;
  const offset = Math.max(0, offsetPaginaAtual - limitePorPagina);
  buscarPaginaTransacoes(geracaoTransacoes, offset, "substituir");
}

function carregarExtratos() {
  // Reinicia a lista (filtro, limite ou recarga) e busca a primeira pagina
  geracaoTransacoes++;
  proximoOffset = 0;
  offsetPaginaAtual = 0;
  fimDasTransacoes = false;
  carregandoTransacoes = false;
  transacoesCarregadas = [];
  totalTransacoes = 0;
  const tbody = document.getElementById("transacoes-body");
  if (tbody) tbody.innerHTML = "";
  atualizarStatusTransacoes("");
  buscarPaginaTransacoes(geracaoTransacoes, 0, "substituir");
}

// Disparo do scroll infinito sem depender so do IntersectionObserver:
// confere a posicao real da sentinela. Chamado apos cada pagina, no
// evento de scroll da janela e pelo observador.
function verificarSentinelaTransacoes() {
  if (carregandoTransacoes || fimDasTransacoes) return;
  const sentinela = document.getElementById("transacoes-sentinela");
  if (!sentinela) return;
  const rect = sentinela.getBoundingClientRect();
  if (rect.top <= window.innerHeight + 400) {
    buscarPaginaTransacoes(geracaoTransacoes, proximoOffset, "anexar");
  }
}

function observarFimTransacoes() {
  const sentinela = document.getElementById("transacoes-sentinela");
  if (sentinela && "IntersectionObserver" in window) {
    const observador = new IntersectionObserver((entradas) => {
      if (entradas.some(e => e.isIntersecting)) {
        buscarPaginaTransacoes(geracaoTransacoes, proximoOffset, "anexar");
      }
    }, { rootMargin: "400px" });
    observador.observe(sentinela);
  }
  // Fallback: rolagem da janela tambem confere a sentinela
  window.addEventListener("scroll", verificarSentinelaTransacoes, { passive: true });
}

// ------------------- EDIÇÃO E EXCLUSÃO DE TRANSAÇÃO -------------------
function abrirModalEditarTransacao(id) {
  const t = transacoesCarregadas.find(item => item.id === id);
  if (!t) return;

  document.getElementById("edit-t-id").value = t.id;
  document.getElementById("edit-t-desc").value = t.descricao || "";
  document.getElementById("edit-t-data").value = t.data || "";
  document.getElementById("edit-t-valor").value = (t.valor || 0).toFixed(2);
  document.getElementById("edit-t-cat").value = t.categoria || "";
  document.getElementById("edit-t-tipo").value = t.tipo || "DEBIT";

  const modal = document.getElementById("modal-editar-transacao");
  if (modal) modal.style.display = "flex";
}

function fecharModalEditarTransacao() {
  const modal = document.getElementById("modal-editar-transacao");
  if (modal) modal.style.display = "none";
}

async function salvarEdicaoTransacao(e) {
  e.preventDefault();
  const id = document.getElementById("edit-t-id").value;
  const descricao = document.getElementById("edit-t-desc").value.trim();
  const data = document.getElementById("edit-t-data").value;
  const valor = parseFloat(document.getElementById("edit-t-valor").value) || 0;
  const categoria = document.getElementById("edit-t-cat").value;
  const tipo = document.getElementById("edit-t-tipo").value;

  try {
    const res = await fetch(`/api/extratos/transacoes/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ descricao, data, valor, categoria, tipo })
    });
    const out = await res.json();
    if (res.ok) {
      showToast("Transação atualizada com sucesso!");
      fecharModalEditarTransacao();
      carregarExtratos();
    } else {
      showToast(out.detail || "Erro ao atualizar transação", "error");
    }
  } catch (err) {
    showToast("Erro na requisição: " + err, "error");
  }
}

async function excluirTransacao(id, descricao) {
  if (!confirm(`Deseja realmente excluir a transação "${descricao}"?`)) return;
  try {
    const res = await fetch(`/api/extratos/transacoes/${id}`, { method: "DELETE" });
    const out = await res.json();
    if (res.ok) {
      showToast("Transação excluída com sucesso!");
      carregarExtratos();
    } else {
      showToast(out.detail || "Erro ao excluir transação", "error");
    }
  } catch (err) {
    showToast("Erro na requisição: " + err, "error");
  }
}

// ------------------- RADAR DE ANOMALIAS (ML ISOLATION FOREST) -------------------

async function carregarAnomalias() {
  const loading = document.getElementById("anomalias-loading");
  const vazio = document.getElementById("anomalias-vazio");
  const tabela = document.getElementById("tabela-anomalias");
  const badgeTotal = document.getElementById("badge-total-anomalias");

  if (loading) loading.style.display = "block";
  if (vazio) vazio.style.display = "none";
  if (tabela) tabela.style.display = "none";

  try {
    const res = await fetch("/api/extratos/anomalias?limit=50");
    if (!res.ok) {
      if (loading) loading.innerText = "Radar temporariamente indisponível (modelo ausente ou erro HTTP).";
      if (badgeTotal) badgeTotal.innerText = "indisponível";
      return;
    }
    const data = await res.json();
    listaAnomalias = data.anomalies || [];
    modeloAnomaliaCarregado = data.model_loaded !== false;

    const tsEl = document.getElementById("anomalias-timestamp");
    if (tsEl) {
      tsEl.innerText = `atualizado às ${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}`;
    }

    const avisoEl = document.getElementById("anomalias-aviso-modelo");
    if (avisoEl) {
      if (!modeloAnomaliaCarregado) {
        avisoEl.style.display = "block";
        avisoEl.innerHTML = "⚠️ <strong>Aviso Operacional:</strong> Modelo ML (.npz) ausente — operando em modo heurístico (apenas desvios &gt; R$ 10.000). Execute <code>python -m barsi ml-retrain-anomaly</code> no PC para calibrar o Isolation Forest completo.";
      } else {
        avisoEl.style.display = "none";
      }
    }

    if (badgeTotal) {
      const sufixoFallback = !modeloAnomaliaCarregado ? " [heurística]" : "";
      badgeTotal.innerText = `${listaAnomalias.length} detectada${listaAnomalias.length === 1 ? '' : 's'}${sufixoFallback}`;
      if (listaAnomalias.length === 0) {
        if (!modeloAnomaliaCarregado) {
          badgeTotal.style.background = "rgba(245, 158, 11, 0.15)";
          badgeTotal.style.color = "#fbbf24";
          badgeTotal.style.borderColor = "rgba(245, 158, 11, 0.35)";
        } else {
          badgeTotal.style.background = "rgba(16, 185, 129, 0.15)";
          badgeTotal.style.color = "#34d399";
          badgeTotal.style.borderColor = "rgba(16, 185, 129, 0.35)";
        }
      } else {
        badgeTotal.style.background = "rgba(239, 68, 68, 0.15)";
        badgeTotal.style.color = "#f87171";
        badgeTotal.style.borderColor = "rgba(239, 68, 68, 0.35)";
      }
    }
    renderizarAnomalias();
  } catch (err) {
    console.warn("Erro ao buscar anomalias:", err);
    if (loading) loading.innerText = "Erro ao conectar com o serviço de detecção de anomalias.";
  }
}

function filtrarAnomalias() {
  renderizarAnomalias();
}

function renderizarAnomalias() {
  const loading = document.getElementById("anomalias-loading");
  const vazio = document.getElementById("anomalias-vazio");
  const tabela = document.getElementById("tabela-anomalias");
  const tbody = document.getElementById("anomalias-body");
  const filtroSev = document.getElementById("filtro-severidade-anomalias")?.value || "TODAS";

  if (loading) loading.style.display = "none";

  let filtradas = listaAnomalias;
  if (filtroSev === "ALTA") {
    filtradas = listaAnomalias.filter(a => a.severity === "ALTA");
  } else if (filtroSev === "MEDIA") {
    filtradas = listaAnomalias.filter(a => a.severity === "ALTA" || a.severity === "MEDIA");
  }

  if (filtradas.length === 0) {
    if (tabela) tabela.style.display = "none";
    if (vazio) {
      vazio.style.display = "block";
      if (!modeloAnomaliaCarregado && listaAnomalias.length === 0) {
        vazio.style.color = "#fbbf24";
        vazio.innerHTML = "⚠️ Nenhuma transação com desvio crítico detectada pela heurística de valor alto (&gt; R$ 10.000).<br/><span style='font-size:0.8rem; color:var(--text-muted);'>Treine o modelo Isolation Forest no PC para análise estatística sensível em compras cotidianas e desvios de frequência.</span>";
      } else {
        vazio.style.color = "#10b981";
        vazio.innerText = listaAnomalias.length === 0
          ? "✅ Nenhuma anomalia incomum detectada nas transações recentes. Todas as operações estão dentro do padrão esperado."
          : `Nenhuma anomalia com severidade '${filtroSev}'. Total detectado: ${listaAnomalias.length}.`;
      }
    }
    return;
  }

  if (vazio) vazio.style.display = "none";
  if (tabela) tabela.style.display = "table";
  if (!tbody) return;

  let anomRowsHtml = "";
  filtradas.forEach(a => {
    const isDebit = a.tipo === "DEBIT" || (a.valor && a.valor < 0);
    const valAbs = Math.abs(a.valor || 0);
    const valColor = isDebit ? "var(--red)" : "var(--green)";
    const sinal = isDebit ? "-" : "+";
    const valFormatted = valAbs.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });

    let badgeSevStyle = "background: rgba(148, 163, 184, 0.15); color: #94a3b8; border: 1px solid rgba(148, 163, 184, 0.3);";
    let badgeSevIcon = "ℹ️";
    if (a.severity === "ALTA") {
      badgeSevStyle = "background: rgba(239, 68, 68, 0.2); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.5);";
      badgeSevIcon = "🚨";
    } else if (a.severity === "MEDIA") {
      badgeSevStyle = "background: rgba(245, 158, 11, 0.2); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.5);";
      badgeSevIcon = "⚠️";
    }

    const txId = Number(a.transacao_id) || 0;
    const btnAction = txId
      ? `<button class="btn btn-outline" onclick="marcarOkAnomalia(${txId}, this)" style="padding: 0.25rem 0.55rem; font-size: 0.78rem; color: #10b981; border-color: rgba(16, 185, 129, 0.4);" title="Confirmar que a transação é legítima e arquivar alertas">✅ É Legítima</button>`
      : `<span style="font-size: 0.75rem; color: var(--text-muted);">-</span>`;

    const scoreFmt = typeof a.score === "number" ? a.score.toFixed(3) : "-";
    const thresFmt = typeof a.threshold === "number" ? a.threshold.toFixed(3) : "-";

    anomRowsHtml += `
      <tr id="anomalia-row-${txId || esc(a.fitid)}">
        <td style="white-space:nowrap;">${esc(a.data || '')}</td>
        <td>
          <strong>${esc(a.descricao || '')}</strong>
          ${a.ticker && a.ticker !== 'EXTRATO' ? `<span class="badge-aguardar" style="font-size:0.7rem; margin-left:0.3rem;">${esc(a.ticker)}</span>` : ''}
        </td>
        <td><span style="font-size:0.75rem; color:var(--text-muted);">${esc(a.origem || 'CONTA')}</span></td>
        <td style="text-align: right; color: ${valColor}; font-weight: 600; white-space:nowrap;">${sinal} ${valFormatted}</td>
        <td style="text-align: center;">
          <span style="display:inline-block; font-size: 0.72rem; padding: 0.15rem 0.45rem; border-radius: 4px; font-weight: 600; ${badgeSevStyle}">
            ${badgeSevIcon} ${esc(a.severity || 'NORMAL')}
          </span>
        </td>
        <td style="text-align: center; font-family: monospace; font-size: 0.78rem;">
          <span style="color: #f87171;">${scoreFmt}</span>
          <span style="font-size: 0.7rem; color: var(--text-muted);"> (limiar: ${thresFmt})</span>
        </td>
        <td style="font-size: 0.8rem; color: #cbd5e1;">
          ${esc(a.reason || 'Desvio identificado pelo modelo')}
          ${a.fallback ? '<span style="font-size:0.7rem; color:#f59e0b; margin-left:0.3rem;">[heurística]</span>' : ''}
        </td>
        <td style="text-align: center; white-space: nowrap;">
          ${btnAction}
        </td>
      </tr>
    `;
  });
  tbody.innerHTML = anomRowsHtml;
}

async function marcarOkAnomalia(txId, btnElement) {
  if (!txId) {
    showToast("Transação sem ID persistido.", "warning");
    return;
  }
  if (btnElement) {
    btnElement.disabled = true;
    btnElement.innerText = "Gravando...";
  }

  try {
    const res = await fetch(`/api/extratos/transacoes/${txId}/feedback`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ feedback: "OK_ANOMALIA" })
    });
    const data = await res.json();
    if (res.ok) {
      showToast("Transação confirmada como legítima. Alertas arquivados!", "success");
      listaAnomalias = listaAnomalias.filter(a => a.transacao_id !== txId);
      const badgeTotal = document.getElementById("badge-total-anomalias");
      if (badgeTotal) {
        badgeTotal.innerText = `${listaAnomalias.length} detectada${listaAnomalias.length === 1 ? '' : 's'}`;
        if (listaAnomalias.length === 0) {
          badgeTotal.style.background = "rgba(16, 185, 129, 0.15)";
          badgeTotal.style.color = "#34d399";
          badgeTotal.style.borderColor = "rgba(16, 185, 129, 0.35)";
        }
      }
      renderizarAnomalias();
    } else {
      showToast(data.detail || "Erro ao registrar feedback", "error");
      if (btnElement) {
        btnElement.disabled = false;
        btnElement.innerText = "✅ É Legítima";
      }
    }
  } catch (err) {
    showToast("Erro na requisição: " + err, "error");
    if (btnElement) {
      btnElement.disabled = false;
      btnElement.innerText = "✅ É Legítima";
    }
  }
}

document.addEventListener("DOMContentLoaded", () => {
  const selectLimite = document.getElementById("select-limit-transacoes");
  if (selectLimite) selectLimite.value = String(limitePorPagina);
  observarFimTransacoes();
  carregarCategorias();
  carregarExtratos();
  carregarAnomalias();
});
