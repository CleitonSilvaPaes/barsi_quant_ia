# Tamanho e partida do app — medido (item 5.4 do roadmap)

Data: 2026-12-28. APK medido: release `apk-202612281212-0e9cc64`,
29.701.620 bytes (29,7 MB), baixado da release oficial e aberto como
zip. Nenhum numero abaixo e estimativa de documentacao: composicao
saiu do arquivo real; partida saiu de subprocesso so com as
dependencias lite do APK (mesmas versoes), fora do aparelho.

## Composicao do APK (29,7 MB)

| Parte | No APK | % |
|---|---|---|
| `assets/chaquopy/` (Python embutido) | 14,69 MB | 49,5% |
| `lib/arm64-v8a/` (.so nativos, sem compressao) | 14,17 MB | 47,7% |
| `classes.dex` (Kotlin do app) | 0,64 MB | 2,2% |
| Recursos Android, assinatura, resto | 0,02 MB | 0,1% |

Dentro do Chaquopy:

- `requirements-common.imy` 5,52 MB — dependencias lite:
  pydantic-core 1,89 MB, pydantic 0,78, websockets 0,36, anyio 0,31,
  fastapi 0,29, click 0,22, starlette 0,18, uvicorn 0,17,
  pydantic-settings 0,15, httpcore 0,15, httpx 0,14, certifi 0,13,
  structlog 0,11, opentelemetry-api 0,10 (dependencia atual do
  fastapi/starlette), resto < 0,07 MB cada.
- `stdlib-common.imy` 4,33 MB + `stdlib-arm64-v8a.imy` 1,50 MB —
  biblioteca padrao do Python 3.12 inteira (o Chaquopy nao oferece
  recorte de stdlib; asyncio/encodings/email/multiprocessing/xml
  sao os maiores, todos alcancaveis por import transitivo).
- `app.imy` 0,90 MB — o codigo do servidor: api 317 KiB, services
  163, adapters 121, domain 116, training 61, `__main__` 42,
  mobile_lite 13, resto pequeno. Templates/JS/CSS inclusos.
- `bootstrap.imy` 0,60 MB + bootstrap-native 0,90 MB + cacert.pem
  0,13 MB — infraestrutura do proprio Chaquopy.

Libs nativas (todas guardadas **sem compressao** no APK, metodo
Stored — padrao do AGP para carregar direto do arquivo):

- `libpython3.12.so` 6,70 MB, `libcrypto_python.so` 4,54,
  `libsqlite3_python.so` 1,22, `libssl_python.so` 0,96,
  `libbarsi_core.so` (Rust) 0,57, `libchaquopy_java.so` 0,16.

## O que foi aparado

1. **Compressao das libs nativas** (`useLegacyPackaging = true` no
   `build.gradle.kts`): as mesmas .so em deflate somam 4,84 MB em
   vez de 14,17 MB — economia estimada de 9,33 MB. Resultado real
   na release `apk-202612282104-a3ea3f3`, baixada e medida:
   19.236.308 bytes (19,2 MB), -10.465.312 bytes (-35,2%) contra
   os 29.701.620 anteriores; libs nativas 14,17 -> 4,83 MB no APK
   (metodo Deflate, `extractNativeLibs=true` no manifesto) e o
   .so Rust 572.904 -> 397.720 bytes crus com o strip. Mesmo
   certificado de release do APK anterior, versionCode maior:
   atualiza por cima. Custo declarado: o Android extrai as libs na
   instalacao, entao o app instalado ocupa ~9 MB a mais de disco no
   aparelho e a instalacao extrai uma vez. Partida nao muda depois
   de instalado. E opcao padrao do AGP, nao contorno.
2. **Strip do nucleo Rust** (`strip = true` no profile release):
   .so do host 528 -> 417 KB (-21%) medido; no APK o ganho e menor
   depois da compressao, mas vale tambem para o nucleo da TV Box.
3. **Poll de partida local 500 -> 100 ms** (mesmo limite de 90 s):
   o servidor local ja no ar esperava em media 250 ms so para o app
   perceber; agora espera em media 50 ms.

## O que nao foi aparado, e por que

- **R8/minify do dex** (`isMinifyEnabled = false` hoje): teto de
  ganho ~0,3-0,4 MB (1%), com risco real sem aparelho para provar —
  Chaquopy acessa classes Java por reflexao/JNI, a ponte
  `BarsiMotor` e `@JavascriptInterface` e o `MotorRust` e JNI por
  nome. Ganho pequeno, risco de quebra silenciosa: nao aparar.
- **Stdlib do Python** (5,83 MB): o Chaquopy nao tem recorte
  suportado; remover modulo na mao quebra import transitivo
  (asyncio/email/xml entram por fastapi/httpx). Nao aparar.
- **`training/` e `__main__`** no `app.imy` (61 + 42 KiB, 0,35%):
  `services/cotahist.py` importa `training.treino_dss` de forma
  tardia; excluir troca 100 KiB por erro numa rota local. Nao vale.
- **websockets** (0,36 MB): e o protocolo do `/ws/live` via
  uvicorn; cockpit local usa. **certifi + cacert.pem** (0,13 +
  0,13 MB): httpx verifica TLS pelo certifi e o ssl do Chaquopy
  pelo cacert; tirar um quebra coleta/Telegram no lite.
  **opentelemetry-api** (0,10 MB): dependencia declarada das
  versoes atuais de fastapi/starlette; pinar versao antiga para
  economizar 0,10 MB e downgrade sem ganho. Nao aparar.
- **pydantic-core** (1,89 MB) e **libcrypto/libssl** (5,51 MB):
  sao o FastAPI e o TLS; sem eles nao ha servidor local.

Conclusao: o APK e ~97% Python+TLS+SQLite embutidos, que sao o
preco ja decidido da interface inteira offline. O unico desperdicio
grande era guardar .so sem compressao; o resto e custo do desenho,
nao gordura.

## Partida do servidor local (fora do aparelho)

Medido em subprocesso frio, so com as dependencias lite, banco
local com snapshot materializado, 3 rodadas nesta maquina (x86,
cache de disco quente — **nao** e o aparelho):

- import de `barsi.mobile_lite`: 9-17 ms;
- `criar_app_local` (stubs + import do app FastAPI inteiro):
  0,58-0,72 s; importtime mostra fastapi ~260 ms dos ~535 ms de
  `barsi.api.http` — o framework domina, nao o codigo do projeto;
- primeiras respostas: `/health` ~30 ms, `/` 13-14 ms,
  `/api/sync/snapshot` 28-33 ms, `/extratos` 8-9 ms,
  `/trader-sim` 9-10 ms.

Desenho ja economico: com a TV Box no ar o Python **nem sobe**
(`decidirOrigem` so chama `subirServidorLocal` se o primario nao
responder), entao a abertura normal nao paga o Chaquopy. Com a
caixa fora, soma-se o timeout de saude do primario (ate 2,5 s) +
partida do Python no aparelho + o poll (agora 100 ms).

O que so o aparelho prova: tempo de `Python.start` na primeira vez
(extracao dos assets do Chaquopy), partida fria em ARM com o app
fora da memoria, instalacao por cima com as libs extraidas e o
cockpit local sobre a replica depois da atualizacao. Conferencia
do investidor: atualizar pelo app, abrir com a caixa ligada
(primario), desligar a caixa, reabrir e ver o selo de servidor
local com os mesmos numeros, sem zeros.

## Guarda

`test_paginas_locais_do_lite_respondem` serve home, snapshot,
extratos (pagina e API) e simulador (pagina e curso) pelo perfil
lite em subprocesso: aparar de novo sem quebrar pagina local tem
que passar por ele.
