plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "br.barsi.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "br.barsi.app"
        minSdk = 26
        targetSdk = 34
        versionCode = 3
        versionName = "0.3.0"

        // O workflow compila o nucleo Rust so para arm64-v8a
        // (cargo-ndk) e deixa o .so em src/main/jniLibs/arm64-v8a/.
        ndk {
            abiFilters += "arm64-v8a"
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

// Sem dependencias de terceiros: so o Android SDK e o nucleo Rust.
// A tela e a propria interface web do servidor num WebView em tela
// cheia (mesma aparencia e funcionamento do navegador/PWA).
dependencies {
}
