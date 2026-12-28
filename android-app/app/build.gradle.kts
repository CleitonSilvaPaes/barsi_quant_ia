import java.util.Base64

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "br.barsi.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "br.barsi.app"
        minSdk = 26
        targetSdk = 34
        // versionCode cresce a cada run do workflow, para o Android
        // aceitar cada build novo como atualizacao do anterior.
        versionCode = (System.getenv("GITHUB_RUN_NUMBER")?.toIntOrNull() ?: 0) + 100
        versionName = "0.5.0"

        // Identidade deste build para o atualizador: commit e hora da
        // compilacao. A tag da release termina com o sha curto, entao
        // o app sabe se a release mais recente e ele mesmo ou um build
        // novo, sem depender de versionName.
        buildConfigField(
            "String", "BUILD_SHA",
            "\"" + (System.getenv("GITHUB_SHA") ?: "local") + "\""
        )
        buildConfigField(
            "long", "BUILD_TIME_MS", System.currentTimeMillis().toString() + "L"
        )
        // Repositorio das releases, vindo do ambiente do workflow
        // (GITHUB_REPOSITORY): nenhum nome pessoal vai no codigo.
        buildConfigField(
            "String", "RELEASES_REPO",
            "\"" + (System.getenv("GITHUB_REPOSITORY") ?: "") + "\""
        )

        // O workflow compila o nucleo Rust so para arm64-v8a
        // (cargo-ndk) e deixa o .so em src/main/jniLibs/arm64-v8a/.
        ndk {
            abiFilters += "arm64-v8a"
        }
    }

    buildFeatures {
        buildConfig = true
    }

    // Tamanho do APK (medido em docs/estudo-tamanho-partida-app.md):
    // sem isto, o AGP guarda as libs nativas (.so) sem compressao no
    // APK para carregar direto do arquivo: 14,2 MB dos 29,7 MB do
    // APK sao .so crus, que comprimem para ~4,8 MB. Com o packaging
    // legado, o Android extrai as libs na instalacao (custa ~9 MB a
    // mais de disco no aparelho e uma extracao na instalacao) e o
    // download/atualizacao cai ~31%. Partida nao muda: depois de
    // instalado, a lib carrega do disco do mesmo jeito.
    packaging {
        jniLibs {
            useLegacyPackaging = true
        }
    }

    // Assinatura de release: a keystore e do investidor e nunca vai
    // ao repositorio. O workflow decodifica o secret
    // ANDROID_KEYSTORE_BASE64 para android-app/release.jks e passa as
    // senhas/alias por variaveis de ambiente. Com keystore presente,
    // assembleRelease sai assinado com a chave dele; sem ela, o
    // workflow builda debug (chave generica) e este bloco nao entra.
    val keystoreRelease = file("../release.jks")

    // Chave de TESTE fixa, versionada de proposito em base64
    // (android-app/teste-fixo.p12.b64, senha publica "android"):
    // nao e segredo nem chave de release. Sem ela, cada build no
    // CI assinava o debug com uma chave descartavel nova do runner
    // e o Android recusava instalar a versao nova por cima da
    // anterior ("conflito com um pacote ja existente"). Com a
    // chave fixa, todo build de teste sai com a mesma assinatura
    // e o atualizador instala por cima. A keystore de release do
    // investidor, quando os secrets existirem, tem precedencia.
    val keystoreTesteB64 = file("../teste-fixo.p12.b64")
    val keystoreTeste = file("../teste-fixo.p12")
    if (!keystoreRelease.exists() && keystoreTesteB64.exists()) {
        keystoreTeste.writeBytes(
            Base64.getMimeDecoder()
                .decode(keystoreTesteB64.readText())
        )
    }

    signingConfigs {
        create("teste") {
            if (keystoreTeste.exists()) {
                storeFile = keystoreTeste
                storePassword = "android"
                keyAlias = "barsi-teste"
                keyPassword = "android"
                storeType = "PKCS12"
            }
        }
        create("release") {
            if (keystoreRelease.exists()) {
                storeFile = keystoreRelease
                storePassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("ANDROID_KEY_ALIAS")
                keyPassword = System.getenv("ANDROID_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        debug {
            if (keystoreTeste.exists()) {
                signingConfig = signingConfigs.getByName("teste")
            }
        }
        release {
            isMinifyEnabled = false
            signingConfig = if (keystoreRelease.exists()) {
                signingConfigs.getByName("release")
            } else {
                // Fallback declarado: sem keystore de release, assina
                // com a chave de teste fixa para continuar instalavel
                // e atualizavel por cima. O workflow so chama
                // assembleRelease quando o secret existe; sem secret
                // ele chama assembleDebug, tambem na chave de teste.
                signingConfigs.getByName("teste")
            }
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

// Backend Python lite embutido (Chaquopy): o mesmo codigo do servidor
// serve a mesma interface web em 127.0.0.1 quando a TV Box esta fora.
// Perfil lite declarado: sem pandas/numpy/sklearn/yfinance/boto3/
// gspread/openpyxl/Pillow/pypdf/diskcache/typer no APK; essas rotas
// degradam com erro claro no celular e rodam na TV Box (primario).
// O codigo-fonte e o proprio barsi_quant_ia/src do repositorio
// (templates e estaticos viajam como data files do Chaquopy).
chaquopy {
    defaultConfig {
        version = "3.12"
        pip {
            // pydantic-core (Rust) nao tem wheel Android no indice do
            // Chaquopy nem no PyPI; o indice do Flet publica a wheel
            // android_24_arm64_v8a. Versao fixada para casar com ela.
            options("--extra-index-url", "https://pypi.flet.dev/")
            install("pydantic==2.11.7")
            install("fastapi>=0.111.0")
            install("uvicorn>=0.30.0")
            install("pydantic-settings>=2.2.0")
            install("structlog>=24.1.0")
            install("httpx>=0.27.0")
            install("tenacity>=8.3.0")
            install("python-multipart>=0.0.9")
            install("websockets>=12.0")
        }
    }
    sourceSets {
        getByName("main") {
            srcDir("../../barsi_quant_ia/src")
        }
    }
}

dependencies {
}
