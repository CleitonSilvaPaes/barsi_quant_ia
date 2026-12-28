/**
 * Barsi Quant IA - PWA offline-first (etapa 1)
 *
 * A TV Box e o primario; o celular e replica de leitura com fila de
 * escrita. Este script:
 *  - baixa GET /api/sync/snapshot a cada acesso e guarda no IndexedDB;
 *  - sem servidor, mostra o selo "atualizado em HH:MM - servidor offline"
 *    e o resumo do ultimo snapshot;
 *  - lancamento (provento/aporte) entra na fila com UUID e sobe via
 *    POST /api/sync/eventos quando o primario volta (idempotente).
 */
(function () {
  var IDB_NAME = 'barsi-offline-db';
  var IDB_VERSION = 2;
  var STORE_CACHE = 'api_cache';
  var STORE_FILA = 'fila_eventos';
  var CHAVE_SNAPSHOT = '/api/sync/snapshot';

  function abrirDB() {
    return new Promise(function (resolve, reject) {
      var req = indexedDB.open(IDB_NAME, IDB_VERSION);
      req.onupgradeneeded = function () {
        var db = req.result;
        if (!db.objectStoreNames.contains(STORE_CACHE)) {
          db.createObjectStore(STORE_CACHE);
        }
        if (!db.objectStoreNames.contains(STORE_FILA)) {
          db.createObjectStore(STORE_FILA, { keyPath: 'uuid' });
        }
      };
      req.onsuccess = function () { resolve(req.result); };
      req.onerror = function () { reject(req.error); };
    });
  }

  function idb(store, modo, fn) {
    return abrirDB().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(store, modo);
        var req = fn(tx.objectStore(store));
        tx.oncomplete = function () { resolve(req ? req.result : undefined); };
        tx.onerror = function () { reject(tx.error); };
      });
    });
  }

  function guardarSnapshot(snapshot) {
    return idb(STORE_CACHE, 'readwrite', function (s) {
      return s.put(JSON.stringify(snapshot), CHAVE_SNAPSHOT);
    }).catch(function () {});
  }

  function lerSnapshot() {
    return idb(STORE_CACHE, 'readonly', function (s) {
      return s.get(CHAVE_SNAPSHOT);
    }).then(function (texto) {
      try { return texto ? JSON.parse(texto) : null; } catch (e) { return null; }
    }).catch(function () { return null; });
  }

  function filaListar() {
    return idb(STORE_FILA, 'readonly', function (s) { return s.getAll(); })
      .then(function (itens) {
        return (itens || []).sort(function (a, b) {
          return String(a.criado_em).localeCompare(String(b.criado_em));
        });
      }).catch(function () { return []; });
  }

  function filaAdicionar(evento) {
    return idb(STORE_FILA, 'readwrite', function (s) { return s.put(evento); });
  }

  function filaRemover(uuid) {
    return idb(STORE_FILA, 'readwrite', function (s) { return s.delete(uuid); })
      .catch(function () {});
  }

  function horaDe(iso) {
    if (!iso) return '--:--';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '--:--';
    return d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
  }

  function brl(v) {
    return (v || 0).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
  }

  function atualizarSelo(estado, snapshot, pendentes) {
    var selo = document.getElementById('sync-status');
    var banner = document.getElementById('offline-banner');
    var resumo = document.getElementById('offline-resumo');
    var gerado = snapshot ? snapshot.gerado_em : null;
    var local = snapshot && snapshot.origem === 'servidor_local';
    var semDados = local && !(snapshot.posicoes || []).length;
    if (selo) {
      selo.classList.toggle('badge-local', !!local);
      if (semDados) {
        selo.textContent = '● SERVIDOR LOCAL · sem replica ainda — ' +
          'abra uma vez com a TV Box ligada';
      } else if (local) {
        selo.textContent = '● SERVIDOR LOCAL · dados de ' + horaDe(gerado) +
          ' (TV Box fora)';
      } else if (estado === 'online') {
        selo.textContent = '● ONLINE · snapshot ' + horaDe(gerado);
      } else if (estado === 'sessao') {
        selo.textContent = '● sessão expirada — faça login';
      } else {
        selo.textContent = '● OFFLINE · atualizado em ' + horaDe(gerado) +
          ' — servidor offline';
      }
      if (pendentes > 0) {
        selo.textContent += ' · ' + pendentes + ' lançamento(s) pendente(s)';
      }
    }
    if (banner) {
      if (local) {
        banner.style.display = 'block';
        banner.textContent = semDados
          ? 'Servidor local sem replica: a tela abre vazia. Abra o ' +
            'app uma vez com a TV Box ligada para sincronizar.'
          : 'TV Box fora — servidor local lendo a replica de ' +
            horaDe(gerado) + '. Lançamentos novos entram na fila e ' +
            'sincronizam quando a TV Box voltar.' +
            (pendentes > 0 ? ' Pendentes na fila: ' + pendentes + '.' : '');
      } else if (estado === 'offline') {
        banner.style.display = 'block';
        banner.textContent = 'Servidor offline — mostrando o snapshot de ' +
          horaDe(gerado) + '. Lançamentos novos entram na fila e sincronizam ' +
          'quando a TV Box voltar.' +
          (pendentes > 0 ? ' Pendentes na fila: ' + pendentes + '.' : '');
      } else if (pendentes > 0) {
        banner.style.display = 'block';
        banner.textContent = pendentes + ' lançamento(s) na fila aguardando ' +
          'sincronização com o servidor.';
      } else {
        banner.style.display = 'none';
      }
    }
    if (resumo && snapshot && snapshot.resumo) {
      var r = snapshot.resumo;
      var sug = (snapshot.alocacao_sugerida || {}).sugestoes || [];
      var texto = 'Snapshot de ' + horaDe(gerado) + ': bolsa ' +
        brl(r.patrimonio_bolsa) +
        (r.caixa != null
          ? ' + caixa ' + brl(r.caixa) + ' = total ' + brl(r.patrimonio_total)
          : ' · caixa sem registro (líquido OFX RDB ' +
            brl(r.caixa_liquido_ofx_rdb) + ' não fecha o saldo)') +
        ' · aporte mensal ' + brl(r.aporte_mensal) +
        (r.aporte_programado
          ? ' (programado ' + brl(r.aporte_programado.valor) + ' a partir de ' +
            r.aporte_programado.vigencia_inicio + ')'
          : '') +
        ' · DY médio ' + (r.dy_medio_pct || 0) +
        '% · renda estimada ' + brl(r.renda_estimada_mes) + '/mês · ' +
        (snapshot.alertas_ativos || []).length + ' alerta(s) ativo(s)';
      if (sug.length) {
        texto += ' · aporte sugerido: ' + sug.map(function (s) {
          return s.quantidade + 'x ' + s.ticker;
        }).join(', ');
      }
      resumo.textContent = texto;
      var campoAporte = document.getElementById('offline-aporte-valor');
      if (campoAporte && !campoAporte.value && r.aporte_mensal != null) {
        campoAporte.value = r.aporte_mensal;
      }
    }
  }

  function sincronizar() {
    return filaListar().then(function (fila) {
      var subir = fila.length
        ? fetch('/api/sync/eventos', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ eventos: fila }),
          })
        : fetch(CHAVE_SNAPSHOT);
      return subir.then(function (resp) {
        if (resp.status === 401 || resp.status === 403) {
          return lerSnapshot().then(function (snap) {
            atualizarSelo('sessao', snap, fila.length);
          });
        }
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        // Snapshot servido pelo cache do service worker (primario
        // fora) nao e ONLINE: o selo tem que dizer offline com a
        // idade do dado, nunca verde igual ao primario.
        var doCacheOffline =
          resp.headers.get('x-barsi-offline') === '1';
        return resp.json().then(function (dados) {
          var snapshot = fila.length ? dados.snapshot : dados;
          var remocoes = [];
          if (fila.length) {
            (dados.resultados || []).forEach(function (r) {
              if (r.status === 'aplicado' || r.status === 'duplicado' ||
                  r.status === 'duplicado_natural') {
                remocoes.push(filaRemover(r.uuid));
              }
            });
          }
          return Promise.all(remocoes)
            .then(function () {
              // Snapshot do servidor local nunca sobrescreve o do
              // primario guardado: ele e copia, nao fonte nova.
              return snapshot.origem === 'servidor_local'
                ? null : guardarSnapshot(snapshot);
            })
            .then(filaListar)
            .then(function (restantes) {
              atualizarSelo(doCacheOffline ? 'offline' : 'online',
                snapshot, restantes.length);
            });
        });
      }).catch(function () {
        return lerSnapshot().then(function (snap) {
          atualizarSelo('offline', snap, fila.length);
        });
      });
    });
  }

  function novoUuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function (c) {
      var r = (Math.random() * 16) | 0;
      var v = c === 'x' ? r : (r & 0x3) | 0x8;
      return v.toString(16);
    });
  }

  function registrarCaixa() {
    var valor = parseFloat(document.getElementById('offline-caixa-valor').value);
    var data = document.getElementById('offline-caixa-data').value;
    if (isNaN(valor) || valor < 0 || !data) {
      if (window.showToast) showToast('Preencha valor e data do saldo de caixa.', 'error');
      return;
    }
    fetch('/api/sync/caixa', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ valor: valor, data: data }),
    }).then(function (resp) {
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      return resp.json();
    }).then(function (dados) {
      return guardarSnapshot(dados.snapshot).then(function () {
        atualizarSelo('online', dados.snapshot, 0);
        if (window.showToast) showToast('Saldo de caixa registrado.', 'success');
      });
    }).catch(function () {
      if (window.showToast) {
        showToast('Sem servidor: saldo de caixa só registra com a TV Box ligada.', 'error');
      }
    });
  }

  function registrarAporte() {
    var valor = parseFloat(document.getElementById('offline-aporte-valor').value);
    var vigencia = document.getElementById('offline-aporte-vigencia').value;
    if (isNaN(valor) || valor < 0) {
      if (window.showToast) showToast('Preencha o valor do aporte mensal.', 'error');
      return;
    }
    var corpo = { valor: valor };
    if (vigencia) corpo.vigencia_inicio = vigencia;
    fetch('/api/sync/aporte', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(corpo),
    }).then(function (resp) {
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      return resp.json();
    }).then(function (dados) {
      return guardarSnapshot(dados.snapshot).then(function () {
        atualizarSelo('online', dados.snapshot, 0);
        if (window.showToast) showToast('Aporte mensal definido.', 'success');
      });
    }).catch(function () {
      if (window.showToast) {
        showToast('Sem servidor: aporte só define com a TV Box ligada.', 'error');
      }
    });
  }

  function registrarLancamento() {
    var tipo = document.getElementById('offline-tipo').value;
    var ticker = document.getElementById('offline-ticker').value.trim().toUpperCase();
    var valor = parseFloat(document.getElementById('offline-valor').value);
    var data = document.getElementById('offline-data').value;
    if (!valor || valor <= 0 || !data || (tipo === 'provento_recebido' && !ticker)) {
      if (window.showToast) showToast('Preencha ticker, valor e data do lançamento.', 'error');
      return;
    }
    var payload = tipo === 'provento_recebido'
      ? { ticker: ticker, valor_total: valor, data_pagamento: data }
      : { ticker: ticker || null, valor: valor, data: data };
    var evento = {
      uuid: novoUuid(),
      tipo: tipo,
      payload: payload,
      criado_em: new Date().toISOString(),
    };
    filaAdicionar(evento).then(sincronizar).then(function () {
      if (window.showToast) {
        showToast('Lançamento registrado — sincroniza com o servidor quando ele estiver online.');
      }
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    var btn = document.getElementById('offline-registrar');
    if (btn) btn.addEventListener('click', registrarLancamento);
    var btnCaixa = document.getElementById('offline-caixa-registrar');
    if (btnCaixa) btnCaixa.addEventListener('click', registrarCaixa);
    var btnAporte = document.getElementById('offline-aporte-definir');
    if (btnAporte) btnAporte.addEventListener('click', registrarAporte);
    var campoCaixaData = document.getElementById('offline-caixa-data');
    if (campoCaixaData && !campoCaixaData.value) {
      campoCaixaData.value = new Date().toISOString().slice(0, 10);
    }
    var campoData = document.getElementById('offline-data');
    if (campoData && !campoData.value) {
      campoData.value = new Date().toISOString().slice(0, 10);
    }
    sincronizar();
  });
  window.addEventListener('online', sincronizar);
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) sincronizar();
  });

  window.BarsiOffline = { sincronizar: sincronizar, filaListar: filaListar };
})();
