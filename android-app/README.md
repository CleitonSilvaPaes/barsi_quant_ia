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

## Assinatura de release (keystore do investidor)

Sem secrets, o APK sai debug, assinado com chave genérica, e o
Android avisa que o app pode ser malicioso a cada instalação. Com a
keystore própria cadastrada nos secrets, o workflow builda
`assembleRelease` assinado com a chave do investidor e o aviso some
na atualização por cima (a confirmação do instalador continua).

A chave é do investidor: não passa por chat, não vai ao repositório.
Roteiro, um passo por vez:

1. Gerar a keystore no computador dele (precisa do JDK/keytool),
   validade longa e alias fixo:

   ```
   keytool -genkeypair -v -keystore barsi-release.jks -alias barsi -keyalg RSA -keysize 2048 -validity 10000
   ```

   Ele define a senha da keystore e a senha da chave quando o
   comando pedir (podem ser a mesma) e responde o nome/organização
   como quiser.
2. Guardar o arquivo `barsi-release.jks` e as senhas em lugar
   seguro (gerenciador de senhas/cofre). Perder a keystore ou as
   senhas impede atualizar o app por cima: só desinstalando e
   instalando de novo, perdendo os dados locais do app.
3. Converter a keystore para base64 num arquivo de texto, sem
   colar o conteúdo em chat nenhum:

   ```
   base64 -w0 barsi-release.jks > barsi-release.b64
   ```

   No Windows (PowerShell):
   `[Convert]::ToBase64String([IO.File]::ReadAllBytes("barsi-release.jks")) | Set-Content barsi-release.b64`
4. No GitHub, no repositório: Settings → Secrets and variables →
   Actions → New repository secret, cadastrar os 4 secrets:
   `ANDROID_KEYSTORE_BASE64` (conteúdo do arquivo .b64),
   `ANDROID_KEYSTORE_PASSWORD` (senha da keystore),
   `ANDROID_KEY_ALIAS` (`barsi`) e `ANDROID_KEY_PASSWORD`
   (senha da chave).
5. Apagar o arquivo .b64 depois de cadastrar. No próximo build, o
   workflow detecta o secret, decodifica a keystore e publica o APK
   release assinado; o atualizador do app funciona igual.

Atenção na troca de assinatura: o primeiro APK assinado com a chave
nova não instala por cima do debug atual (assinaturas diferentes).
É preciso desinstalar o app uma vez e instalar o assinado; depois
disso, as atualizações são por cima, pelo atualizador.
