// Versoes fixas e compativeis entre si: AGP 8.5.2 + Kotlin 2.0.20 + Gradle 8.9 (wrapper).
// Chaquopy 17.2.0 embute o backend Python lite (interface inteira no celular).
plugins {
    id("com.android.application") version "8.5.2" apply false
    id("org.jetbrains.kotlin.android") version "2.0.20" apply false
    id("com.chaquo.python") version "17.2.0" apply false
}

// Diagnostico de CI: o log completo do job nao e publico, entao a
// causa de uma falha de build sai como annotation do Actions
// (linha ::error::), legivel pela API publica de annotations.
gradle.buildFinished {
    val falha = failure
    if (falha != null) {
        var causa: Throwable? = falha
        var nivel = 0
        while (causa != null && nivel < 6) {
            val texto = (causa.message ?: causa.javaClass.name)
                .replace("\n", " | ").take(900)
            println("::error::build nivel $nivel: $texto")
            causa = causa.cause
            nivel++
        }
    }
}
