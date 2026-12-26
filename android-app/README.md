# App Android (Rust + Kotlin)

O app é a **mesma interface web** do servidor, em tela cheia num
WebView: mesmas páginas, mesmo visual e mesmo funcionamento do
navegador (login com autenticador, cockpit, aportes, quant, alertas,
upload de OFX). Não há tela nativa paralela.

Offline igual ao PWA: o service worker do servidor
(`/service-worker.js`) roda dentro do WebView, guarda páginas/assets
em cache e o snapshot em IndexedDB, mostra o selo de idade
online/offline e mantém a fila de lançamentos que sobe via
`POST /api/sync/eventos` (idempotente no primário) quando a TV Box
volta. A primeira abertura precisa ser com a caixa ligada, para
guardar a cópia offline; depois o app abre do cache com ela
desligada.

O motor de alocação Rust (`native/rust`, crate `barsi-core`) continua
no aparelho, exposto à página pela ponte JavaScript `BarsiMotor`
(`MotorRust.kt` ↔ `native/rust/src/jni_android.rs`) para cálculo
local sobre o snapshot. Só páginas do próprio servidor carregam
dentro do app; link externo abre no navegador.

O endereço do servidor é digitado uma vez (botão ⚙ discreto no canto
para trocar) e fica guardado só no aparelho, na mesma chave das
versões anteriores. Nenhum host, senha ou token vai embutido no APK
nem neste repositório; login e sessão são os do próprio web, com
cookies persistentes entre aberturas. Sem dependências de terceiros:
só Android SDK, biblioteca padrão do Kotlin/Java e o núcleo Rust.

## Build

O build é no GitHub Actions (`.github/workflows/android-rust.yml`):
testa a crate Rust, compila o núcleo para `arm64-v8a` com cargo-ndk
para `app/src/main/jniLibs/`, builda o APK (debug sem secrets de
assinatura; release assinado se os secrets da keystore existirem) e
publica na página de Releases, mantendo só as 2 mais recentes.

Para buildar localmente (com Android SDK/NDK instalados): compilar o
núcleo com cargo-ndk para `app/src/main/jniLibs` e rodar
`./gradlew assembleDebug`.
