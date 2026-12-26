package br.barsi.app

/**
 * Ponte Kotlin <-> Rust (JNI manual, sem UniFFI).
 *
 * O `external fun` declara uma funcao sem corpo no Kotlin: a
 * implementacao e o simbolo exportado pela biblioteca nativa
 * `libbarsi_core.so` (crate barsi-core em native/rust), com o nome
 * que a convencao JNI espera:
 * `Java_br_barsi_app_MotorRust_alocacaoExemplo`.
 * Se pacote, classe ou metodo mudarem aqui, o nome no Rust
 * (src/jni_android.rs) precisa acompanhar.
 */
object MotorRust {

    init {
        // Carrega libbarsi_core.so de dentro do APK (jniLibs/arm64-v8a).
        System.loadLibrary("barsi_core")
    }

    /** Roda o motor de alocacao Rust sobre dados de exemplo embutidos. */
    external fun alocacaoExemplo(): String

    /**
     * Roda o motor Rust sobre o snapshot real guardado no aparelho.
     * Entrada em texto: cabecalho `orcamento;patrimonio;dy_minimo` e
     * uma linha `ticker;setor;preco;dy;margem;valor_atual` por posicao.
     */
    external fun alocacaoLocal(entrada: String): String
}
