# App Android (Rust + Kotlin + Python lite embutido)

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
cookies persistentes entre aberturas. Nenhum host ou segredo vai no APK.

## Servidor local embutido (Chaquopy, interface inteira)

Na abertura o app procura a TV Box: se ela responde, a interface é a
do primário, o snapshot desce para o aparelho e a fila offline sobe
(idempotente por UUID). Se não responde, o backend Python lite
embutido via Chaquopy (`barsi/mobile_lite.py`, mesmo código do
servidor) sobe em `127.0.0.1` e serve a mesma interface a partir do
snapshot materializado no banco local, com selo de origem na tela.

O celular nunca vira primário: coleta, scan das 9h, treino de ML e
escrita autoritativa seguem na TV Box. Offline, escrita nova só pelo
lançamento rápido, que entra na fila e sincroniza no retorno;
simulador e curso rodam locais no banco isolado. Perfil lite sem
pandas/numpy/sklearn/yfinance/boto3/gspread/openpyxl/Pillow/pypdf/
diskcache/typer: essas rotas degradam com erro declarado no celular.
O servidor local escuta só loopback e exige token gerado no aparelho.
O `pydantic-core` (extensão Rust) não tem wheel Android no índice do
Chaquopy; o build usa o índice do Flet (`pypi.flet.dev`) com
`pydantic==2.11.7` fixado para casar com a wheel publicada.

## Build

O build é no GitHub Actions (`.github/workflows/android-rust.yml`):
testa a crate Rust, compila o núcleo para `arm64-v8a` com cargo-ndk
para `app/src/main/jniLibs/`, builda o APK (debug sem secrets de
assinatura; release assinado se os secrets da keystore existirem) e
publica na página de Releases, mantendo só as 2 mais recentes.

Para buildar localmente (com Android SDK/NDK instalados): compilar o
núcleo com cargo-ndk para `app/src/main/jniLibs` e rodar
`./gradlew assembleDebug`.

## Chave de teste fixa (build sem secrets)

Sem os secrets de release, o APK de teste é assinado com uma chave
de **teste fixa**, versionada de propósito neste repositório em
`teste-fixo.p12.b64` (senha pública `android`, alias `barsi-teste`).
Não é segredo nem chave de release: qualquer pessoa pode assinar
com ela, e é por isso que ela só serve para teste pessoal.

Ela existe porque, sem chave fixa, cada build no CI assinava o
debug com uma chave descartável nova do runner, e o Android
recusava instalar a versão nova por cima da anterior ("conflito
com um pacote já existente"), além do aviso do Play Protect a
cada instalação. Com a mesma assinatura em todo build, o
atualizador do app instala por cima.

Na primeira troca para a chave fixa é preciso **desinstalar o app
atual uma vez** e instalar a versão nova (a assinatura muda);
depois disso, as atualizações são por cima, pelo atualizador. O
aviso do Play Protect pode continuar aparecendo por ser instalação
fora da loja, mas o conflito de pacote some.

## Assinatura de release (keystore do investidor)

Os secrets de assinatura foram cadastrados em 2026-12-27 e a
assinatura de release está ativa: os builds do workflow saem
assinados com a chave do investidor, com precedência sobre a chave
de teste fixa. Na primeira troca da versão de teste para a assinada
é preciso desinstalar o app uma vez e instalar a assinada; depois
disso, as atualizações são por cima, pelo atualizador.

Com a keystore própria cadastrada nos secrets, o workflow builda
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
