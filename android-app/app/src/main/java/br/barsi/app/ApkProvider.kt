package br.barsi.app

import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.provider.OpenableColumns
import java.io.File
import java.io.FileNotFoundException

/**
 * Entrega o APK baixado ao instalador do Android.
 *
 * Equivalente minimo do FileProvider do AndroidX, escrito com a
 * biblioteca padrao para o app seguir sem dependencias de terceiros:
 * serve somente arquivos da pasta cache/atualizacoes, sem caminho
 * arbitrario, e o provedor nao e exportado (so quem recebe a
 * permissao temporaria da intent le o arquivo).
 */
class ApkProvider : ContentProvider() {

    override fun onCreate(): Boolean = true

    private fun arquivoDe(uri: Uri): File {
        val nome = uri.lastPathSegment ?: throw FileNotFoundException("sem nome")
        if (nome.contains("/") || nome.contains("..") || !nome.endsWith(".apk")) {
            throw FileNotFoundException("nome invalido")
        }
        val contexto = context ?: throw FileNotFoundException("sem contexto")
        val arquivo = File(File(contexto.cacheDir, "atualizacoes"), nome)
        if (!arquivo.exists()) throw FileNotFoundException("nao encontrado")
        return arquivo
    }

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        return ParcelFileDescriptor.open(
            arquivoDe(uri), ParcelFileDescriptor.MODE_READ_ONLY
        )
    }

    override fun getType(uri: Uri): String =
        "application/vnd.android.package-archive"

    override fun query(
        uri: Uri,
        projection: Array<out String>?,
        selection: String?,
        selectionArgs: Array<out String>?,
        sortOrder: String?
    ): Cursor {
        val arquivo = arquivoDe(uri)
        val colunas = projection ?: arrayOf(
            OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE
        )
        val cursor = MatrixCursor(colunas)
        val valores = colunas.map { coluna ->
            when (coluna) {
                OpenableColumns.DISPLAY_NAME -> arquivo.name
                OpenableColumns.SIZE -> arquivo.length()
                else -> null
            }
        }.toTypedArray()
        cursor.addRow(valores)
        return cursor
    }

    override fun insert(uri: Uri, values: ContentValues?): Uri? = null

    override fun delete(
        uri: Uri,
        selection: String?,
        selectionArgs: Array<out String>?
    ): Int = 0

    override fun update(
        uri: Uri,
        values: ContentValues?,
        selection: String?,
        selectionArgs: Array<out String>?
    ): Int = 0
}
