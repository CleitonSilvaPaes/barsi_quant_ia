package br.barsi.app

import android.app.Activity
import android.content.Context
import android.os.Bundle
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.text.InputType
import android.util.Base64
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.KeyStore
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.UUID
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlin.concurrent.thread

/**
 * Replica de leitura do primario (TV Box): baixa o snapshot, guarda no
 * aparelho e mostra com selo de idade; sem servidor, abre do snapshot
 * guardado. Lancamentos entram numa fila com UUID e sobem de forma
 * idempotente quando o primario volta. O motor de alocacao local e o
 * Rust (MotorRust), calculado sobre o snapshot.
 *
 * Endereco do servidor e credenciais sao digitados pelo investidor e
 * ficam so no aparelho: nada disso vai embutido no APK nem no repo.
 * A sessao (cookie) fica cifrada com chave do Android Keystore.
 */
class MainActivity : Activity() {

    private lateinit var selo: TextView
    private lateinit var conteudo: TextView
    private lateinit var campoServidor: EditText
    private lateinit var campoUsuario: EditText
    private lateinit var campoSenha: EditText
    private lateinit var campoTotp: EditText
    private lateinit var campoTicker: EditText
    private lateinit var campoValor: EditText
    private lateinit var campoData: EditText

    private val prefs by lazy { getSharedPreferences("barsi", Context.MODE_PRIVATE) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        fun texto(t: String, tamanho: Float = 16f) = TextView(this).apply {
            text = t
            textSize = tamanho
            setPadding(48, 12, 48, 12)
        }
        fun campo(dica: String, senha: Boolean = false) = EditText(this).apply {
            hint = dica
            setPadding(48, 12, 48, 12)
            if (senha) inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_VARIATION_PASSWORD
        }
        fun botao(rotulo: String, acao: () -> Unit) = Button(this).apply {
            text = rotulo
            setOnClickListener { acao() }
        }

        campoServidor = campo("Endereço do servidor (https://...)")
        campoServidor.setText(prefs.getString("servidor", "") ?: "")
        campoUsuario = campo("Usuário")
        campoSenha = campo("Senha", senha = true)
        campoTotp = campo("Código do autenticador (6 dígitos)")
        campoTicker = campo("Ticker do lançamento (ex.: PETR4)")
        campoValor = campo("Valor do lançamento (ex.: 38,73)")
        campoData = campo("Data AAAA-MM-DD")
        campoData.setText(
            SimpleDateFormat("yyyy-MM-dd", Locale.US).format(Date()))

        selo = texto("● …", 15f)
        conteudo = texto("", 15f)

        val coluna = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(texto("Barsi Quant IA", 22f))
            addView(selo)
            addView(campoServidor)
            addView(campoUsuario)
            addView(campoSenha)
            addView(campoTotp)
            addView(botao("Entrar e sincronizar") { entrarESincronizar() })
            addView(botao("Sincronizar agora") { sincronizar() })
            addView(conteudo)
            addView(texto("Lançamento rápido (entra na fila offline)", 17f))
            addView(campoTicker)
            addView(campoValor)
            addView(campoData)
            addView(botao("Enfileirar provento recebido") {
                enfileirar("provento_recebido")
            })
            addView(botao("Enfileirar aporte registrado") {
                enfileirar("aporte_registrado")
            })
        }
        setContentView(ScrollView(this).apply { addView(coluna) })

        mostrarSnapshotGuardado()
        if (sessaoGuardada() != null) sincronizar()
    }

    // ---------- sessao cifrada no Keystore ----------

    private fun chaveKeystore(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getEntry("barsi_sessao", null) as? KeyStore.SecretKeyEntry)
            ?.let { return it.secretKey }
        val gerador = KeyGenerator.getInstance(
            KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        gerador.init(
            KeyGenParameterSpec.Builder(
                "barsi_sessao",
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build())
        return gerador.generateKey()
    }

    private fun guardarSessao(cookies: String) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, chaveKeystore())
        val cifrado = cipher.doFinal(cookies.toByteArray(Charsets.UTF_8))
        prefs.edit()
            .putString("sessao_iv", Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .putString("sessao", Base64.encodeToString(cifrado, Base64.NO_WRAP))
            .apply()
    }

    private fun sessaoGuardada(): String? {
        val iv = prefs.getString("sessao_iv", null) ?: return null
        val dados = prefs.getString("sessao", null) ?: return null
        return try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(
                Cipher.DECRYPT_MODE, chaveKeystore(),
                GCMParameterSpec(128, Base64.decode(iv, Base64.NO_WRAP)))
            String(cipher.doFinal(Base64.decode(dados, Base64.NO_WRAP)),
                Charsets.UTF_8)
        } catch (e: Exception) {
            null
        }
    }

    // ---------- HTTP simples (biblioteca padrao) ----------

    private class Resposta(val codigo: Int, val corpo: String,
                           val cookies: List<String>, val destino: String?)

    private fun requisitar(metodo: String, caminho: String,
                           corpo: String? = null,
                           tipoCorpo: String? = null,
                           extras: Map<String, String> = emptyMap()): Resposta {
        val base = (prefs.getString("servidor", "") ?: "").trimEnd('/')
        val conexao = URL(base + caminho).openConnection() as HttpURLConnection
        conexao.requestMethod = metodo
        conexao.instanceFollowRedirects = false
        conexao.connectTimeout = 8000
        conexao.readTimeout = 15000
        sessaoGuardada()?.let { conexao.setRequestProperty("Cookie", it) }
        extras.forEach { (k, v) -> conexao.setRequestProperty(k, v) }
        if (corpo != null) {
            conexao.doOutput = true
            tipoCorpo?.let { conexao.setRequestProperty("Content-Type", it) }
            conexao.outputStream.use { it.write(corpo.toByteArray(Charsets.UTF_8)) }
        }
        val codigo = conexao.responseCode
        val fluxo = if (codigo in 200..399) conexao.inputStream
                    else conexao.errorStream
        val texto = fluxo?.bufferedReader()?.use(BufferedReader::readText) ?: ""
        val cookies = conexao.headerFields.entries
            .filter { it.key?.equals("Set-Cookie", true) == true }
            .flatMap { it.value }
            .map { it.substringBefore(';') }
        return Resposta(codigo, texto, cookies, conexao.getHeaderField("Location"))
    }

    private fun mesclarCookies(novos: List<String>) {
        if (novos.isEmpty()) return
        val atuais = (sessaoGuardada() ?: "").split("; ")
            .filter { it.contains('=') }
            .associate { it.substringBefore('=') to it.substringAfter('=') }
            .toMutableMap()
        novos.forEach {
            atuais[it.substringBefore('=')] = it.substringAfter('=', "")
        }
        guardarSessao(atuais.entries.joinToString("; ") { "${it.key}=${it.value}" })
    }

    private fun csrfAtual(): String? = (sessaoGuardada() ?: "")
        .split("; ").firstOrNull { it.startsWith("barsi_csrf=") }
        ?.substringAfter('=')

    // ---------- login e sincronizacao ----------

    private fun entrarESincronizar() {
        val servidor = campoServidor.text.toString().trim().trimEnd('/')
        if (!servidor.startsWith("https://") && !servidor.startsWith("http://")) {
            aviso("Informe o endereço do servidor, começando com https://")
            return
        }
        prefs.edit().putString("servidor", servidor).apply()
        val usuario = campoUsuario.text.toString().trim()
        val senha = campoSenha.text.toString()
        val totp = campoTotp.text.toString().trim()
        aviso("Entrando…")
        thread {
            try {
                // GET /login entrega o cookie CSRF e o token do formulario.
                val pagina = requisitar("GET", "/login")
                mesclarCookies(pagina.cookies)
                val tokenForm = Regex("""name="csrf_token" value="([^"]+)"""")
                    .find(pagina.corpo)?.groupValues?.get(1) ?: ""
                fun enc(s: String) = URLEncoder.encode(s, "UTF-8")
                val corpo = "username=${enc(usuario)}&password=${enc(senha)}" +
                    "&csrf_token=${enc(tokenForm)}&totp_code=${enc(totp)}"
                val login = requisitar(
                    "POST", "/login", corpo,
                    "application/x-www-form-urlencoded")
                mesclarCookies(login.cookies)
                when {
                    login.destino?.contains("/login/2fa") == true ->
                        aviso("Falta o código do autenticador: preencha e toque em Entrar de novo.")
                    login.destino?.contains("/login") == true ->
                        aviso("Login recusado: confira usuário, senha e código.")
                    sessaoGuardada()?.contains("barsi_session=") == true ->
                        sincronizar()
                    else -> aviso("Login não concluído (HTTP ${login.codigo}).")
                }
            } catch (e: Exception) {
                aviso("Sem contato com o servidor: ${e.message}")
                mostrarSnapshotGuardado()
            }
        }
    }

    private fun sincronizar() {
        if ((prefs.getString("servidor", "") ?: "").isEmpty()) {
            aviso("Informe o endereço do servidor e entre uma vez.")
            return
        }
        thread {
            try {
                subirFila()
                val resposta = requisitar("GET", "/api/sync/snapshot")
                mesclarCookies(resposta.cookies)
                when (resposta.codigo) {
                    200 -> {
                        prefs.edit().putString("snapshot", resposta.corpo).apply()
                        mostrar(resposta.corpo, online = true)
                    }
                    401, 403 -> {
                        aviso("Sessão expirada — entre de novo.")
                        mostrarSnapshotGuardado()
                    }
                    else -> {
                        aviso("Servidor respondeu HTTP ${resposta.codigo}.")
                        mostrarSnapshotGuardado()
                    }
                }
            } catch (e: Exception) {
                mostrarSnapshotGuardado()
            }
        }
    }

    private fun subirFila() {
        val fila = filaAtual()
        if (fila.length() == 0) return
        val corpo = JSONObject().put("eventos", fila).toString()
        val extras = csrfAtual()?.let { mapOf("X-CSRF-Token" to it) }
            ?: emptyMap()
        val resposta = requisitar(
            "POST", "/api/sync/eventos", corpo, "application/json", extras)
        mesclarCookies(resposta.cookies)
        if (resposta.codigo != 200) return
        val dados = JSONObject(resposta.corpo)
        val resultados = dados.optJSONArray("resultados") ?: JSONArray()
        val restantes = JSONArray()
        val porUuid = mutableMapOf<String, String>()
        for (i in 0 until resultados.length()) {
            val r = resultados.optJSONObject(i) ?: continue
            porUuid[r.optString("uuid")] = r.optString("resultado")
        }
        for (i in 0 until fila.length()) {
            val evento = fila.optJSONObject(i) ?: continue
            // aplicado/duplicado/duplicado_natural saem da fila; erro fica
            // para o investidor corrigir, sem duplicar no primario.
            if (porUuid[evento.optString("uuid")] == "erro" ||
                !porUuid.containsKey(evento.optString("uuid"))) {
                restantes.put(evento)
            }
        }
        prefs.edit().putString("fila", restantes.toString()).apply()
        dados.optJSONObject("snapshot")?.let {
            prefs.edit().putString("snapshot", it.toString()).apply()
        }
    }

    // ---------- fila offline ----------

    private fun filaAtual(): JSONArray =
        try {
            JSONArray(prefs.getString("fila", "[]") ?: "[]")
        } catch (e: Exception) {
            JSONArray()
        }

    private fun enfileirar(tipo: String) {
        val ticker = campoTicker.text.toString().trim().uppercase()
        val valor = campoValor.text.toString().trim()
            .replace(".", "").replace(',', '.').toDoubleOrNull()
        val data = campoData.text.toString().trim()
        if (valor == null || valor <= 0 || data.length != 10 ||
            (tipo == "provento_recebido" && ticker.isEmpty())) {
            aviso("Confira ticker, valor e data do lançamento.")
            return
        }
        val payload = JSONObject()
            .put("ticker", ticker)
            .put("valor_total", valor)
            .put("data_pagamento", data)
        if (tipo == "provento_recebido") payload.put("tipo_provento", "DIVIDENDO")
        val evento = JSONObject()
            .put("uuid", UUID.randomUUID().toString())
            .put("tipo", tipo)
            .put("criado_em", agoraIso())
            .put("payload", payload)
        val fila = filaAtual().put(evento)
        prefs.edit().putString("fila", fila.toString()).apply()
        aviso("Lançamento na fila (${fila.length()} pendente(s)). " +
            "Sincroniza quando o servidor estiver acessível.")
        sincronizar()
    }

    // ---------- exibicao ----------

    private fun agoraIso(): String {
        val formato = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US)
        formato.timeZone = TimeZone.getTimeZone("UTC")
        return formato.format(Date())
    }

    private fun horaDe(iso: String?): String {
        if (iso.isNullOrEmpty()) return "--:--"
        return try {
            val entrada = SimpleDateFormat(
                "yyyy-MM-dd'T'HH:mm:ss", Locale.US)
            entrada.timeZone = TimeZone.getTimeZone("UTC")
            val data = entrada.parse(iso.substring(0, 19)) ?: return "--:--"
            SimpleDateFormat("HH:mm", Locale("pt", "BR")).format(data)
        } catch (e: Exception) {
            "--:--"
        }
    }

    private fun brl(valor: Double): String =
        "R$ " + String.format(Locale("pt", "BR"), "%,.2f", valor)

    private fun aviso(mensagem: String) {
        runOnUiThread { selo.text = mensagem }
    }

    private fun mostrarSnapshotGuardado() {
        val guardado = prefs.getString("snapshot", null)
        if (guardado == null) {
            runOnUiThread {
                selo.text = "● OFFLINE · nenhum snapshot ainda — " +
                    "entre uma vez com o servidor acessível."
                conteudo.text = ""
            }
        } else {
            mostrar(guardado, online = false)
        }
    }

    private fun mostrar(snapshotJson: String, online: Boolean) {
        val pendentes = filaAtual().length()
        val texto = try {
            montarTexto(JSONObject(snapshotJson))
        } catch (e: Exception) {
            "Snapshot ilegível: ${e.message}"
        }
        val gerado = try {
            JSONObject(snapshotJson).optString("gerado_em")
        } catch (e: Exception) {
            ""
        }
        runOnUiThread {
            selo.text = (if (online) "● ONLINE · snapshot ${horaDe(gerado)}"
                         else "● OFFLINE · atualizado em ${horaDe(gerado)}" +
                             " — servidor offline") +
                if (pendentes > 0) " · $pendentes lançamento(s) pendente(s)"
                else ""
            conteudo.text = texto
        }
    }

    private fun montarTexto(s: JSONObject): String {
        val resumo = s.optJSONObject("resumo") ?: JSONObject()
        val sb = StringBuilder()
        sb.append("Patrimônio (bolsa): ${brl(resumo.optDouble("patrimonio_bolsa"))}\n")
        sb.append("DY médio: ${resumo.optDouble("dy_medio_pct")}%\n")
        sb.append("Renda estimada: ${brl(resumo.optDouble("renda_estimada_mes"))}/mês\n")

        val posicoes = s.optJSONArray("posicoes") ?: JSONArray()
        sb.append("\nPosições (${posicoes.length()}):\n")
        for (i in 0 until posicoes.length()) {
            val p = posicoes.optJSONObject(i) ?: continue
            sb.append("${p.optString("ticker")}: ${p.optInt("qtd")} x " +
                "${brl(p.optDouble("preco"))} = ${brl(p.optDouble("valor"))} " +
                "(DY ${p.optDouble("dy_pct")}%, margem " +
                "${p.optDouble("margem_seguranca")}%)\n")
        }

        val anunciados = s.optJSONArray("proventos_anunciados") ?: JSONArray()
        if (anunciados.length() > 0) {
            sb.append("\nProventos anunciados:\n")
            for (i in 0 until minOf(anunciados.length(), 10)) {
                val a = anunciados.optJSONObject(i) ?: continue
                sb.append("${a.optString("ticker")} ${a.optString("tipo")} " +
                    "paga ${a.optString("data_pagamento")}" +
                    (if (a.isNull("valor_estimado_posicao")) ""
                     else " ≈ ${brl(a.optDouble("valor_estimado_posicao"))}") +
                    "\n")
            }
        }

        val recebidos = s.optJSONArray("proventos_recebidos") ?: JSONArray()
        if (recebidos.length() > 0) {
            sb.append("\nÚltimos proventos recebidos:\n")
            for (i in 0 until minOf(recebidos.length(), 10)) {
                val r = recebidos.optJSONObject(i) ?: continue
                sb.append("${r.optString("data_pagamento")} " +
                    "${r.optString("ticker")}: " +
                    "${brl(r.optDouble("valor_total"))}\n")
            }
        }

        val alertas = s.optJSONArray("alertas_ativos") ?: JSONArray()
        if (alertas.length() > 0) {
            sb.append("\nAlertas ativos (${alertas.length()}):\n")
            for (i in 0 until minOf(alertas.length(), 10)) {
                val a = alertas.optJSONObject(i) ?: continue
                sb.append("• ${a.optString("titulo")}\n")
            }
        }

        // Alocacao calculada no aparelho pelo motor Rust, sobre o snapshot.
        sb.append("\nAlocação local (motor Rust no aparelho):\n")
        sb.append(alocacaoLocalRust(s, resumo))
        return sb.toString()
    }

    private fun alocacaoLocalRust(s: JSONObject, resumo: JSONObject): String {
        val posicoes = s.optJSONArray("posicoes") ?: JSONArray()
        val entrada = StringBuilder()
        entrada.append("750.0;${resumo.optDouble("patrimonio_bolsa")};9.0\n")
        for (i in 0 until posicoes.length()) {
            val p = posicoes.optJSONObject(i) ?: continue
            // ticker;setor;preco;dy;margem;valor_atual
            entrada.append(
                "${p.optString("ticker")};${p.optString("setor")};" +
                    "${p.optDouble("preco")};${p.optDouble("dy_pct")};" +
                    "${p.optDouble("margem_seguranca")};" +
                    "${p.optDouble("valor")}\n")
        }
        return try {
            MotorRust.alocacaoLocal(entrada.toString())
        } catch (e: UnsatisfiedLinkError) {
            "Biblioteca nativa não carregou: ${e.message}"
        }
    }
}
