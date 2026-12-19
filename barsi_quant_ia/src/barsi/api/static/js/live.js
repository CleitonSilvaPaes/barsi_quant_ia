// Cliente WebSocket /ws/live: recebe snapshot por push, sem polling.
// Reconecta com backoff. Emite CustomEvent('barsi:live', {detail}) para
// as paginas atualizarem precos/patrimonio sem recarregar.
(function () {
  let tentativas = 0;
  function conectar() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(proto + '//' + location.host + '/ws/live');
    ws.onmessage = function (ev) {
      tentativas = 0;
      const dados = JSON.parse(ev.data);
      if (dados.tipo === 'snapshot') {
        window.__barsiLive = dados;
        document.dispatchEvent(new CustomEvent('barsi:live', { detail: dados }));
      }
    };
    ws.onclose = function (ev) {
      if (ev.code === 4401) return; // sem sessao: nao insiste
      tentativas += 1;
      setTimeout(conectar, Math.min(30000, 1000 * 2 ** tentativas));
    };
  }
  if (document.cookie.indexOf('barsi_csrf') !== -1) conectar();
})();
