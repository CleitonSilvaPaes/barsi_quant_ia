// Versoes fixas e compativeis entre si: AGP 8.5.2 + Kotlin 2.0.20 + Gradle 8.9 (wrapper).
// Chaquopy 17.2.0 embute o backend Python lite (interface inteira no celular).
plugins {
    id("com.android.application") version "8.5.2" apply false
    id("org.jetbrains.kotlin.android") version "2.0.20" apply false
    id("com.chaquo.python") version "17.2.0" apply false
}
