/**
 * Delegacao de eventos e estilos dinamicos (CSP sem unsafe-inline).
 *
 * As telas nao usam mais handlers inline nem atributo de
 * estilo inline. Handler vira data-on-<evento>="nomeFuncao" com argumentos
 * opcionais em data-on-<evento>-args='[...]' (JSON; tokens "@this",
 * "@event", "@value", "@checked", "@arquivo", "@dataset.<chave>" e
 * "@numero:dataset.<chave>" sao resolvidos no elemento). So funcoes
 * da lista abaixo podem ser chamadas: markup injetado nao ganha
 * script arbitrario nem acesso a qualquer global.
 *
 * Estilo estatico virou classe atomica (css/utilidades.css). Estilo
 * com valor calculado em runtime vira data-estilo="..." e e aplicado
 * aqui via CSSOM, inclusive em HTML inserido depois (MutationObserver).
 */
(function () {
  'use strict';

  var PERMITIDAS = new Set([
    '@clicar', '@clicar-parar', '@rotulo-anos',
    'abrirDrawer', 'abrirModalCategorias', 'abrirModalEditarTransacao',
    'abrirModalMeta', 'abrirModalNovoAtivo', 'abrirModalPayout',
    'abrirModalTrocarSenha', 'adicionarAtivo', 'adicionarCategoria',
    'ajustarCamposTipoMeta', 'aplicarDripNaCarteira', 'aplicarFiltros',
    'arquivarExtratos', 'atualizarCamposFonte', 'atualizarSlider',
    'baixarWrappedImagem', 'carregarAnalytics', 'carregarAnomalias',
    'carregarCarteira', 'carregarExtratos', 'carregarHome',
    'carregarOrcamento', 'carregarPlanoMeta', 'carregarProjecaoQuant',
    'carregarSaudeCaixa', 'carregarSimulador', 'carregarTradeScore',
    'carregarWrapped', 'conciliarExtratos', 'conciliarOFXCarteira',
    'confirmarAtivacao2FA', 'confirmarTrocaSenha', 'criarUsuario',
    'desativar2FA', 'dispensarAlertaTese', 'editarCategoria',
    'editarMeta', 'enviarCustomFeedback', 'enviarFeedback',
    'enviarParaTelegram', 'escanearAlertasTese', 'excluirArtefato',
    'excluirArtefatoSettings', 'excluirCategoria', 'excluirMeta',
    'excluirPosicao', 'excluirTransacao', 'executarSimulacaoBolaDeNeve',
    'executarSync', 'exportarSheets', 'exportarXlsx', 'fecharDrawer',
    'fecharModalCategorias', 'fecharModalEditarTransacao',
    'fecharModalMeta', 'fecharModalNovoAtivo', 'fecharModalPayout',
    'fecharModalTrocarSenha', 'filtrarAnomalias', 'filtrarCards',
    'filtrarMetas', 'iniciarSetup2FA', 'instalarPWA', 'lancarDividendo',
    'marcarOkAnomalia', 'mudarPagina', 'onCategoryChange',
    'onLimitChange', 'onSearchInput', 'ordenarPor',
    'recalcularPorMargem', 'recalcularPorPatrimonio', 'recalcularPorTeto',
    'recalcularTotais', 'reconciliarFontes', 'salvarAlteracoes',
    'salvarArtefato', 'salvarEdicaoTransacao', 'salvarMeta',
    'salvarScheduler', 'setSlider', 'simularDrip',
    'sincronizarHistoricoYFinance', 'sincronizarTVBox',
    'tentarNovamenteTransacoes', 'testarConexao', 'toggleArtifactBuilder',
    'toggleNotif', 'toggleSidebar', 'toggleTheme', 'uploadExtrato',
    'verificarParidade', 'verificarTipoGrafico', 'vincularEmail'
  ]);

  function resolverArg(arg, el, evento) {
    if (arg === '@this') return el;
    if (arg === '@event') return evento;
    if (arg === '@value') return el.value;
    if (arg === '@checked') return el.checked;
    if (arg === '@arquivo') return el.files && el.files[0];
    if (typeof arg === 'string' && arg.indexOf('@dataset.') === 0) {
      return el.dataset[arg.slice('@dataset.'.length)];
    }
    if (typeof arg === 'string' && arg.indexOf('@numero:dataset.') === 0) {
      return Number(el.dataset[arg.slice('@numero:dataset.'.length)]);
    }
    return arg;
  }

  function especial(nome, el, evento, args) {
    if (nome === '@clicar' || nome === '@clicar-parar') {
      if (nome === '@clicar-parar') evento.stopPropagation();
      var alvo = document.getElementById(args[0]);
      if (alvo) alvo.click();
      return true;
    }
    if (nome === '@rotulo-anos') {
      var rotulo = document.getElementById('sb-anos-label');
      if (rotulo) rotulo.innerText = el.value + ' anos';
      return true;
    }
    return false;
  }

  ['click', 'change', 'submit', 'input'].forEach(function (tipo) {
    document.addEventListener(tipo, function (evento) {
      var el = evento.target.closest('[data-on-' + tipo + ']');
      if (!el) return;
      var nomes = el.getAttribute('data-on-' + tipo).split(',');
      var bruto = el.getAttribute('data-on-' + tipo + '-args');
      var args = [];
      if (bruto) {
        try {
          args = JSON.parse(bruto).map(function (a) {
            return resolverArg(a, el, evento);
          });
        } catch (e) {
          console.error('data-on-' + tipo + '-args invalido', bruto, e);
          return;
        }
      }
      nomes.forEach(function (nome) {
        nome = nome.trim();
        if (!PERMITIDAS.has(nome)) {
          console.error('funcao fora da lista de delegacao:', nome);
          return;
        }
        if (especial(nome, el, evento, args)) return;
        var fn = window[nome];
        if (typeof fn !== 'function') {
          console.error('funcao de delegacao nao definida:', nome);
          return;
        }
        fn.apply(el, args);
      });
    });
  });

  function aplicarEstilo(raiz) {
    if (raiz.nodeType !== 1) return;
    if (raiz.hasAttribute && raiz.hasAttribute('data-estilo')) {
      raiz.style.cssText = raiz.getAttribute('data-estilo');
    }
    raiz.querySelectorAll('[data-estilo]').forEach(function (el) {
      el.style.cssText = el.getAttribute('data-estilo');
    });
  }

  function iniciar() {
    aplicarEstilo(document.documentElement);
    new MutationObserver(function (mutacoes) {
      mutacoes.forEach(function (m) {
        m.addedNodes.forEach(aplicarEstilo);
      });
    }).observe(document.documentElement, { childList: true, subtree: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', iniciar);
  } else {
    iniciar();
  }
})();
