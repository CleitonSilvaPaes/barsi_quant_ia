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
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.zip.GZIPInputStream
import kotlin.concurrent.thread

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
    private lateinit var textoLog: TextView
    private lateinit var telaEstado: LinearLayout
    private lateinit var textoEstado: TextView
    private lateinit var botaoTentarDeNovo: Button

    private var callbackArquivo: ValueCallback<Array<Uri>>? = null
    private lateinit var seloOrigem: TextView
    @Volatile private var servidorLocalNoAr = false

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
        telaEstado = montarTelaEstado()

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

        // Selo de origem: TV Box (primario) ou servidor local lite,
        // com a idade do dado quando local. Discreto, canto inferior.
        seloOrigem = TextView(this).apply {
            text = ""
            textSize = 11f
            alpha = 0.75f
            val margem = (10 * resources.displayMetrics.density).toInt()
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.WRAP_CONTENT,
                FrameLayout.LayoutParams.WRAP_CONTENT,
                Gravity.BOTTOM or Gravity.START
            ).apply { setMargins(margem, margem, margem, margem) }
        }

        setContentView(
            FrameLayout(this).apply {
                addView(webView)
                addView(telaEstado)
                addView(telaConfig)
                addView(botaoConfig)
                addView(seloOrigem)
            }
        )

        val servidor = servidorSalvo()
        if (servidor.isEmpty()) {
            mostrarConfig(null)
        } else {
            mostrarWeb()
            val rota = extrairRotaDeepLink(intent) ?: ""
            decidirOrigem(servidor, rota)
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
        // Primario caiu com o app aberto (caixa desligada depois da
        // sincronizacao): a pagina guardada no cache continuava na
        // origem do primario, buscava dado fora, falhava e zerava o
        // cockpit mesmo com a replica no aparelho. Ao voltar para
        // o app, se a pagina atual e do primario e ele nao responde
        // mais, troca para o servidor local sobre a replica.
        val servidor = servidorSalvo()
        val urlAtual = webView.url ?: ""
        if (servidor.isNotEmpty() && urlAtual.startsWith(servidor) &&
            telaConfig.visibility != View.VISIBLE
        ) {
            val rota = Uri.parse(urlAtual).path ?: ""
            thread {
                val primarioNoAr = try {
                    val conn = URL("$servidor/health").openConnection()
                        as HttpURLConnection
                    conn.connectTimeout = 2500
                    conn.readTimeout = 2500
                    val ok = conn.responseCode in 200..499
                    conn.disconnect()
                    ok
                } catch (_: Exception) {
                    false
                }
                if (!primarioNoAr) {
                    registrarLog(
                        "primario fora ao retomar: trocando para o " +
                            "servidor local sobre a replica")
                    runOnUiThread {
                        seloOrigem.text = "Servidor local (TV Box fora)"
                        subirServidorLocal(
                            if (rota in ROTAS_DEEP_LINK.map { "/$it" } ||
                                rota == "/"
                            ) rota else "")
                    }
                }
            }
        }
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
        normalizarEndereco(prefs.getString("servidor", "") ?: "") ?: ""

    private fun mostrarWeb() {
        telaConfig.visibility = View.GONE
        webView.visibility = View.VISIBLE
    }

    private fun mostrarConfig(erro: String?) {
        esconderEstado()
        textoLog.text = lerLog()
        campoServidor.setText(servidorSalvo())
        textoErro.text = erro ?: ""
        textoErro.visibility = if (erro.isNullOrEmpty()) View.GONE else View.VISIBLE
        telaConfig.visibility = View.VISIBLE
        webView.visibility = View.GONE
    }

    /**
     * Nunca tela branca muda: carregando, erro com causa legivel e
     * botao de tentar de novo ficam nesta camada sobre o WebView.
     */
    private fun montarTelaEstado(): LinearLayout {
        val margem = (24 * resources.displayMetrics.density).toInt()
        textoEstado = TextView(this).apply {
            textSize = 16f
            gravity = Gravity.CENTER
        }
        botaoTentarDeNovo = Button(this).apply {
            text = "TENTAR DE NOVO"
            visibility = View.GONE
            setOnClickListener {
                val servidor = servidorSalvo()
                if (servidor.isNotEmpty()) decidirOrigem(servidor, "")
            }
        }
        return LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(android.graphics.Color.WHITE)
            setPadding(margem, margem, margem, margem)
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
            visibility = View.GONE
            addView(textoEstado)
            addView(botaoTentarDeNovo)
        }
    }

    private fun mostrarEstado(mensagem: String, erro: Boolean = false) {
        runOnUiThread {
            textoEstado.text = mensagem
            botaoTentarDeNovo.visibility = if (erro) View.VISIBLE else View.GONE
            telaEstado.visibility = View.VISIBLE
        }
    }

    private fun esconderEstado() {
        runOnUiThread { telaEstado.visibility = View.GONE }
    }

    /** Log local sem segredo, visivel na tela de configuracao. */
    private fun registrarLog(mensagem: String) {
        try {
            val arquivo = File(filesDir, "barsi_app.log")
            val linha = java.text.SimpleDateFormat(
                "yyyy-MM-dd HH:mm:ss", java.util.Locale.US
            ).format(java.util.Date()) + " " + mensagem + "\n"
            arquivo.appendText(linha)
            if (arquivo.length() > 64_000) {
                arquivo.writeText(arquivo.readText().takeLast(32_000))
            }
        } catch (_: Exception) {
        }
    }

    private fun lerLog(): String = try {
        File(filesDir, "barsi_app.log").readText().takeLast(4000)
    } catch (_: Exception) {
        "(sem log ainda)"
    }

    private fun montarTelaConfig(): LinearLayout {
        val margem = (24 * resources.displayMetrics.density).toInt()
        campoServidor = EditText(this).apply {
            hint = "Endereco do servidor (https://...)"
            setSingleLine(true)
        }
        textoErro = TextView(this).apply { visibility = View.GONE }
        textoLog = TextView(this).apply {
            textSize = 11f
            setTextIsSelectable(true)
        }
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
            addView(TextView(context).apply {
                text = "Log do app (sem segredos):"
            })
            addView(textoLog)
        }
    }

    /**
     * Aceita com ou sem esquema; sem esquema assume https. Devolve
     * so a origem (esquema, host e porta): endereco salvo com
     * caminho de pagina, como o de login, gerava rotas de
     * sincronizacao inexistentes e 404 na replica, enquanto a
     * navegacao funcionava porque a pagina existe.
     */
    private fun normalizarEndereco(bruto: String): String? {
        var endereco = bruto.trim().trimEnd('/')
        if (endereco.isEmpty()) return null
        if (!endereco.contains("://")) endereco = "https://$endereco"
        val uri = Uri.parse(endereco)
        if ((uri.scheme != "https" && uri.scheme != "http") ||
            uri.host.isNullOrEmpty()
        ) {
            return null
        }
        val porta = if (uri.port > 0) ":${uri.port}" else ""
        return "${uri.scheme}://${uri.host}$porta"
    }

    private fun abrirExterno(url: String) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
        } catch (_: Exception) {
            // Sem app para abrir o link: fica onde esta.
        }
    }

    private inner class ClienteWeb : WebViewClient() {

        override fun onPageFinished(view: WebView, url: String?) {
            super.onPageFinished(view, url)
            // Snapshot desce tambem depois do login: na abertura a
            // sessao pode ainda nao existir e a primeira tentativa
            // volta sem cookie. Sem isto o local abre zerado.
            val servidor = servidorSalvo()
            if (servidor.isNotEmpty() && url != null &&
                url.startsWith(servidor) && !url.contains("/login")) {
                thread { sincronizarComPrimario(servidor) }
            }
        }

        override fun shouldOverrideUrlLoading(
            view: WebView,
            request: WebResourceRequest
        ): Boolean {
            val url = request.url
            val hostServidor = Uri.parse(servidorSalvo()).host
            val mesmoServidor = url.host != null &&
                (url.host == hostServidor || url.host == "127.0.0.1") &&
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
                registrarLog(
                    "WebView erro ${error.errorCode} em ${request.url}: " +
                        "${error.description}")
                if (request.url.host == "127.0.0.1") {
                    mostrarEstado(
                        "O servidor local nao respondeu na pagina " +
                            "(${error.description}). Toque em tentar de " +
                            "novo; o log fica na engrenagem.",
                        erro = true)
                } else {
                    // Primario fora no meio da sessao: em vez da tela
                    // de configuracao, o servidor local assume sobre
                    // a replica guardada, com a mesma interface.
                    registrarLog(
                        "primario fora na navegacao: trocando para o " +
                            "servidor local sobre a replica")
                    seloOrigem.text = "Servidor local (TV Box fora)"
                    val rota = request.url.path ?: ""
                    subirServidorLocal(
                        if (rota in ROTAS_DEEP_LINK.map { "/$it" } ||
                            rota == "/"
                        ) rota else "")
                }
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


    /**
     * TV Box responde: interface do primario, snapshot desce e a fila
     * offline sobe. Nao responde: backend lite embutido (Chaquopy)
     * serve a mesma interface em 127.0.0.1 a partir do snapshot
     * guardado. O celular nunca vira primario.
     */
    private fun decidirOrigem(servidor: String, rota: String) {
        seloOrigem.text = "Procurando a TV Box..."
        mostrarEstado("Procurando a TV Box...")
        thread {
            val primarioNoAr = try {
                val conn = URL("$servidor/health").openConnection()
                    as HttpURLConnection
                conn.connectTimeout = 2500
                conn.readTimeout = 2500
                val ok = conn.responseCode in 200..499
                conn.disconnect()
                ok
            } catch (_: Exception) {
                false
            }
            runOnUiThread {
                if (primarioNoAr) {
                    seloOrigem.text = "TV Box (primario)"
                    esconderEstado()
                    webView.loadUrl("$servidor$rota")
                    thread { sincronizarComPrimario(servidor) }
                } else {
                    seloOrigem.text = "Servidor local (TV Box fora)"
                    subirServidorLocal(rota)
                }
            }
        }
    }

    private fun tokenLocal(): String {
        var token = prefs.getString("token_local", "") ?: ""
        if (token.isEmpty()) {
            val bytes = ByteArray(32)
            SecureRandom().nextBytes(bytes)
            token = bytes.joinToString("") { "%02x".format(it) }
            prefs.edit().putString("token_local", token).apply()
        }
        return token
    }

    /** Banco que o servidor local le: a replica guardada, se houver. */
    private fun bancoLocal(): File {
        val replica = File(filesDir, "replica.db")
        return if (replica.exists() && replica.length() > 0) replica
        else File(filesDir, "barsi_local.db")
    }

    private fun subirServidorLocal(rota: String) {
        val token = tokenLocal()
        val semReplica = bancoLocal().name != "replica.db"
        if (semReplica) {
            seloOrigem.text = "Servidor local (sem replica ainda)"
            mostrarEstado(
                "Subindo o servidor local...\n\nAinda nao ha replica " +
                    "guardada: a interface abre vazia. Abra o app uma " +
                    "vez com a TV Box ligada para sincronizar seus dados.")
        } else {
            val gerado = prefs.getString("replica_gerado_em", "") ?: ""
            seloOrigem.text = "Servidor local (replica de $gerado)"
            mostrarEstado("Subindo o servidor local...")
        }
        if (!servidorLocalNoAr) {
            servidorLocalNoAr = true
            thread {
                try {
                    if (!Python.isStarted()) {
                        Python.start(AndroidPlatform(this))
                    }
                    val db = bancoLocal().absolutePath
                    val lite = Python.getInstance().getModule("barsi.mobile_lite")
                    registrarLog("servidor local subindo sobre $db")
                    // Bloqueia a thread: uvicorn servindo em 127.0.0.1.
                    lite.callAttr("iniciar", db, token, PORTA_LOCAL)
                    registrarLog("servidor local encerrou")
                    servidorLocalNoAr = false
                } catch (e: Exception) {
                    if ((e.message ?: "").contains("already started")) {
                        // Python ja iniciado por abertura anterior:
                        // o servidor local ja esta no ar, nao e falha.
                        registrarLog(
                            "servidor local ja estava no ar " +
                                "(Python already started)")
                        return@thread
                    }
                    servidorLocalNoAr = false
                    registrarLog("servidor local nao subiu: ${e.message}")
                    mostrarEstado(
                        "O servidor local nao subiu.\n\n${e.message}\n\n" +
                            "Toque em tentar de novo; o log fica na " +
                            "engrenagem.",
                        erro = true)
                }
            }
        }
        // Espera o backend lite responder na rota dele e entra ja
        // autenticado pelo token. Qualquer resposta HTTP prova que
        // o servidor esta no ar; silencio ate o limite vira erro
        // declarado com retry, nunca tela branca muda.
        thread {
            var ultimoErro = "sem resposta"
            // Poll de 100 ms (900 tentativas = mesmo limite de 90 s):
            // com 500 ms, o servidor ja no ar esperava em media
            // 250 ms so para ser percebido (medido no estudo de
            // tamanho/partida); agora a espera media cai para 50 ms.
            for (tentativa in 1..900) {
                try {
                    val conn = URL(
                        "http://127.0.0.1:$PORTA_LOCAL/api/mobile/origem")
                        .openConnection() as HttpURLConnection
                    conn.connectTimeout = 1000
                    conn.readTimeout = 1000
                    val codigo = conn.responseCode
                    conn.disconnect()
                    if (codigo in 200..599) {
                        registrarLog(
                            "servidor local respondeu $codigo " +
                                "na tentativa $tentativa")
                        runOnUiThread {
                            esconderEstado()
                            webView.loadUrl(
                                "http://127.0.0.1:$PORTA_LOCAL/__mobile_auth" +
                                    "?token=$token")
                            if (rota.isNotEmpty()) {
                                webView.postDelayed({
                                    webView.loadUrl(
                                        "http://127.0.0.1:$PORTA_LOCAL$rota")
                                }, 800)
                            }
                        }
                        return@thread
                    }
                } catch (e: Exception) {
                    ultimoErro = e.message ?: e.javaClass.simpleName
                }
                if (tentativa % 100 == 0) {
                    mostrarEstado(
                        "Subindo o servidor local... " +
                            "(${tentativa / 10}s, ainda sem resposta)")
                }
                Thread.sleep(100)
            }
            registrarLog("servidor local sem resposta: $ultimoErro")
            mostrarEstado(
                "O servidor local nao respondeu em 90 segundos.\n\n" +
                    "Ultimo erro: $ultimoErro\n\nToque em tentar de " +
                    "novo; o log fica na engrenagem.",
                erro = true)
        }
    }

    /**
     * Com o primario no ar: sobe a fila offline guardada no banco
     * local (idempotente por UUID no primario) e desce o snapshot
     * novo para a proxima vez sem TV Box. Usa os cookies da sessao
     * ja aberta no WebView; sem sessao, nao faz nada.
     */
    private fun sincronizarComPrimario(servidor: String) {
        try {
            val cookies = CookieManager.getInstance().getCookie(servidor)
                ?: return
            // 1) Fila pendente do servidor local, se ele ja subiu um dia.
            try {
                val filaConn = URL(
                    "http://127.0.0.1:$PORTA_LOCAL/api/mobile/fila")
                    .openConnection() as HttpURLConnection
                filaConn.connectTimeout = 1500
                filaConn.readTimeout = 1500
                filaConn.setRequestProperty("X-Barsi-Token-Local", tokenLocal())
                if (filaConn.responseCode == 200) {
                    val corpo = filaConn.inputStream.bufferedReader().readText()
                    if (corpo.contains("\"uuid\"")) {
                        val envio = URL("$servidor/api/sync/eventos")
                            .openConnection() as HttpURLConnection
                        envio.requestMethod = "POST"
                        envio.doOutput = true
                        envio.setRequestProperty("Cookie", cookies)
                        envio.setRequestProperty(
                            "Content-Type", "application/json")
                        envio.outputStream.use { it.write(corpo.toByteArray()) }
                        if (envio.responseCode in 200..299) {
                            val uuids = Regex("\"uuid\"\\s*:\\s*\"([^\"]+)\"")
                                .findAll(corpo).map { it.groupValues[1] }.toList()
                            val ack = URL(
                                "http://127.0.0.1:$PORTA_LOCAL/api/mobile/fila/ack")
                                .openConnection() as HttpURLConnection
                            ack.requestMethod = "POST"
                            ack.doOutput = true
                            ack.setRequestProperty(
                                "X-Barsi-Token-Local", tokenLocal())
                            ack.setRequestProperty(
                                "Content-Type", "application/json")
                            val ackCorpo = "{\"uuids\":[" +
                                uuids.joinToString(",") { "\"$it\"" } + "]}"
                            ack.outputStream.use {
                                it.write(ackCorpo.toByteArray())
                            }
                            ack.responseCode
                            ack.disconnect()
                        }
                        envio.disconnect()
                    }
                }
                filaConn.disconnect()
            } catch (_: Exception) {
                // Servidor local nunca subiu: nada na fila.
            }
            // 2) Replica SQLite: so baixa quando a versao muda.
            sincronizarReplica(servidor, cookies)
        } catch (e: Exception) {
            registrarLog("sincronizacao falhou: ${e.message}")
        }
    }


    /**
     * Replica SQLite sincronizada: confere a versao no primario e so
     * baixa a copia (~31 MB comprimidos) quando mudou. Hash
     * conferido antes da troca atomica; falha mantem a copia boa
     * anterior. Escrita local nunca sobe por aqui: ela vai na fila
     * de eventos, aplicada pelo primario no retorno.
     */
    private fun sincronizarReplica(servidor: String, cookies: String) {
        val meta = URL("$servidor/api/sync/replica/meta")
            .openConnection() as HttpURLConnection
        meta.connectTimeout = 5000
        meta.readTimeout = 10000
        meta.setRequestProperty("Cookie", cookies)
        val codigoMeta = meta.responseCode
        if (codigoMeta != 200) {
            registrarLog(
                "replica: meta falhou HTTP $codigoMeta " +
                    "(sessao ainda nao aberta?)")
            meta.disconnect()
            return
        }
        val metaTexto = meta.inputStream.bufferedReader().readText()
        meta.disconnect()
        val versaoNova = Regex("\"versao\"\\s*:\\s*\"([^\"]+)\"")
            .find(metaTexto)?.groupValues?.get(1) ?: ""
        val versaoGuardada = prefs.getString("replica_versao", "") ?: ""
        val replicaAtual = File(filesDir, "replica.db")
        if (versaoNova.isNotEmpty() && versaoNova == versaoGuardada &&
            replicaAtual.exists()) {
            registrarLog("replica sem mudanca (versao $versaoNova), nao baixou")
            return
        }
        val download = URL("$servidor/api/sync/replica")
            .openConnection() as HttpURLConnection
        download.connectTimeout = 10000
        download.readTimeout = 60000
        download.setRequestProperty("Cookie", cookies)
        val codigo = download.responseCode
        if (codigo != 200) {
            registrarLog("replica: download falhou HTTP $codigo")
            download.disconnect()
            return
        }
        val shaEsperado = download.getHeaderField("X-Replica-Sha256") ?: ""
        val versaoBaixada = download.getHeaderField("X-Replica-Versao") ?: ""
        val geradoEm = download.getHeaderField("X-Replica-Gerado-Em") ?: ""
        val tmpGz = File(filesDir, "replica.db.gz.tmp")
        val tmpDb = File(filesDir, "replica.db.tmp")
        try {
            val digest = MessageDigest.getInstance("SHA-256")
            var transferidos = 0L
            download.inputStream.use { entrada ->
                tmpGz.outputStream().use { saida ->
                    val buffer = ByteArray(64 * 1024)
                    while (true) {
                        val lidos = entrada.read(buffer)
                        if (lidos < 0) break
                        digest.update(buffer, 0, lidos)
                        saida.write(buffer, 0, lidos)
                        transferidos += lidos
                    }
                }
            }
            val shaBaixado = digest.digest()
                .joinToString("") { "%02x".format(it) }
            if (shaEsperado.isEmpty() || shaBaixado != shaEsperado) {
                registrarLog(
                    "replica recusada: hash nao confere, copia " +
                        "anterior mantida")
                return
            }
            GZIPInputStream(tmpGz.inputStream()).use { entrada ->
                tmpDb.outputStream().use { saida -> entrada.copyTo(saida) }
            }
            val cabecalho = ByteArray(16)
            tmpDb.inputStream().use { it.read(cabecalho) }
            if (!String(cabecalho).startsWith("SQLite format 3")) {
                registrarLog(
                    "replica recusada: nao e banco SQLite, copia " +
                        "anterior mantida")
                return
            }
            // Troca atomica: a copia boa anterior so sai quando a
            // nova ja esta inteira e conferida no aparelho.
            File(filesDir, "replica.db-wal").delete()
            File(filesDir, "replica.db-shm").delete()
            if (!tmpDb.renameTo(replicaAtual)) {
                tmpDb.copyTo(replicaAtual, overwrite = true)
                tmpDb.delete()
            }
            prefs.edit()
                .putString("replica_versao", versaoBaixada)
                .putString("replica_gerado_em", geradoEm)
                .apply()
            registrarLog(
                "replica sincronizada: $transferidos bytes " +
                    "transferidos, banco de ${replicaAtual.length()} " +
                    "bytes, gerada em $geradoEm")
            recarregarReplicaLocal(replicaAtual)
        } catch (e: Exception) {
            registrarLog(
                "replica: sincronizacao falhou (${e.message}), " +
                    "copia anterior mantida")
        } finally {
            tmpGz.delete()
            tmpDb.delete()
            download.disconnect()
        }
    }

    /** Servidor local ja no ar passa a ler a replica nova. */
    private fun recarregarReplicaLocal(replica: File) {
        try {
            val conn = URL(
                "http://127.0.0.1:$PORTA_LOCAL/api/mobile/replica/recarregar")
                .openConnection() as HttpURLConnection
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.connectTimeout = 1500
            conn.readTimeout = 1500
            conn.setRequestProperty("X-Barsi-Token-Local", tokenLocal())
            conn.setRequestProperty("Content-Type", "application/json")
            val corpo = "{\"db_path\":\"${replica.absolutePath}\"}"
            conn.outputStream.use { it.write(corpo.toByteArray()) }
            registrarLog("replica recarregada no local: HTTP ${conn.responseCode}")
            conn.disconnect()
        } catch (_: Exception) {
            // Local nao esta no ar: a proxima abertura ja le a replica.
        }
    }

    companion object {
        private const val CODIGO_ARQUIVO = 1001
        private const val PORTA_LOCAL = 8765
        private val ROTAS_DEEP_LINK = setOf(
            "carteira", "metas", "aportes", "budget",
            "extratos", "insights", "quant", "analytics", "wrapped", "trader-sim"
        )
    }
}
