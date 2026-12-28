/**
 * Barsi Quant IA - Service Worker PWA
 * Versão do Cache: barsi-pwa-v1.0
 */

const CACHE_NAME = 'barsi-pwa-v1.17';
const IDB_NAME = 'barsi-offline-db';
const IDB_VERSION = 2;
const IDB_STORE = 'api_cache';
const OFFLINE_API_PATHS = ['/api/carteira', '/api/home/summary', '/api/analytics/data', '/api/sync/snapshot'];

function openOfflineDB() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(IDB_NAME, IDB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(IDB_STORE)) {
        db.createObjectStore(IDB_STORE);
      }
      if (!db.objectStoreNames.contains('fila_eventos')) {
        db.createObjectStore('fila_eventos', { keyPath: 'uuid' });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function idbSet(key, value) {
  try {
    const db = await openOfflineDB();
    const tx = db.transaction(IDB_STORE, 'readwrite');
    tx.objectStore(IDB_STORE).put(value, key);
  } catch (_) {}
}

async function idbGet(key) {
  try {
    const db = await openOfflineDB();
    return await new Promise((resolve) => {
      const tx = db.transaction(IDB_STORE, 'readonly');
      const req = tx.objectStore(IDB_STORE).get(key);
      req.onsuccess = () => resolve(req.result || null);
      req.onerror = () => resolve(null);
    });
  } catch (_) {
    return null;
  }
}

const PRECACHE_ASSETS = [
  '/',
  '/manifest.json',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/icon-192.svg',
  '/static/icons/icon-512.svg',
  '/static/js/common.js',
  '/static/js/offline.js',
  '/static/css/theme.css',
  '/static/css/barsi.css',
  '/static/css/analytics.css'
];

// Instalação: Pré-cache dos ativos estáticos fundamentais
self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(PRECACHE_ASSETS).catch((err) => {
        console.warn('PWA Pre-cache parcial:', err);
      });
    }).then(() => self.skipWaiting())
  );
});

// Ativação: Limpeza de versões anteriores do cache
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((cacheNames) => {
      return Promise.all(
        cacheNames.map((name) => {
          if (name !== CACHE_NAME) {
            return caches.delete(name);
          }
        })
      );
    }).then(() => self.clients.claim())
  );
});

// Interceptação de Requisições
self.addEventListener('fetch', (event) => {
  const req = event.request;
  const url = new URL(req.url);

  // Não cachear chamadas da API POST/PUT/DELETE, origens externas ou rotas sensíveis.
  // IMPORTANTE: url.origin !== self.location.origin permite que imagens de terceiros (ex: QR code de api.qrserver.com)
  // sejam carregadas pelo navegador diretamente via tag <img>, sem que o SW intercepte como fetch (o que violaria connect-src).
  if (req.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/run') || url.pathname.startsWith('/auth/')) {
    return;
  }

  // 1. Assets estáticos (ícones, JS): stale-while-revalidate.
  // Cache-first puro servia JS antigo para sempre apos um deploy (HTML
  // novo + JS velho quebrou o scroll dos extratos em 2026-12-27): aqui
  // responde do cache na hora e atualiza em segundo plano, entao a
  // proxima abertura ja pega a versao nova sem depender de bump manual.
  if (url.pathname.startsWith('/static/')) {
    event.respondWith(
      caches.match(req).then((cached) => {
        const rede = fetch(req).then((response) => {
          if (response && response.status === 200) {
            const respClone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, respClone));
          }
          return response;
        }).catch(() => cached);
        return cached || rede;
      })
    );
    return;
  }

  // 2. Páginas HTML e navegação: Network First com fallback para Cache
  if (req.headers.get('accept') && req.headers.get('accept').includes('text/html')) {
    event.respondWith(
      fetch(req)
        .then((response) => {
          if (response && response.status === 200) {
            const respClone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, respClone));
          }
          return response;
        })
        .catch(() => caches.match(req).then((cached) => cached || caches.match('/')))
    );
    return;
  }

  // 2.5 APIs essenciais em modo offline (IndexedDB): Network First com fallback local
  if (OFFLINE_API_PATHS.includes(url.pathname)) {
    event.respondWith(
      fetch(req)
        .then((response) => {
          if (response && response.status === 200) {
            const clone = response.clone();
            clone.text().then((bodyText) => idbSet(url.pathname, bodyText));
          }
          return response;
        })
        .catch(async () => {
          const cachedJson = await idbGet(url.pathname);
          if (cachedJson) {
            return new Response(cachedJson, {
              status: 200,
              headers: {
                'Content-Type': 'application/json',
                'X-Barsi-Offline': '1',
              },
            });
          }
          return new Response(JSON.stringify({ offline: true, error: 'Sem conexao' }), {
            status: 503,
            headers: { 'Content-Type': 'application/json' },
          });
        })
    );
    return;
  }

  // 3. Demais requisições GET: Network First
  event.respondWith(
    fetch(req).catch(() => caches.match(req))
  );
});

