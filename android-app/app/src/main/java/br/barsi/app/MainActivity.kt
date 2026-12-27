package br.barsi.app

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.webkit.CookieManager
import android.webkit.DownloadListener
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView

/**
 * App = a mesma interface web, em tela cheia.
 *
 * A tela e um WebView carregando o servidor do primario (TV Box): as
 * mesmas paginas, o mesmo visual e o mesmo funcionamento do navegador
 * (login com autenticador, cockpit, aportes, quant, alertas, upload
 * de OFX). Nada de tela nativa paralela.
 *
 * Offline igual ao PWA: o service worker do servidor
 * (/service-worker.js) roda dentro do WebView, guarda paginas/assets
 * em cache e o snapshot em IndexedDB, mostra o selo de idade
 * online/offline e mantem a fila de lancamentos que sobe via
 * POST /api/sync/eventos quando o primario volta. Para isso o
 * WebView precisa de JavaScript, DOM storage e cookies persistentes
 * ligados abaixo; sem eles o service worker nao instala.
 *
 * O motor Rust continua no aparelho, exposto a pagina pela ponte
 * JavaScript `BarsiMotor` (calculo local de alocacao sobre o
 * snapshot). So paginas do proprio servidor carregam dentro do app;
 * link externo abre no navegador, entao a ponte nao fica exposta a
 * site de terceiro.
 *
 * O endereco do servidor e digitado uma vez, guardado so no aparelho
 * (mesma chave "servidor" das versoes anteriores, entao quem ja usava
 * o app nao redigita). Nenhum host vai embutido no APK.
 *
 * Sem dependencias de terceiros: so o Android SDK (Activity classica,
 * sem AndroidX) e o nucleo Rust.
 */
class MainActivity : Activity() {

    private val prefs by lazy { getSharedPreferences("barsi", Context.MODE_PRIVATE) }

    private lateinit var webView: WebView
    private lateinit var telaConfig: LinearLayout
    private lateinit var campoServidor: EditText
    private lateinit var textoErro: TextView

    private var callbackArquivo: ValueCallback<Array<Uri>>? = null

    private val atualizador by lazy { Atualizador(this) }

    /** Ponte para o motor Rust no aparelho, chamavel da pagina web. */
    private inner class PonteMotor {
        @JavascriptInterface
        fun alocacaoLocal(entrada: String): String = MotorRust.alocacaoLocal(entrada)

        @JavascriptInterface
        fun alocacaoExemplo(): String = MotorRust.alocacaoExemplo()
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        webView = WebView(this).apply {
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                databaseEnabled = true
                // Cache do WebView + service worker do servidor = offline
                // igual ao PWA. LOAD_DEFAULT respeita o que o service
                // worker decidir para cada requisicao.
                cacheMode = WebSettings.LOAD_DEFAULT
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                mediaPlaybackRequiresUserGesture = true
                setSupportZoom(false)
                builtInZoomControls = false
                displayZoomControls = false
                loadWithOverviewMode = true
                useWideViewPort = true
                allowFileAccess = false
                allowContentAccess = true
            }
            webViewClient = ClienteWeb()
            webChromeClient = ClienteChrome()
            addJavascriptInterface(PonteMotor(), "BarsiMotor")
            setDownloadListener(DownloadListener { url, _, _, _, _ ->
                abrirExterno(url)
            })
        }

        // Sessao persistente entre aberturas, como no navegador.
        CookieManager.getInstance().apply {
            setAcceptCookie(true)
            setAcceptThirdPartyCookies(webView, false)
        }

        telaConfig = montarTelaConfig()

        // Botao discreto para trocar o endereco do servidor sem apagar
        // os dados do app. Fica sobre a pagina, sem barra nativa.
        val botaoConfig = Button(this).apply {
            text = "⚙"
            alpha = 0.45f
            // Pequeno e com margem: nao cobre o conteudo da pagina.
            val lado = (40 * resources.displayMetrics.density).toInt()
            val margem = (10 * resources.displayMetrics.density).toInt()
            layoutParams = FrameLayout.LayoutParams(
                lado, lado, Gravity.BOTTOM or Gravity.END
            ).apply { setMargins(margem, margem, margem, margem) }
            setPadding(0, 0, 0, 0)
            setOnClickListener { mostrarConfig(null) }
        }

        setContentView(
            FrameLayout(this).apply {
                addView(webView)
                addView(telaConfig)
                addView(botaoConfig)
            }
        )

        val servidor = servidorSalvo()
        if (servidor.isEmpty()) {
            mostrarConfig(null)
        } else {
            mostrarWeb()
            val rota = extrairRotaDeepLink(intent)
            webView.loadUrl(if (rota != null) "$servidor$rota" else servidor)
        }

        // Atualizador: verifica em segundo plano, sem travar a
        // abertura; o aviso so aparece se houver build novo.
        atualizador.verificarNaAbertura()
    }

    override fun onNewIntent(intent: Intent?) {
        super.onNewIntent(intent)
        setIntent(intent)
        val servidor = servidorSalvo()
        val rota = extrairRotaDeepLink(intent)
        if (servidor.isNotEmpty() && rota != null) {
            mostrarWeb()
            webView.loadUrl("$servidor$rota")
        }
    }

    /** Aceita apenas rotas internas conhecidas via esquema barsi:// (sem URL arbitraria). */
    private fun extrairRotaDeepLink(intent: Intent?): String? {
        val data = intent?.data ?: return null
        if (data.scheme != "barsi") return null
        val segmento = (data.host ?: data.path?.trimStart('/') ?: "").lowercase()
        return if (segmento in ROTAS_DEEP_LINK) "/$segmento" else null
    }

    override fun onResume() {
        super.onResume()
        // Voltou da tela de permissao de instalacao: continua daqui.
        atualizador.retomarSePendente()
    }

    @Deprecated("Activity classica sem AndroidX: voltar navega no historico web")
    override fun onBackPressed() {
        when {
            telaConfig.visibility == View.VISIBLE &&
                servidorSalvo().isNotEmpty() -> mostrarWeb()
            webView.canGoBack() -> webView.goBack()
            else -> super.onBackPressed()
        }
    }

    override fun onPause() {
        super.onPause()
        CookieManager.getInstance().flush()
    }

    override fun onDestroy() {
        webView.destroy()
        super.onDestroy()
    }

    @Deprecated("Activity classica sem AndroidX: resultado do seletor de arquivo")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == CODIGO_ARQUIVO) {
            val uris = if (resultCode == RESULT_OK) {
                WebChromeClient.FileChooserParams.parseResult(resultCode, data)
            } else {
                null
            }
            callbackArquivo?.onReceiveValue(uris)
            callbackArquivo = null
        }
    }

    private fun servidorSalvo(): String =
        (prefs.getString("servidor", "") ?: "").trim().trimEnd('/')

    private fun mostrarWeb() {
        telaConfig.visibility = View.GONE
        webView.visibility = View.VISIBLE
    }

    private fun mostrarConfig(erro: String?) {
        campoServidor.setText(servidorSalvo())
        textoErro.text = erro ?: ""
        textoErro.visibility = if (erro.isNullOrEmpty()) View.GONE else View.VISIBLE
        telaConfig.visibility = View.VISIBLE
        webView.visibility = View.GONE
    }

    private fun montarTelaConfig(): LinearLayout {
        val margem = (24 * resources.displayMetrics.density).toInt()
        campoServidor = EditText(this).apply {
            hint = "Endereco do servidor (https://...)"
            setSingleLine(true)
        }
        textoErro = TextView(this).apply { visibility = View.GONE }
        val botaoAbrir = Button(this).apply {
            text = "SALVAR E ABRIR"
            setOnClickListener {
                val endereco = normalizarEndereco(campoServidor.text.toString())
                if (endereco == null) {
                    mostrarConfig("Endereco invalido. Confira e tente de novo.")
                } else {
                    prefs.edit().putString("servidor", endereco).apply()
                    mostrarWeb()
                    webView.loadUrl(endereco)
                }
            }
        }
        val botaoRecarregar = Button(this).apply {
            text = "RECARREGAR PAGINA"
            setOnClickListener {
                mostrarWeb()
                webView.reload()
            }
        }
        return LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(margem, margem, margem, margem)
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
            visibility = View.GONE
            addView(TextView(context).apply {
                text = "Barsi Quant IA"
                textSize = 22f
            })
            addView(TextView(context).apply {
                text = "O app mostra a mesma interface web do servidor. " +
                    "Digite o endereco uma vez; ele fica guardado so neste aparelho."
            })
            addView(campoServidor)
            addView(textoErro)
            addView(botaoAbrir)
            addView(botaoRecarregar)
        }
    }

    /** Aceita com ou sem esquema; sem esquema assume https. */
    private fun normalizarEndereco(bruto: String): String? {
        var endereco = bruto.trim().trimEnd('/')
        if (endereco.isEmpty()) return null
        if (!endereco.contains("://")) endereco = "https://$endereco"
        val uri = Uri.parse(endereco)
        return if ((uri.scheme == "https" || uri.scheme == "http") &&
            !uri.host.isNullOrEmpty()
        ) {
            endereco
        } else {
            null
        }
    }

    private fun abrirExterno(url: String) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
        } catch (_: Exception) {
            // Sem app para abrir o link: fica onde esta.
        }
    }

    private inner class ClienteWeb : WebViewClient() {

        override fun shouldOverrideUrlLoading(
            view: WebView,
            request: WebResourceRequest
        ): Boolean {
            val url = request.url
            val hostServidor = Uri.parse(servidorSalvo()).host
            val mesmoServidor = url.host != null && url.host == hostServidor &&
                (url.scheme == "https" || url.scheme == "http")
            return if (mesmoServidor) {
                false // carrega dentro do app, igual ao web
            } else {
                abrirExterno(url.toString())
                true
            }
        }

        override fun onReceivedError(
            view: WebView,
            request: WebResourceRequest,
            error: WebResourceError
        ) {
            super.onReceivedError(view, request, error)
            // Erro na pagina principal sem cache do service worker para
            // segurar (ex.: primeira abertura com a caixa desligada):
            // mostra a configuracao com o motivo, em vez da pagina de
            // erro crua do WebView. Com cache, o service worker serve a
            // pagina guardada e este erro nem aparece para o investidor.
            if (request.isForMainFrame) {
                mostrarConfig(
                    "Nao consegui falar com o servidor. Se a TV Box estiver " +
                        "desligada, abra o app uma vez com ela ligada para " +
                        "guardar a copia offline; depois ele abre do cache."
                )
            }
        }
    }

    private inner class ClienteChrome : WebChromeClient() {

        override fun onShowFileChooser(
            webView: WebView,
            filePathCallback: ValueCallback<Array<Uri>>,
            fileChooserParams: FileChooserParams
        ): Boolean {
            callbackArquivo?.onReceiveValue(null)
            callbackArquivo = filePathCallback
            return try {
                @Suppress("DEPRECATION")
                startActivityForResult(fileChooserParams.createIntent(), CODIGO_ARQUIVO)
                true
            } catch (_: Exception) {
                callbackArquivo = null
                false
            }
        }
    }

    companion object {
        private const val CODIGO_ARQUIVO = 1001
        private val ROTAS_DEEP_LINK = setOf(
            "carteira", "metas", "aportes", "budget",
            "extratos", "insights", "quant", "analytics", "wrapped", "trader-sim"
        )
    }
}
