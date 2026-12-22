/**
 * Cloudflare Worker com Cron Trigger para Orquestração Externa Barsi.
 *
 * Configuração no wrangler.toml:
 * name = "barsi-cron-trigger"
 * main = "src/index.js"
 * compatibility_date = "2024-01-01"
 *
 * [triggers]
 * crons = ["0 9-18 * * 1-5"] # De hora em hora, das 09h às 18h em dias úteis
 */

function timingSafeEqualStr(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < a.length; i++) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

export default {
  // Disparo agendado via Cloudflare Cron Triggers
  async scheduled(event, env, ctx) {
    const TUNNEL_URL = env.BARSI_TUNNEL_URL;
    const BEARER_TOKEN = env.BARSI_API_BEARER_TOKEN;

    if (!TUNNEL_URL || !BEARER_TOKEN) {
      console.error("[Cron Trigger] BARSI_TUNNEL_URL ou BARSI_API_BEARER_TOKEN ausente.");
      return;
    }

    console.log(`[Cron Trigger] Disparando execução Barsi em ${TUNNEL_URL}`);

    const response = await fetch(TUNNEL_URL, {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${BEARER_TOKEN}`,
        "Content-Type": "application/json"
      }
    });

    const result = await response.json();
    console.log("[Cron Trigger] Resposta recebida:", JSON.stringify(result));
  },

  // Endpoint HTTP protegido por Origin/Método e Bearer Token
  async fetch(request, env, ctx) {
    if (request.method !== "GET" && request.method !== "POST") {
      return new Response("Method Not Allowed", { status: 405 });
    }

    const allowedOrigin = (env.BARSI_ALLOWED_ORIGIN || "").trim();
    const origin = request.headers.get("Origin");
    if (allowedOrigin && origin && origin !== allowedOrigin) {
      return new Response("Forbidden Origin", { status: 403 });
    }

    // Healthcheck leve em GET /health; qualquer disparo ou rota raiz autenticada exige Bearer válido
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      return new Response(JSON.stringify({ status: "ok", worker: "barsi-cron-trigger" }), {
        status: 200,
        headers: { "Content-Type": "application/json" }
      });
    }

    const expectedToken = (env.BARSI_API_BEARER_TOKEN || "").trim();
    const authHeader = (request.headers.get("Authorization") || "").trim();
    const expectedHeader = `Bearer ${expectedToken}`;
    if (!expectedToken || !timingSafeEqualStr(authHeader, expectedHeader)) {
      return new Response("Unauthorized", {
        status: 401,
        headers: { "WWW-Authenticate": "Bearer" }
      });
    }

    if (request.method === "POST" && url.pathname === "/trigger" && env.BARSI_TUNNEL_URL) {
      const upstream = await fetch(env.BARSI_TUNNEL_URL, {
        method: "POST",
        headers: {
          "Authorization": expectedHeader,
          "Content-Type": "application/json"
        }
      });
      return new Response(upstream.body, {
        status: upstream.status,
        headers: { "Content-Type": "application/json" }
      });
    }

    return new Response("Barsi Cron Worker Online", { status: 200 });
  }
};
