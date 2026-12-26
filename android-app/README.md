# App Android mínimo (Rust + Kotlin)

Prova de conceito da etapa 3 do desenho do app em Rust: uma tela só,
mostrando o resultado do motor de alocação Rust (`native/rust`, crate
`barsi-core`) rodando no aparelho via ponte JNI manual
(`MotorRust.kt` ↔ `native/rust/src/jni_android.rs`), sobre dados de
exemplo embutidos e marcados como exemplo.

Sem rede, sem login e sem dados reais nesta etapa. O servidor (TV Box)
continua sendo a fonte da verdade; quando o snapshot real entrar, o app
consome o mesmo contrato do PWA offline (`GET /api/sync/snapshot` e
`POST /api/sync/eventos`).

## Build

O build é no GitHub Actions (`.github/workflows/android-rust.yml`):
testa a crate Rust, compila o núcleo para `arm64-v8a` com cargo-ndk
para `app/src/main/jniLibs/`, builda o APK (debug sem secrets de
assinatura; release assinado se os secrets da keystore existirem) e
publica como artifact, mantendo só os 2 mais recentes.

Para buildar localmente (com Android SDK/NDK instalados): compilar o
núcleo com cargo-ndk para `app/src/main/jniLibs` e rodar
`./gradlew assembleDebug`.
