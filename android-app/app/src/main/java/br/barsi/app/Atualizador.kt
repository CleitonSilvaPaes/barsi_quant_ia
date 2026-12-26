package br.barsi.app

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.widget.ProgressBar
import android.widget.Toast
import org.json.JSONArray
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone
import kotlin.concurrent.thread

/**
 * Atualizador do app: avisa quando sai build novo e atualiza.
 *
 * Na abertura (uma vez por processo, sem travar a interface), consulta
 * as Releases do repositorio oficial e pega a release `apk-*` mais
 * recente. Se ela for de outro commit e mais nova que este build,
 * pergunta ao investidor se quer atualizar agora ou adiar. Aceitando,
 * baixa o APK da propria release, confere o tamanho com o publicado e
 * abre o instalador do Android com o arquivo pronto. A confirmacao
 * final na tela do sistema e obrigatoria: nao ha instalacao
 * silenciosa para app comum fora da loja.
 *
 * Adiar lembra a tag adiada e nao repete o aviso para o mesmo build;
 * build mais novo avisa de novo. Sem rede ou qualquer erro, fica em
 * silencio e o app abre normal.
 */
class Atualizador(private val atividade: Activity) {

    private val prefs by lazy {
        atividade.getSharedPreferences("barsi", Context.MODE_PRIVATE)
    }

    private data class Release(
        val tag: String,
        val criadaEmMs: Long,
        val urlApk: String,
        val tamanhoApk: Long
    )

    /** Chamar na abertura; retorna na hora, o resto roda em segundo plano. */
    fun verificarNaAbertura() {
        if (jaVerificou) return
        jaVerificou = true
        limparApksAntigos()
        thread(name = "atualizador") {
            val release = buscarReleaseMaisRecente() ?: return@thread
            if (!ehBuildNovo(release)) return@thread
            if (prefs.getString(CHAVE_ADIADA, "") == release.tag) return@thread
            atividade.runOnUiThread { perguntar(release) }
        }
    }

    /** Ao voltar da tela de permissao do sistema, retoma a instalacao. */
    fun retomarSePendente() {
        val caminho = prefs.getString(CHAVE_PENDENTE, "") ?: ""
        if (caminho.isEmpty()) return
        val arquivo = File(caminho)
        if (!arquivo.exists()) {
            prefs.edit().remove(CHAVE_PENDENTE).apply()
            return
        }
        if (podeInstalar()) {
            prefs.edit().remove(CHAVE_PENDENTE).apply()
            abrirInstalador(arquivo)
        }
    }

    private fun ehBuildNovo(release: Release): Boolean {
        // A tag termina com os 7 primeiros caracteres do commit do
        // build (apk-AAAAMMDDHHMM-<sha7>). Mesmo commit = este build.
        val shaRelease = release.tag.substringAfterLast('-')
        val shaInstalado = BuildConfig.BUILD_SHA.take(7)
        if (shaRelease == shaInstalado) return false
        // Release criada antes deste build ser compilado e um build
        // antigo (ex.: reinstalacao de versao mais nova): nao avisa.
        return release.criadaEmMs > BuildConfig.BUILD_TIME_MS
    }

    private fun buscarReleaseMaisRecente(): Release? {
        return try {
            if (BuildConfig.RELEASES_REPO.isEmpty()) return null
            val url = "https://api.github.com/repos/" +
                BuildConfig.RELEASES_REPO + "/releases?per_page=10"
            val conexao = URL(url).openConnection() as HttpURLConnection
            conexao.connectTimeout = 8000
            conexao.readTimeout = 8000
            conexao.setRequestProperty("Accept", "application/vnd.github+json")
            conexao.setRequestProperty("User-Agent", "barsi-app")
            if (conexao.responseCode != 200) return null
            val texto = conexao.inputStream.bufferedReader().use { it.readText() }
            val releases = JSONArray(texto)
            for (i in 0 until releases.length()) {
                val item = releases.getJSONObject(i)
                val tag = item.optString("tag_name")
                if (!tag.startsWith("apk-")) continue
                val ativos = item.optJSONArray("assets") ?: continue
                for (j in 0 until ativos.length()) {
                    val ativo = ativos.getJSONObject(j)
                    if (!ativo.optString("name").endsWith(".apk")) continue
                    return Release(
                        tag = tag,
                        criadaEmMs = lerData(item.optString("created_at")),
                        urlApk = ativo.optString("browser_download_url"),
                        tamanhoApk = ativo.optLong("size")
                    )
                }
            }
            null
        } catch (_: Exception) {
            null // offline ou erro qualquer: silencio, app abre normal
        }
    }

    private fun lerData(iso: String): Long {
        return try {
            val formato = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US)
            formato.timeZone = TimeZone.getTimeZone("UTC")
            formato.parse(iso)?.time ?: 0L
        } catch (_: Exception) {
            0L
        }
    }

    private fun perguntar(release: Release) {
        if (atividade.isFinishing || atividade.isDestroyed) return
        val tamanhoMb = String.format(Locale("pt", "BR"), "%.2f", release.tamanhoApk / 1048576.0)
        AlertDialog.Builder(atividade)
            .setTitle("Nova versão disponível")
            .setMessage(
                "Saiu um build novo do app (${release.tag}, $tamanhoMb MB). " +
                    "Atualizar agora? O app baixa e abre o instalador do " +
                    "Android para você confirmar."
            )
            .setPositiveButton("Atualizar agora") { _, _ -> baixarEInstalar(release) }
            .setNegativeButton("Depois") { _, _ ->
                prefs.edit().putString(CHAVE_ADIADA, release.tag).apply()
            }
            .setCancelable(true)
            .show()
    }

    private fun baixarEInstalar(release: Release) {
        val barra = ProgressBar(
            atividade, null, android.R.attr.progressBarStyleHorizontal
        ).apply {
            max = 100
            isIndeterminate = false
        }
        val dialogo = AlertDialog.Builder(atividade)
            .setTitle("Baixando atualização")
            .setView(barra)
            .setCancelable(false)
            .show()
        thread(name = "atualizador-download") {
            val arquivo = baixar(release) { percentual ->
                atividade.runOnUiThread { barra.progress = percentual }
            }
            atividade.runOnUiThread {
                dialogo.dismiss()
                if (arquivo == null) {
                    Toast.makeText(
                        atividade,
                        "Não consegui baixar a atualização. Tente de novo depois.",
                        Toast.LENGTH_LONG
                    ).show()
                } else if (podeInstalar()) {
                    abrirInstalador(arquivo)
                } else {
                    // Falta a permissao de instalar: guarda o pendente e
                    // abre a tela do sistema; ao voltar, retomarSePendente
                    // continua daqui.
                    prefs.edit().putString(CHAVE_PENDENTE, arquivo.absolutePath).apply()
                    Toast.makeText(
                        atividade,
                        "Permita instalar apps desta fonte e volte ao app.",
                        Toast.LENGTH_LONG
                    ).show()
                    try {
                        atividade.startActivity(
                            Intent(
                                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                                Uri.parse("package:" + atividade.packageName)
                            )
                        )
                    } catch (_: Exception) {
                        Toast.makeText(
                            atividade,
                            "Abra Ajustes > Apps > acesso especial para permitir.",
                            Toast.LENGTH_LONG
                        ).show()
                    }
                }
            }
        }
    }

    /** Baixa so da release oficial e confere o tamanho publicado. */
    private fun baixar(release: Release, progresso: (Int) -> Unit): File? {
        val pasta = File(atividade.cacheDir, "atualizacoes").apply { mkdirs() }
        val destino = File(pasta, release.tag + ".apk")
        return try {
            var url = release.urlApk
            var conexao: HttpURLConnection
            var redirecionamentos = 0
            // O download da release redireciona para o CDN; segue na mao
            // conferindo que continua https.
            while (true) {
                conexao = URL(url).openConnection() as HttpURLConnection
                conexao.instanceFollowRedirects = false
                conexao.connectTimeout = 15000
                conexao.readTimeout = 30000
                conexao.setRequestProperty("User-Agent", "barsi-app")
                val codigo = conexao.responseCode
                if (codigo in 301..308) {
                    val destinoUrl = conexao.getHeaderField("Location") ?: return null
                    if (!destinoUrl.startsWith("https://")) return null
                    if (++redirecionamentos > 5) return null
                    url = destinoUrl
                    continue
                }
                break
            }
            if (conexao.responseCode != 200) return null
            var baixado = 0L
            conexao.inputStream.use { entrada ->
                FileOutputStream(destino).use { saida ->
                    val buffer = ByteArray(64 * 1024)
                    while (true) {
                        val lidos = entrada.read(buffer)
                        if (lidos < 0) break
                        saida.write(buffer, 0, lidos)
                        baixado += lidos
                        if (release.tamanhoApk > 0) {
                            progresso((baixado * 100 / release.tamanhoApk).toInt())
                        }
                    }
                }
            }
            if (release.tamanhoApk > 0 && destino.length() != release.tamanhoApk) {
                destino.delete()
                return null
            }
            destino
        } catch (_: Exception) {
            destino.delete()
            null
        }
    }

    private fun podeInstalar(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            atividade.packageManager.canRequestPackageInstalls()
        } else {
            true
        }
    }

    private fun abrirInstalador(arquivo: File) {
        val uri = Uri.parse(
            "content://" + atividade.packageName + ".apk/" + arquivo.name
        )
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, "application/vnd.android.package-archive")
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        try {
            atividade.startActivity(intent)
        } catch (_: Exception) {
            Toast.makeText(
                atividade,
                "Não consegui abrir o instalador do Android.",
                Toast.LENGTH_LONG
            ).show()
        }
    }

    private fun limparApksAntigos() {
        try {
            val pasta = File(atividade.cacheDir, "atualizacoes")
            val pendente = prefs.getString(CHAVE_PENDENTE, "") ?: ""
            pasta.listFiles()?.forEach { arquivo ->
                if (arquivo.absolutePath != pendente) arquivo.delete()
            }
        } catch (_: Exception) {
            // Limpeza e opcional; nunca trava a abertura.
        }
    }

    companion object {
        private const val CHAVE_ADIADA = "atualizacao_adiada"
        private const val CHAVE_PENDENTE = "atualizacao_pendente"
        private var jaVerificou = false
    }
}
