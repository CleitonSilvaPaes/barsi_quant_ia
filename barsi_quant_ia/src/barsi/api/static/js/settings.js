/**
 * Barsi Quant IA - Configurações, Conectividade, Paridade, 2FA, Scheduler e Artefatos
 */

async function testarConexao(provedor) {
  const el = document.getElementById(`res-${provedor}`);
  if (!el) return;
  el.textContent = "⏳ Testando conexão...";
  el.style.color = "var(--accent)";

  try {
    const res = await fetch(`/api/settings/test/${encodeURIComponent(provedor)}`, { method: "POST" });
    const data = await res.json();
    if (data.ok) {
      el.textContent = `✅ Sucesso! Latência: ${data.latency_ms || 120}ms. ${data.detail || ""}`;
      el.style.color = "var(--green)";
      showToast(`Conexão com ${provedor.toUpperCase()} validada!`);
    } else {
      el.textContent = `❌ Falha: ${data.detail || "Não foi possível conectar"}`;
      el.style.color = "var(--red)";
      showToast(`Erro ao testar ${provedor}`, "error");
    }
  } catch (err) {
    el.textContent = `❌ Erro de requisição: ${err}`;
    el.style.color = "var(--red)";
    showToast("Erro no teste de rede", "error");
  }
}

async function verificarParidade() {
  const statusEl = document.getElementById("sync-health-status");
  const subEl = document.getElementById("sync-health-sub");
  const boxEl = document.getElementById("sync-divergences-box");
  if (!statusEl || !subEl || !boxEl) return;
  statusEl.textContent = "⏳ Auditando Sheets, XLSX e SQLite...";
  statusEl.style.color = "var(--accent)";

  try {
    const res = await fetch("/api/health/sync");
    const data = await res.json();
    if (data.in_sync) {
      statusEl.textContent = "🟢 100% Sincronizado e Íntegro";
      statusEl.style.color = "var(--green)";
      subEl.textContent = `Todas as 3 fontes possuem dados idênticos para os ${data.tickers_checked} ativos.`;
      boxEl.style.display = "none";
      showToast("Paridade confirmada entre as 3 fontes!");
    } else {
      const divs = data.divergences || [];
      statusEl.textContent = `⚠️ ${divs.length} divergência(s) detectada(s)`;
      statusEl.style.color = "var(--amber)";
      subEl.textContent = "Divergência entre Sheets, XLSX e SQLite detectada. Reconcilie abaixo.";
      boxEl.style.display = "block";
      boxEl.innerHTML =
        `<strong>Divergências encontradas:</strong><br>` +
        divs
          .map(d => `• <strong>${esc(d.ticker)}</strong>: ${esc(JSON.stringify(d.divergences))}`)
          .join("<br>");
    }
  } catch (err) {
    statusEl.textContent = "❌ Erro ao auditar fontes";
    statusEl.style.color = "var(--red)";
  }
}

async function reconciliarFontes(master) {
  if (!confirm(`Deseja igualar todas as 3 fontes usando '${master.toUpperCase()}' como fonte mestre da verdade?`)) return;
  try {
    showToast(`Reconciliando fontes com base no ${master.toUpperCase()}...`);
    const res = await fetch(`/api/health/sync/reconcile?master=${encodeURIComponent(master)}`, { method: "POST" });
    const data = await res.json();
    if (data.ok) {
      showToast(`Sucesso! ${data.positions_count} ativos replicados para ${(data.synced_targets || []).join(", ")}.`);
      verificarParidade();
    } else {
      showToast(data.detail || "Erro na reconciliação", "error");
    }
  } catch (err) {
    showToast("Falha na reconciliação: " + err, "error");
  }
}

async function sincronizarHistoricoYFinance() {
  const el = document.getElementById("hist-sync-status");
  if (!el) return;
  el.textContent = "⏳ Baixando histórico de 1 ano do YFinance...";
  el.style.color = "var(--accent)";
  try {
    const res = await fetch("/api/history/sync", { method: "POST" });
    const data = await res.json();
    el.textContent = `✅ Sucesso! ${data.records_synced} pregões diários salvos no SQLite. Curva real atualizada com ${data.snapshots_built} meses.`;
    el.style.color = "var(--green)";
    showToast("Histórico diário persistido com sucesso!");
  } catch (err) {
    el.textContent = `❌ Erro: ${err}`;
    el.style.color = "var(--red)";
    showToast("Erro ao baixar histórico", "error");
  }
}

async function iniciarSetup2FA() {
  try {
    const res = await fetch("/api/auth/2fa/setup", { method: "POST" });
    const data = await res.json();
    if (res.ok) {
      document.getElementById("totp-setup-box").style.display = "block";
      var qrImg = document.getElementById("totp-qr-img");
      if (qrImg) qrImg.style.display = "none";
      document.getElementById("totp-secret-key").textContent = data.secret;
      showToast("Escaneie o QR Code no seu aplicativo autenticador");
    } else {
      showToast(data.detail || "Erro ao iniciar 2FA", "error");
    }
  } catch (e) {
    showToast("Erro de conexão ao configurar 2FA", "error");
  }
}

async function confirmarAtivacao2FA() {
  const code = document.getElementById("totp-confirm-code").value.trim();
  if (!code || code.length !== 6) {
    showToast("Digite o código de 6 dígitos gerado pelo app", "warning");
    return;
  }
  try {
    const res = await fetch("/api/auth/2fa/enable", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
    });
    const data = await res.json();
    if (res.ok) {
      showToast("2FA (TOTP) ativado com sucesso!");
      document.getElementById("totp-setup-box").style.display = "none";
    } else {
      showToast(data.detail || "Código inválido", "error");
    }
  } catch (e) {
    showToast("Erro ao validar código 2FA", "error");
  }
}

async function desativar2FA() {
  const code = prompt("Digite seu código 2FA atual de 6 dígitos (ou backup code) para confirmar a desativação:");
  if (!code) return;
  try {
    const res = await fetch("/api/auth/2fa/disable", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code: code.trim() }),
    });
    const data = await res.json();
    if (res.ok) {
      showToast("2FA desativado com sucesso.");
      document.getElementById("totp-setup-box").style.display = "none";
    } else {
      showToast(data.detail || "Erro ao desativar 2FA", "error");
    }
  } catch (e) {
    showToast("Erro de rede", "error");
  }
}

async function lancarDividendo(e) {
  e.preventDefault();
  const ticker = document.getElementById("div-ticker").value.trim().toUpperCase();
  const data_pagamento = document.getElementById("div-data").value;
  const valor_total = parseFloat(document.getElementById("div-total").value);
  const tipo = document.getElementById("div-tipo").value;

  try {
    const res = await fetch("/api/dividends", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ticker, data_pagamento, valor_total, tipo }),
    });
    const data = await res.json();
    if (res.ok) {
      showToast(`Provento de ${ticker} (R$ ${valor_total.toFixed(2)}) registrado!`);
      document.getElementById("div-ticker").value = "";
      document.getElementById("div-total").value = "";
    } else {
      showToast(data.detail || "Erro ao registrar dividendo", "error");
    }
  } catch (err) {
    showToast("Erro na requisição: " + err, "error");
  }
}

// =========================================================================
// Scheduler Híbrido & Notificações
// =========================================================================

const DAYS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"];

async function carregarScheduler() {
  try {
    const res = await fetch("/api/scheduler");
    if (!res.ok) return;
    const cfg = await res.json();

    const chk = document.getElementById("sched-enabled");
    if (chk) chk.checked = cfg.enabled;
    const minInput = document.getElementById("sched-minute");
    if (minInput) minInput.value = cfg.minute;
    const nextDiv = document.getElementById("sched-next");
    if (nextDiv) nextDiv.textContent = cfg.next_run ? cfg.next_run.replace("T", " ") : "—";

    const daysSet = new Set((cfg.days_of_week || "").split(",").map(Number));
    const daysContainer = document.getElementById("sched-days");
    if (daysContainer) {
      daysContainer.innerHTML = DAYS.map(
        (name, i) =>
          `<label style="font-size:0.8rem; background:#1e293b; padding:0.25rem 0.5rem; border-radius:4px; display:inline-flex; align-items:center; gap:0.25rem;">
            <input type="checkbox" data-day="${i + 1}" ${daysSet.has(i + 1) ? "checked" : ""} onchange="salvarScheduler()" /> ${esc(name)}
          </label>`
      ).join("");
    }

    const hoursSet = new Set((cfg.hours || "").split(",").map(Number));
    const hoursContainer = document.getElementById("sched-hours");
    if (hoursContainer) {
      hoursContainer.innerHTML = Array.from(
        { length: 24 },
        (_, h) =>
          `<label style="font-size:0.75rem; background:#1e293b; padding:0.2rem 0.4rem; border-radius:4px; display:inline-flex; align-items:center; gap:0.2rem;">
            <input type="checkbox" data-hour="${h}" ${hoursSet.has(h) ? "checked" : ""} onchange="salvarScheduler()" />${h}h
          </label>`
      ).join("");
    }
  } catch (e) {
    console.warn("Falha ao carregar scheduler:", e);
  }
}

async function salvarScheduler() {
  const days = [...document.querySelectorAll("#sched-days input:checked")].map(el => el.dataset.day);
  const hours = [...document.querySelectorAll("#sched-hours input:checked")].map(el => el.dataset.hour);
  const body = {
    enabled: document.getElementById("sched-enabled").checked,
    days_of_week: days.join(","),
    hours: hours.join(","),
    minute: parseInt(document.getElementById("sched-minute").value || 0, 10),
  };
  try {
    const res = await fetch("/api/scheduler", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (res.ok) {
      const data = await res.json();
      document.getElementById("sched-next").textContent = data.next_run ? data.next_run.replace("T", " ") : "—";
      showToast("Scheduler salvo com sucesso!");
    } else {
      const err = await res.json();
      showToast(err.detail || "Erro ao salvar scheduler", "error");
    }
  } catch (e) {
    showToast("Erro na requisição", "error");
  }
}

async function carregarNotifPrefs() {
  try {
    const res = await fetch("/api/notifications/preferences");
    if (!res.ok) return;
    const data = await res.json();
    const box = document.getElementById("notif-prefs-list");
    if (!box) return;
    const rows = (data.items || []).map(p => {
      const safeType = esc(p.alert_type);
      return `
        <label style="display:flex; justify-content:space-between; align-items:center; background:#1e293b; padding:0.65rem 0.85rem; border-radius:6px;">
          <span style="font-size:0.85rem;"><code>${safeType}</code></span>
          <input type="checkbox" data-alert-type="${safeType}" ${p.enabled ? "checked" : ""} onchange="toggleNotif(this.dataset.alertType, this.checked)" />
        </label>`;
    });
    box.innerHTML = rows.join("");
  } catch (e) {
    console.warn("Falha ao carregar preferências de notificação:", e);
  }
}

async function toggleNotif(alertType, enabled) {
  try {
    const res = await fetch("/api/notifications/preferences", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ alert_type: alertType, enabled }),
    });
    if (res.ok) {
      showToast(`${alertType} → ${enabled ? "🟢 ON" : "🔴 OFF"}`);
    } else {
      showToast("Erro ao salvar preferência", "error");
    }
  } catch (e) {
    showToast("Erro de rede", "error");
  }
}

async function carregarArtefatosSettings() {
  const tbody = document.getElementById("tbody-settings-artifacts");
  if (!tbody) return;
  try {
    const res = await fetch("/api/artifacts");
    if (!res.ok) return;
    const data = await res.json();
    const items = data.items || [];
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="6" style="text-align:center; color:var(--text-muted); padding:1.5rem;">Nenhum artefato configurado. <a href="/analytics" style="color:var(--accent);">Crie seu primeiro artefato na página Analytics</a>.</td></tr>`;
      return;
    }
    const rows = items.map(a => {
      const safeId = Number(a.id) || 0;
      const safeName = esc(a.name || "");
      const safeDesc = esc(a.description || "");
      const safeType = esc(a.chart_type || "");
      const safeSource = esc(a.data_source || "");
      const safeFields = (a.fields || []).map(f => esc(f)).join(", ");
      const visBadges = (a.visible_in || [])
        .map(v => `<span class="badge-acumular" style="font-size:0.65rem; margin-right:2px;">${esc(v)}</span>`)
        .join(" ");
      return `
        <tr>
          <td><strong>${safeName}</strong><br><span style="font-size:0.75rem; color:var(--text-muted);">${safeDesc}</span></td>
          <td><code>${safeType}</code></td>
          <td><code>${safeSource}</code></td>
          <td style="font-size:0.75rem; color:#cbd5e1;">${safeFields}</td>
          <td>${visBadges}</td>
          <td style="text-align:center;">
            <a href="/api/artifacts/${safeId}/export" class="btn btn-outline" style="padding:0.2rem 0.5rem; font-size:0.72rem;" title="Baixar Excel">📥 Excel</a>
            <button type="button" class="btn btn-logout" style="padding:0.2rem 0.45rem; font-size:0.72rem; margin-left:4px;" data-art-id="${safeId}" data-art-name="${safeName}" onclick="excluirArtefatoSettings(Number(this.dataset.artId), this.dataset.artName)" title="Excluir">🗑️</button>
          </td>
        </tr>
      `;
    });
    tbody.innerHTML = rows.join("");
  } catch (e) {
    console.warn("Falha ao listar artefatos em settings:", e);
  }
}

async function excluirArtefatoSettings(id, name) {
  if (!confirm(`Deseja realmente excluir o artefato "${name}"?`)) return;
  try {
    const res = await fetch(`/api/artifacts/${encodeURIComponent(id)}`, { method: "DELETE" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Erro ao excluir");
    showToast("Artefato excluído com sucesso!", "success");
    await carregarArtefatosSettings();
  } catch (e) {
    showToast(e.message, "error");
  }
}

window.addEventListener("DOMContentLoaded", () => {
  verificarParidade();
  carregarScheduler();
  carregarNotifPrefs();
  carregarArtefatosSettings();
});
