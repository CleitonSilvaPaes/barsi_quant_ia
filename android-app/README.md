# App Android (Rust + Kotlin)

Réplica de leitura do primário (TV Box), etapa 3 do desenho do app em
Rust: baixa `GET /api/sync/snapshot`, guarda o snapshot no aparelho e
mostra posições, proventos, alertas e alocação com selo de idade
online/offline; sem servidor, abre do snapshot guardado. Lançamentos
entram numa fila com UUID e sobem via `POST /api/sync/eventos`
(idempotente no primário) quando a caixa volta. O motor de alocação
local é o Rust (`native/rust`, crate `barsi-core`) via ponte JNI manual
(`MotorRust.kt` ↔ `native/rust/src/jni_android.rs`), calculado sobre o
snapshot guardado.

Endereço do servidor, usuário, senha e código do autenticador são
digitados pelo investidor no app e ficam só no aparelho; a sessão
(cookie) fica cifrada com chave do Android Keystore. Nenhum host,
senha ou token vai embutido no APK nem neste repositório. Sem
dependências de terceiros: só Android SDK, biblioteca padrão do
Kotlin/Java e o núcleo Rust.

## Build

O build é no GitHub Actions (`.github/workflows/android-rust.yml`):
testa a crate Rust, compila o núcleo para `arm64-v8a` com cargo-ndk
para `app/src/main/jniLibs/`, builda o APK (debug sem secrets de
assinatura; release assinado se os secrets da keystore existirem) e
publica na página de Releases, mantendo só as 2 mais recentes.

Para buildar localmente (com Android SDK/NDK instalados): compilar o
núcleo com cargo-ndk para `app/src/main/jniLibs` e rodar
`./gradlew assembleDebug`.
