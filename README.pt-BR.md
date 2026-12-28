# T3 Agent Bridge

[English](README.md) | **Português (Brasil)**

Uma ponte independente escrita em [Blood](https://github.com/anomalyco/blood) 0.0.23 que liga o **T3 Code** a agentes e canais externos. Ela observa as threads do T3 pelos streams de eventos MCP, envia avisos por webhook quando uma thread precisa de aprovação, termina, falha ou é cancelada, e recebe a decisão de volta por uma pasta de comandos local ou por um inbox HTTP, encaminhando-a ao T3 pelo WebSocket interno.

> Vai configurar tudo com um agente de código? Aponte-o para [`AGENT_SETUP_PROMPT.md`](AGENT_SETUP_PROMPT.md).

> **Terminologia — "mailbox"**: neste projeto, `mailbox` é uma **pasta de comandos local**, sem nenhuma relação com e-mail. É um diretório na máquina local onde processos locais confiáveis deixam arquivos JSON de comando e leem arquivos JSON de resultado. A chave de configuração e o adaptador se chamam `mailbox`.

## O que faz e para quem é

O T3 Agent Bridge serve para quem roda o T3 Code localmente e quer:

- ser avisado fora do T3 quando uma thread termina, falha, é cancelada, espera aprovação ou espera uma resposta;
- aprovar ou negar chamadas de ferramenta, ou responder perguntas, por outro canal (bot, automação de celular, script, processo de controle local);
- manter um registro local durável de avisos, pedidos pendentes e respostas;
- acionar um pequeno conjunto permitido de ações da CLI do T3 a partir dos mesmos canais.

Ele **não** é um plugin do T3 Code e não lê o banco interno do T3. É um processo separado, com estado SQLite próprio (`ponte.sqlite`), trava própria e pasta de segredos própria.

## Funcionalidades

- **Eventos do T3 via MCP**: escuta os três streams de eventos MCP (`thread.run_settled`, `thread.needs_input`, `thread.input_resolved`) com um token somente leitura de escopo `orchestration:read`, além de reconciliação periódica com chamadas MCP de listagem/leitura de threads.
- **Seis tipos de aviso**: `run.completed`, `run.failed`, `run.cancelled`, `request.opened`, `request.resolved`, `bridge.alert` (conectividade ponte/T3, token recusado, escopo insuficiente, protocolo incompatível, recuperação).
- **Níveis por canal**: `all`, `important` (padrão), `requests`. `bridge.alert` é entregue em todos os níveis.
- **Saída webhook**: um adaptador webhook com três formatos de corpo (`canonical`, `muse`, `max`) e dois modos de autenticação (`bearer`, `standard-webhooks`).
- **Outbox durável**: uma fila FIFO por canal, workers independentes, retentativas com backoff exponencial de 1 s até 60 s, pausa por canal em falhas não recuperáveis e limpeza de 30 dias.
- **Dois adaptadores de entrada**:
  - `mailbox` — pasta de comandos local com lista de permissões estrita, duas filas de execução, registros duráveis de pedido/resposta e hashes de auditoria;
  - `http_inbox` — consulta paginada por cursor/âncora a um endpoint HTTPS de inbox que devolve `{count, messages}` e aceita linhas `t3.answer` (`approve`/`deny`) com `ref`/`code` de uso único e TOTP opcional.
- **Autenticador TOTP por canal** (opcional, ligado por padrão): RFC 6238, HMAC-SHA1, 6 dígitos, passo de 30 s, janela de ±1 passo, códigos de uso único, `ref`/`code` de uso único, bloqueio após falhas.
- **Árbitro**: exatamente um canal vence cada pedido; duplicatas, disputas perdidas, decisões externas no T3, pedidos expirados/cancelados e falhas de transporte são tratados de forma determinística e idempotente.
- **Estado apenas local**: `ponte.sqlite` guarda fatos, linhas de outbox, pedidos, respostas, refs, tokens, cursores e estado TOTP. Os tokens ficam no banco, nunca na pasta de segredos e nunca são impressos.
- **Arquivos protegidos**: checagem de dono/modo/ACL no POSIX e de DACL protegida no Windows, com recusa de symlinks/hardlinks/junctions; raiz e arquivos criados de forma privada pelos instaladores e pela ponte.
- **Instância única**: uma trava exclusiva (`<root>/.lock`) serializa o daemon e todos os comandos da CLI.
- **Utilitários de CLI**: login/emissão/renovação/verificação de tokens, diagnóstico (`start`, `hold`), observação passiva (`observe`) e relatório JSON somente leitura (`report`).
- **Funciona em macOS (pacote de build arm64), Linux (pacotes de build x86_64/arm64) e Windows (x86_64, build no Git Bash; instalador PowerShell)**. Os scripts de instalação existem para macOS e Windows; Linux não tem script de instalação.

## Arquitetura

```mermaid
flowchart LR
  subgraph T3["T3 Code (local)"]
    MCP["MCP /mcp + OAuth<br/>token de leitura: orchestration:read"]
    WS["WebSocket interno<br/>/ws?orchestrationProtocol=2"]
  end

  subgraph Bridge["Processo da ponte (ponte run)"]
    EV["Streams de eventos + reconciliador"]
    DB[("ponte.sqlite<br/>facts, outbox, requests,<br/>refs, tokens, cursors, TOTP")]
    OB["Outbox por canal<br/>FIFO + retentativas"]
    MB["Tarefa de mailbox por canal<br/>pasta de comandos local"]
    HI["Poller http_inbox por canal"]
    AR["Árbitro<br/>claim / vencedor / idempotência"]
  end

  WEB["Receptor de webhook"]
  LOCAL["Processos locais<br/>(arquivos da mailbox)"]
  INBOX["Endpoint HTTPS de inbox<br/>{count, messages}"]

  MCP -- "streams de eventos + t3_thread_list/read<br/>(cursores, reconciliação)" --> EV
  EV --> DB
  DB --> OB
  OB -- "POST webhook<br/>bearer ou standard-webhooks" --> WEB
  LOCAL -- "inbox/ID.json" --> MB
  MB -- "outbox/ID.json + auditoria em done/" --> LOCAL
  MB --> AR
  HI -- "GET ?since=N<br/>Bearer ID.input" --> INBOX
  INBOX -- "linhas t3.answer" --> HI
  HI --> AR
  AR -- "claim, finish, refs, estado TOTP" --> DB
  AR -- "orchestration.dispatchCommand<br/>runtime-request.respond" --> WS
  CB["Comandos da allowlist<br/>hellt3r / hellt3a / hellt3w"] --> MB
  MB -- "orchestrate/pending/answer,<br/>issue/renew, escritas pela CLI t3" --> WS
  MB -- "CLI do T3 (binário nativo)" --> CLI["paths.t3_cli"]
```

Pontos-chave:

- **O T3 Code é observado via MCP**, não pelo banco dele. A ponte abre três streams de eventos e guarda o cursor de cada um em `ponte.sqlite`. Um reconciliador periódico (a cada `intervals.reconcile_s`, padrão 60 s) chama `t3_thread_list`/`t3_thread_read` via MCP para cobrir buracos, gravar uma linha de base, fechar pedidos resolvidos fora da ponte e perceber execuções recentes não noticiadas.
- **Todo o estado da ponte é local**, em `<root>/ponte.sqlite`: fatos, filas de outbox por canal, pedidos, respostas, refs de uso único, tokens, cursores e estado TOTP. O banco interno do T3 nunca é aberto.
- **O árbitro decide o vencedor** de cada pedido e envia a decisão ao T3 pelo WebSocket interno (handshake `/ws?orchestrationProtocol=2`) e pela única chamada de escrita `orchestration.dispatchCommand` com tipo `runtime-request.respond` (decisões de aprovação `accept`/`decline`, ou respostas de pergunta).
- **O outbox** entrega os payloads de aviso aos webhooks. Retenta falhas transitórias e pausa canais em falhas de configuração/permanentes. Um canal pode não ter saída (aí só guarda eventos, mas veja a ressalva do `http_inbox` em [Limitações conhecidas](#limitações-conhecidas)).
- **Entradas**: cada canal ligado pode ter um adaptador de entrada. `mailbox` é uma pasta de comandos local; `http_inbox` consulta um inbox externo por HTTPS com token bearer. As duas alimentam o mesmo árbitro.
- **Um processo**: `ponte run <root>` roda os streams de eventos, o reconciliador, o outbox, uma tarefa de mailbox por canal com mailbox, um poller de inbox por canal `http_inbox`, a recuperação de pedidos e a limpeza. Uma parada limpa (SIGTERM/SIGINT, CTRL_BREAK no Windows) fecha o banco, solta a trava e imprime `SHUTDOWN_OK`.

## Requisitos

- **Sistema / plataforma**
  - macOS arm64 (pacote Blood fixado em `ponte/preparar-unix.sh`);
  - Linux x86_64 ou arm64 (mesmo script de preparação; não há script de instalação, rode `ponte run` sob seu supervisor);
  - Windows x86_64 com **Git Bash** (pacote fixado em `ponte/preparar-windows.sh`) e PowerShell para o instalador.
- **Ferramentas de build**: `bash`, `git`, `curl`, `tar` (a preparação no Windows usa `C:/Windows/System32/tar.exe`), `sha256sum` ou `shasum`. Os scripts de preparação baixam o Blood 0.0.23 das releases do GitHub, conferem o SHA-256, clonam o commit fixado do código do Blood (`f3fc22cb0beab5bef698feaf274a7d472deb61af`) e mantêm tudo em pastas ignoradas (`ponte/toolchain*`, `ponte/blood-repo`) — o Blood é baixado, não vem incluído neste repositório.
- **Dependência de execução para webhooks e `http_inbox`**: `curl` no caminho usado pela ponte: `/usr/bin/curl` no macOS/Linux ou `C:/Windows/System32/curl.exe` no Windows. A ponte o invoca sem shell, com `--noproxy *`, sem seguir redirecionamentos, com ambiente mínimo; cabeçalhos (segredos) vão pelo stdin em `--config -`.
- **T3 Code** instalado e rodando localmente, acessível apenas por loopback:
  - `t3.address` deve ser `http://127.0.0.1:<porta>` ou `http://localhost:<porta>` (HTTP simples, porta explícita, sem userinfo/caminho/consulta/fragmento; `/` final opcional).
  - endpoint MCP `/mcp` com descoberta OAuth/PKCE e a extensão de eventos (protocolo `2026-07-28` neste build);
  - WebSocket interno `/ws?orchestrationProtocol=2`;
  - CLI local do T3 para `issue-operate`/`renew-operate` e para os comandos da mailbox `hellt3a.py issue-token|renew` e `hellt3w.py ...`. `paths.t3_cli` precisa ser um caminho absoluto. No Windows precisa ser um executável nativo `.exe` ou `.com`; `.cmd`/`.bat` são recusados (veja [Limitações conhecidas](#limitações-conhecidas)).
- **Para rodar os testes apenas** (não para rodar o binário de produção): Python 3, e T3 Code para as suítes com T3 isolado (`token`, `mcp`, `app`, partes de `status`, `events`, `ws_t3`, `arbiter`).

## Instalação

Todos os exemplos usam placeholders. Troque `<ROOT>`, `<HOME>`, `<T3_HOME>`, `<T3_PORT>`, `<CHANNEL_ID>`, `<INSTALLATION_NAME>` e os domínios de exemplo pelos seus valores. Nunca coloque tokens reais ou caminhos pessoais em um fork público.

### 1. Clonar e compilar

Clone o repositório público:

```sh
git clone https://github.com/Heldinhow/t3-agent-bridge.git
cd t3-agent-bridge
```

**macOS** (não precisa de Git Bash):

```sh
bash ponte/preparar-unix.sh
cd ponte/bridge
. ../env.sh
blood pkg lock
blood check
blood build --release app.main -o app/ponte
cd ../..
```

**Windows** (Git Bash):

```sh
bash ponte/preparar-windows.sh
cd ponte/bridge
. ../env-win.sh
blood pkg lock
blood check
blood build --release app.main -o app/ponte.exe
cd ../..
```

`ponte/env.sh` e `ponte/env-win.sh` colocam o toolchain local do Blood na frente do `PATH`, ativam o modo offline/local de pacotes e apontam o repositório oficial de pacotes para `ponte/blood-repo`. O cache de pacotes fica fora do repositório (em `$XDG_CACHE_HOME` ou `%LOCALAPPDATA%`).

**Linux**: use os passos de build do macOS com `ponte/preparar-unix.sh` e `ponte/env.sh`; não há script de instalação. Crie uma pasta raiz privada por conta própria (`0700`), coloque um `config.json` privado (`0600`) nela, rode `create`, emita os tokens com o daemon parado e depois rode `ponte run <root>` no seu supervisor.

### 2. Criar e editar a configuração

A configuração de exemplo é [`ponte/instalacao/config.example.json`](ponte/instalacao/config.example.json). Ela traz três canais de exemplo (`muse` com entrada mailbox, `max` com `http_inbox` e um canal desligado) e URLs de exemplo. Copie e edite para a sua máquina:

```sh
cp ponte/instalacao/config.example.json ponte/instalacao/config.json
chmod 600 ponte/instalacao/config.json
```

O que você precisa trocar antes de instalar:

- `t3.address` — o endereço/porta real de loopback do seu servidor T3 Code. O exemplo usa `http://127.0.0.1:4891`; ajuste para a porta em que o seu T3 escuta.
- `paths.t3_cli` — caminho absoluto do executável da CLI do T3. No macOS costuma ser o shim `t3` da CLI do app T3 dentro do T3 home (`$T3CODE_HOME/bin/t3`, padrão `~/.t3/bin/t3`); no Linux use o caminho do binário `t3`. No Windows precisa ser um `.exe` ou `.com` nativo (não o `t3.cmd` do app desktop; veja [Limitações conhecidas](#limitações-conhecidas)).
- Os caminhos de mailbox em `input.path` precisam ser absolutos para o sistema alvo (`/...` no POSIX; `C:/...` ou `C:\...` no Windows). O exemplo traz um caminho de placeholder estilo Linux que não é gravável no macOS/Windows como está; aponte para uma pasta dentro de `<ROOT>` ou outra pasta absoluta privada.
- URLs de webhook (`output.url`) precisam ser HTTPS com host válido, ou HTTP simples apenas em loopback (`127.0.0.1` / `[::1]`). `http_inbox.url` precisa ser HTTPS.
- IDs de canal e `installation.name` precisam ser minúsculos (`[a-z0-9]` no início, `[a-z0-9-]` para nome de instalação; `[a-z0-9_-]` para ID de canal).
- Mantenha `config.json` privado: modo POSIX sem bits de grupo/outros (`0600`), ou DACL do Windows restrita ao usuário atual, SYSTEM e Administrators. A ponte recusa permissões frouxas, symlinks/hardlinks e chaves desconhecidas ou com cara de segredo.

A referência completa dos campos está abaixo em [Referência de configuração](#referência-de-configuração).

### 3. Instalação no macOS e primeira configuração

O instalador do macOS cria `~/Library/Application Support/ponte-blood` (ou `$PONTE_BLOOD_DATA`), copia o binário e a configuração (sem sobrescrever um `config.json` existente), cria `bin/`, `secrets/` e `mailbox/`, gera `~/Library/LaunchAgents/com.ponte.blood.plist` e o carrega com `launchctl bootstrap`.

```sh
cd ponte/instalacao
./instalar-mac.sh ../bridge/app/ponte ./config.json
cd ../..
```

> **A ordem importa.** O instalador carrega o LaunchAgent imediatamente (`RunAtLoad` + `KeepAlive`), antes de existirem banco e tokens. Ele também **não** roda `ponte create` (o instalador do Windows roda). Todo comando da ponte adquire a trava de instância, e o daemon a mantém enquanto está rodando. Portanto: pare o agente recém-carregado, conclua a configuração e carregue-o de novo.

```sh
ROOT="$HOME/Library/Application Support/ponte-blood"

# 1. Pare o LaunchAgent para nenhum daemon segurar a trava.
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true

# 2. Crie o banco (config.json já precisa estar em $ROOT).
"$ROOT/bin/ponte" create "$ROOT"

# 3. Crie os arquivos de segredo em "$ROOT/secrets" com modo 0600 e o arquivo TOTP
#    (veja "Segredos e permissões" e "Cadastro TOTP" abaixo) ANTES de subir o daemon.

# 4. Emita os dois tokens do T3 com o serviço parado.
"$ROOT/bin/ponte" login-mcp "$ROOT" --timeout-ms 300000
"$ROOT/bin/ponte" issue-operate "$ROOT" --home "$HOME" --t3-home "$HOME/.t3" --tmp "${TMPDIR:-/tmp}"

# 5. Verifique os dois tokens.
"$ROOT/bin/ponte" verify-stored "$ROOT"

# 6. Suba o LaunchAgent de novo.
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
tail -n 20 "$ROOT/ponte.log"
```

Marcadores esperados:

- `login-mcp`: imprime `AUTH_URL <url>`, espera o callback OAuth local e depois `SAVE_OK kind=mcp`.
- `issue-operate`: `SAVE_OK kind=operate`.
- `verify-stored`: `VERIFY mcp=Accepted operate=Accepted operate_ws=ok` (código de saída 0).
- log do daemon: `RUN_OK channels=<n> mailbox=<n> inbox=<n>` e linhas periódicas `RUN facts=... queued=... streams=... uptime_s=...`.

Se você editar `config.json` ou arquivos de segredo depois, pare o agente (`launchctl bootout "gui/$(id -u)/com.ponte.blood"`), faça a mudança e rode `launchctl bootstrap` de novo. Reiniciar também é necessário depois de adicionar/mudar canais ou segredos.

### 4. Instalação no Windows e primeira configuração

Rode o instalador no PowerShell, na raiz do repositório:

```powershell
powershell -ExecutionPolicy Bypass -File .\ponte\instalacao\instalar-windows.ps1 `
  -PonteExe .\ponte\bridge\app\ponte.exe `
  -Config .\ponte\instalacao\config.json
```

A raiz padrão é `%LOCALAPPDATA%\ponte-blood` (use `-Root` para mudar). O instalador:

- cria a raiz com DACL protegida (usuário atual, SYSTEM, Administrators);
- cria `bin\`, `secrets\`, `mailbox\`;
- copia o binário para `bin\ponte.exe`;
- copia `config.json` apenas se ele ainda não existir (configuração existente é preservada);
- roda `ponte.exe create <root>` (cria `ponte.sqlite`);
- registra a Tarefa Agendada `PonteBlood` para rodar no logon, com reinício em falha e saída redirecionada para `ponte.log`.

A tarefa **não** é iniciada pelo instalador; ela vai rodar no próximo logon. Conclua a primeira configuração com ela parada (se você já iniciou a tarefa ou fez logon, pare primeiro):

```powershell
$ROOT = Join-Path $env:LOCALAPPDATA "ponte-blood"
Stop-ScheduledTask -TaskName PonteBlood -ErrorAction SilentlyContinue

# Crie os arquivos de segredo em "$ROOT\secrets" antes de subir o daemon.
# Arquivos criados dentro da raiz privada instalada herdam a DACL protegida.
# Veja "Segredos e permissões" e "Cadastro TOTP".

& "$ROOT\bin\ponte.exe" login-mcp $ROOT --timeout-ms 300000
& "$ROOT\bin\ponte.exe" issue-operate $ROOT --home $env:USERPROFILE --t3-home (Join-Path $env:USERPROFILE ".t3") --tmp $env:TEMP
& "$ROOT\bin\ponte.exe" verify-stored $ROOT

Start-ScheduledTask -TaskName PonteBlood
Get-Content "$ROOT\ponte.log" -Tail 20
```

Observações:

- Se a sua configuração tiver um `installation.name` personalizado, o label/subject da sessão usa esse nome por padrão; acrescente `--name <INSTALLATION_NAME>` para sobrescrever explicitamente.
- `--t3-home` deve ser o diretório de dados do T3 Code (o valor de `T3CODE_HOME`; o padrão do T3 Code é `~/.t3`, no Windows `%USERPROFILE%\.t3`). `--home` é o perfil de usuário passado como `HOME`/`USERPROFILE` para a CLI do T3.
- `issue-operate` falha se `paths.t3_cli` for um arquivo `.cmd`/`.bat`. Veja [Limitações conhecidas](#limitações-conhecidas).
- O instalador do Windows chama `ponte create` incondicionalmente. Rodá-lo de novo numa raiz que já tem `ponte.sqlite` falha com `database_exists` (a configuração existente é preservada, mas o script termina com erro). Use o procedimento de atualização em [Verificar, atualizar e desinstalar](#verificar-atualizar-e-desinstalar) em vez de rodar o instalador de novo.

### 5. Emissão dos tokens do T3

São necessários dois tokens:

| Token no banco | Escopo | Obtido por | Usado para |
| --- | --- | --- | --- |
| `mcp-read` | `orchestration:read` | `ponte login-mcp <root> [--timeout-ms <ms>]` | streams de eventos MCP, `t3_thread_list`, `t3_thread_read` (somente leitura) |
| `t3-operate` | `orchestration:read orchestration:operate` | `ponte issue-operate <root> --home <dir> --t3-home <dir> --tmp <dir>` (roda a CLI do T3) | ler pedidos pendentes e enviar aprovações/respostas pelo WebSocket interno |

`login-mcp` faz OAuth 2.0 Authorization Code + PKCE S256 nos endpoints OAuth de loopback do T3, registra um cliente dinâmico, sobe um listener de callback temporário em `127.0.0.1:<aleatória>/callback`, imprime `AUTH_URL <url>` (ele mesmo não abre navegador), troca o código, valida o escopo `orchestration:read` e guarda o token em `ponte.sqlite`. Abra a URL num navegador na mesma máquina e aprove; o callback responde “Aprovado. Pode fechar esta janela.” em caso de sucesso. A validade do token vem da resposta do T3; não há refresh token guardado, então renovar significa rodar o login de novo. `login-mcp` não precisa da CLI do T3, então também funciona no Windows com o shim `t3.cmd`.

`issue-operate` executa a CLI do T3 configurada (caminho nativo absoluto em `paths.t3_cli`) com o equivalente a:

```text
t3 auth session issue --scope orchestration:read --scope orchestration:operate --ttl 90d --label <name> --subject <name> --token-only
```

usando um ambiente mínimo (`HOME=<--home>`, `T3CODE_HOME=<--t3-home>`, `TMPDIR/TEMP=<--tmp>`, sem o `PATH` do usuário no POSIX, variáveis mínimas do Windows no Windows). Valida as claims do token (subject/label, escopos exatos, TTL de 90 dias, id de sessão), guarda como `t3-operate` e imprime `SAVE_OK kind=operate`. Passe `--prazo-ms <ms>` para mudar o prazo da CLI do T3 (padrão 30000 ms) e `--name <sessão>` para sobrescrever o label/subject da sessão (padrão: `installation.name`). Sessões existentes com o mesmo subject/label diferentes da sessão guardada aparecem como `ORPHANS ...`; elas não são revogadas automaticamente.

**O daemon precisa de um token `mcp-read` não vencido**: se estiver ausente ou vencido, `ponte run` sai com `mcp_token_missing` e o serviço do instalador fica retentando. Um token `t3-operate` ausente/vencido **não** derruba o daemon; ele registra `RUN status=alert kind=operate_token reason=missing|expired`, os avisos continuam saindo e os comandos que exigem operar (aprovações, respostas, `pending`, `issue-token`, `renew`) recusam com `NO_TOKEN`.

Todos os comandos da CLI adquirem a mesma `.lock` em `<root>`. Pare o serviço antes de rodar `create`, `start`, `hold`, `login-mcp`, `issue-operate`, `renew-mcp`, `renew-operate`, `verify-stored`, `observe`, `report` ou um segundo `run`; caso contrário você recebe `ERROR kind=already_locked ...`.

## Referência de configuração

`config.json` é um único objeto JSON UTF-8, com no máximo **65536 bytes**. Chaves desconhecidas, chaves repetidas, tipos inválidos e chaves cujo nome contenha `token`, `secret`, `password` ou `bearer` (sem diferenciar maiúsculas) são recusados. O arquivo precisa ser privado (veja [Segredos e permissões](#segredos-e-permissões)). `version` precisa ser exatamente `2`.

### Campos de topo

| Campo | Obrigatório | Padrão | Regras |
| --- | --- | --- | --- |
| `version` | sim | — | Apenas inteiro `2`. |
| `installation` | não | `{"name":"ponte-blood","locale":"pt-BR"}` | Objeto com apenas `name` e `locale`. `name`: 1–48 chars, `[a-z0-9][a-z0-9-]*`. `locale`: `pt-BR` ou `en`; controla o idioma dos textos de aviso. |
| `t3` | sim | — | Objeto com apenas `address`. `address` deve ser `http://127.0.0.1:<porta>` ou `http://localhost:<porta>` (HTTP simples, porta válida explícita, sem userinfo, sem caminho/consulta/fragmento exceto `/` final opcional), máximo 4096 chars. |
| `channels` | sim | — | Lista de objetos de canal, máximo **16**. Pode ser vazia. IDs de canal precisam ser únicos. |
| `paths` | sim | — | Objeto com apenas `t3_cli`. `t3_cli` é obrigatório, absoluto, sem controle/NUL, máximo 4096 chars. POSIX: começa com `/`. Windows: absoluto com unidade (`X:\...` ou `X:/...`, sem outro `:`). Em execução, o código de token/T3CLI no Windows aceita apenas `.exe`/`.com`. |
| `intervals` | não | `{"reconcile_s":60}` | Objeto com apenas `reconcile_s`. Inteiro 5–3600. Intervalo das passagens de reconciliação MCP. |
| `limits` | não | veja abaixo | Objeto com apenas as quatro chaves abaixo. |

### `limits`

| Campo | Padrão | Faixa | Usado para |
| --- | --- | --- | --- |
| `mailbox_request_bytes` | 524288 | 1024–16777216 | Tamanho máximo de arquivo de pedido lido em `inbox/` da mailbox. |
| `mailbox_output_bytes` | 200000 | 1024–16777216 | Saída máxima capturada dos comandos `hellt3w.py` da CLI do T3. |
| `webhook_body_bytes` | 1048576 | 1024–16777216 | Tamanho máximo do corpo de webhook de saída e do corpo de resposta HTTP do `http_inbox`. |
| `request_timeout_s` | 600 | 1–3600 | Teto para operações de CLI de token pela mailbox (convertido para ms, limitado a 60 s no handler da mailbox). |

### Campos de canal

| Campo | Obrigatório | Padrão | Regras |
| --- | --- | --- | --- |
| `id` | sim | — | 1–32 chars, `[a-z0-9][a-z0-9_-]*`; valor reservado `external` recusado; único. Também define os nomes dos arquivos de segredo. |
| `enabled` | não | `true` | Booleano. Canais desligados não recebem avisos, não têm worker de outbox nem tarefa de mailbox/inbox. |
| `level` | não | `important` | `all`, `important` ou `requests`. Veja a tabela de níveis. |
| `authenticator` | não | `true` | Booleano. Quando `true`, aprovar um pedido nesse canal exige um código TOTP válido mais o `ref`/`code` do pedido. Negar não exige TOTP. Veja [Cadastro TOTP](#cadastro-totp) e [Aprovações e respostas](#aprovações-e-respostas). |
| `output` | não | — | Objeto opcional; apenas adaptador `webhook`. Se omitido, nada é entregue para esse canal. |
| `input` | não | — | Objeto opcional; adaptadores `mailbox` ou `http_inbox`. Se omitido, nenhum comando/resposta é lido para esse canal. |

Objeto `output` (apenas quando presente):

| Campo | Obrigatório | Padrão | Regras |
| --- | --- | --- | --- |
| `adapter` | sim | — | Precisa ser `webhook`. Adaptadores desconhecidos recusados. |
| `url` | sim | — | URL HTTPS com host válido, ou HTTP apenas em loopback (`http://127.0.0.1[:porta]...` / `http://[::1][:porta]...`). Sem userinfo, sem espaços/controles, máximo 4096 chars. Para HTTP em loopback, fragmentos são recusados. |
| `auth` | não | `bearer` | `bearer` ou `standard-webhooks`. |
| `format` | não | `canonical` | `canonical`, `muse` ou `max`. |

Objeto `input` (apenas quando presente):

| Campo | Obrigatório | Padrão | Regras |
| --- | --- | --- | --- |
| `adapter` | sim | — | `mailbox` ou `http_inbox`. |
| `path` (mailbox) | sim | — | Caminho absoluto (POSIX `/...`; Windows absoluto com unidade sem `:` extra), sem caracteres de controle, máximo 4096 chars. É criado/preparado de forma privada pelo daemon (`inbox/`, `outbox/`, `done/` dentro dele). |
| `url` (http_inbox) | sim | — | Precisa ser `https://` com host válido (sem `http://`, sem userinfo; máximo 4096 chars). |
| `max_poll_s` (http_inbox) | não | `2` | Inteiro 1–60. Também limita o connect/total de cada consulta (limitado a 10 s quando maior). |

Chaves desconhecidas dentro de `output`/`input`/`installation`/`t3`/`paths`/`intervals`/`limits` são recusadas. O formato antigo sem `version: 2` não é suportado.

### Níveis

O filtro roda antes das linhas entrarem na fila. `bridge.alert` é entregue em todos os níveis.

| Tipo de aviso | `all` | `important` (padrão) | `requests` |
| --- | --- | --- | --- |
| `request.opened` | sim | sim | sim |
| `request.resolved` | sim | sim | sim |
| `run.failed` | sim | sim | não |
| `run.completed` | sim | não | não |
| `run.cancelled` | sim | não | não |
| `bridge.alert` | sim | sim | sim |

### Payload canônico e formatos de webhook

O payload canônico (usado literalmente por `format: "canonical"`) é um objeto JSON:

```json
{
  "v": 2,
  "id": "<64 chars hex minúsculos: sha256 do id interno do fato>",
  "type": "request.opened",
  "occurred_at": "2026-01-02T03:04:05.000Z",
  "thread": {"title": "Thread de exemplo"},
  "text": "\"Thread de exemplo\" espera sua aprovação.",
  "request": {
    "kind": "approval",
    "ref": "r_1a2b3c4d",
    "code": "ABCD2345",
    "choices": ["approve", "deny"],
    "expires_at": "2026-01-03T03:04:05.000Z"
  }
}
```

- `thread.title` é limpo/truncado (máximo 80 chars) ou `null`.
- `request.kind` é normalizado dos tipos do T3 para `approval`, `question` ou `unknown`.
- `request` existe apenas em `request.opened` e `request.resolved`. Em `request.resolved` tem só `kind`. Em `request.opened`, gerado por canal, tem `kind`, `ref`, `code`, `choices` (`["approve","deny"]`) e `expires_at` (o TTL do pedido é de 24 h neste build). Pedidos legados/sintéticos sem refs geradas podem ter só `kind`.
- `text` é localizado por `installation.locale` (`pt-BR`/`en`). IDs internos de thread/run/pedido não aparecem fora do `id` hash.
- Os `id`s de evento são hashes estáveis de ids internos de fato, então repetições são deduplicadas.

Transformações opcionais de formato:

- `canonical`: o JSON acima, byte a byte.
- `muse`: `{"type":"event","text":<text>,"event":"run"|"request","state":"completed"|"failed"|"cancelled"|"alert"|"question"|"approval"|"resolved","title":<título ou null>}`. Ele deliberadamente **não** carrega `ref`/`code`/IDs. Um canal com `muse` portanto não pode ser respondido por `http_inbox` (o destinatário não recebe o `ref`/`code` de uso único); use `canonical` ou `max` em canais respondíveis.
- `max`: `{"type":<tipo de aviso>,"title":<título ou null>,"content":<text>,"numbers":[],"tags":[...],"media_url":null,"timestamp":<occurred_at>}`. Em `request.opened`, `tags` contém `"ref:<ref>"` e `"code:<code>"` (e nada mais por padrão).

### Autenticação e entrega de webhook

- `bearer`: lê `<root>/secrets/<id>.output` como uma linha; caracteres permitidos `[A-Za-z0-9._~+/=-]`, máximo 16384 bytes. Envia `Authorization: Bearer <token>`. **Sucesso é HTTP 200 exatamente.**
- `standard-webhooks`: `<root>/secrets/<id>.output` precisa ser `whsec_<chave base64>` (base64 padrão). Envia:
  - `webhook-id: evt_<id do evento>`
  - `webhook-timestamp: <segundos unix>`
  - `webhook-signature: v1,<base64(HMAC-SHA256(chave, "<webhook-id>.<webhook-timestamp>.<corpo>"))>`
  - **Sucesso é HTTP 202 exatamente.**
- Qualquer outro 2xx é tratado como erro de configuração e pausa o canal.
- `408`, `429`, `5xx`, timeouts, falhas de curl/rede e erros temporários de spawn HTTP são retentados com backoff exponencial: 1 s, 2 s, 4 s, 8 s, 16 s, 32 s, 60 s, 60 s… (teto 60 s) por item de outbox.
- Outras respostas 4xx, URL inválida, corpo grande demais, cabeçalho inválido, formato inválido ou segredo ausente/inválido pausam o canal. Cada canal tem fila FIFO e worker próprios; os outros canais continuam.
- **A pausa é persistente** em `ponte.sqlite` e não há comando de produção para retomar um canal pausado (veja [Limitações conhecidas](#limitações-conhecidas)).
- As requisições usam os limites configurados de connect/total (padrões 10 s/30 s) via curl; proxy e redirecionamentos ficam desligados.
- A limpeza do outbox e do estado roda na partida e a cada 24 h no daemon: linhas de outbox entregues com mais de 30 dias, fatos com mais de 30 dias (exceto `bridge.*` e fatos ainda referenciados), pedidos/respostas/refs encerrados com mais de 30 dias são removidos.

### Segredos e permissões

Nada secreto vai no `config.json`. Os segredos ficam em `<root>/secrets/`, e os tokens ficam apenas em `ponte.sqlite`. Tanto a pasta quanto os arquivos precisam ser privados:

- **POSIX**: dono é o usuário atual, modo sem bits de grupo/outros (`0600` para arquivos, `0700` para pastas; por exemplo `chmod 600` / `chmod 700`), sem symlinks em nenhum ponto do caminho, sem hardlinks para arquivos de segredo/banco, e sem ACL concedendo acesso a outro usuário. O daemon também ajusta `umask 077`.
- **Windows**: o dono precisa ser o usuário atual (ou Administrators), a DACL precisa existir, não pode ser nula/defaulted, e só pode ter entradas allow para usuário atual, SYSTEM, Administrators ou OWNER RIGHTS (entradas deny são aceitas); sem reparse points/junctions/symlinks; sem hardlinks para arquivos de segredo. Os instaladores põem a DACL protegida em `<root>` e os filhos herdam; crie arquivos de segredo dentro de `<root>\secrets` para herdarem essa DACL, e confira com `icacls` se tiver dúvida. Arquivos com DACL aberta são recusados.
- A ponte recusa ler/usar arquivo com dono errado, modo/ACL frouxa, link/junction ou hardlink; os erros citam o campo/condição, não o segredo.
- `ponte.sqlite` (e `-wal`, `-shm`, `-journal` quando presentes), `config.json`, `secrets/*` e `.lock` são verificados da mesma forma. Tokens no banco e segredos de webhook/entrada nunca são impressos em logs, stdout ou erros; URLs em diagnósticos/exibição de config são ocultadas.

Arquivos em `secrets/`:

| Arquivo | Usado por | Formato |
| --- | --- | --- |
| `<id>.output` | outbox webhook do canal `<id>` | `bearer`: uma linha de token `[A-Za-z0-9._~+/=-]`; `standard-webhooks`: `whsec_<base64>`. Máximo 16384 bytes; CR/LF no fim são removidos. |
| `<id>.input` | GET bearer do `http_inbox` do canal `<id>` | Uma linha de token bearer, caracteres `[A-Za-z0-9._~+/=-]`, máximo 16384 bytes. |
| `<id>.totp` | autenticador TOTP do canal `<id>` | Base32 RFC 4648 (maiúsculas; com ou sem padding, canonicalizado ao carregar), tamanho decodificado 10–128 bytes (recomenda-se 20 bytes aleatórios / 32 chars base32). Só espaços em volta são removidos; quebra de linha no fim é aceita. Nenhum segredo é impresso. |

Exemplos POSIX (dentro da raiz privada instalada):

```sh
umask 077
mkdir -p "$ROOT/secrets"
chmod 700 "$ROOT" "$ROOT/secrets"

printf '%s\n' '<OUTPUT_TOKEN>' > "$ROOT/secrets/<CHANNEL_ID>.output"
chmod 600 "$ROOT/secrets/<CHANNEL_ID>.output"

printf '%s\n' '<INPUT_TOKEN>' > "$ROOT/secrets/<CHANNEL_ID>.input"
chmod 600 "$ROOT/secrets/<CHANNEL_ID>.input"
```

Para `standard-webhooks`, use `whsec_<base64>` em `<id>.output` em vez de token bearer. No Windows crie os arquivos dentro de `%LOCALAPPDATA%\ponte-blood\secrets` (ou do seu `-Root`) para herdarem a DACL privada; não mova arquivos de outra pasta com ACL diferente.

### Cadastro TOTP

Não há comando de produção da CLI para cadastrar TOTP; cadastre escrevendo `secrets/<id>.totp` e colocando o mesmo segredo no aplicativo autenticador. A biblioteca [`ponte/bridge/lib/totp`](ponte/bridge/lib/totp/totp.blood) expõe `generate_secret()`, `enroll_random(root, id)`, `enroll_with_secret(root, id, raw)`, `load_secret(root, id)`, `enrollment_status(root, id)` e `otpauth_uri(issuer, account, secret)`. Os binários de teste usam essas funções, mas elas não fazem parte da CLI de produção.

1. Gere 20 bytes aleatórios e codifique em Base32 (qualquer ferramenta serve; se tiver Python 3):

   ```sh
   python3 -c 'import base64,secrets; print(base64.b32encode(secrets.token_bytes(20)).decode())'
   ```

2. Grave o valor (só o segredo Base32 e uma quebra de linha no arquivo) em `secrets/<CHANNEL_ID>.totp`, modo `0600`/DACL privada, dono do usuário da ponte:

   ```sh
   umask 077
   printf '%s\n' '<TOTP_SECRET>' > "$ROOT/secrets/<CHANNEL_ID>.totp"
   chmod 600 "$ROOT/secrets/<CHANNEL_ID>.totp"
   ```

3. Cadastre uma entrada no aplicativo autenticador usando esta URI (o mesmo formato de `totp.otpauth_uri`):

   ```text
   otpauth://totp/<INSTALLATION_NAME>:<CHANNEL_ID>?secret=<TOTP_SECRET>&issuer=<INSTALLATION_NAME>&algorithm=SHA1&digits=6&period=30
   ```

4. Reinicie o daemon (pare/suba o serviço). Se `authenticator` for `true` e o arquivo de segredo estiver ausente/inválido, o daemon registra `RUN status=alert kind=totp_not_enrolled count=<n>` e aprovações nesse canal falham com `TOTP_NOT_ENROLLED`.

Regras TOTP (RFC 6238, HMAC-SHA1, 6 dígitos, passo de 30 s):

- A janela aceita é ±1 passo em torno do horário atual.
- Cada passo de código é de uso único por canal; reutilizar um código devolve `TOTP_REUSED`.
- 5 códigos errados em 15 minutos bloqueiam aprovações nesse canal por 15 minutos (`TOTP_LOCKED`). Tentativas de TOTP inválido/reutilizado contam como falha; ref repetida/ausente ou falta do TOTP em si podem falhar antes de contar.
- `authenticator: true` exige TOTP apenas para **aprovar** (`accept`); **negar** (`decline`) não exige código TOTP. O `ref`/`code` do pedido também é de uso único, amarrado ao pedido e ao canal, e expira junto com o pedido (24 h).
- Quando desligar (`"authenticator": false`):
  - em canal com `mailbox` que precisa aprovar: o envelope da mailbox não tem campo TOTP, então um `approve` pela mailbox sempre falha com `USAGE` com o autenticador ligado (só `deny` funciona); o exemplo fornecido usa `false` no canal de mailbox;
  - em canais só de aviso, ou automações de `http_inbox` que não conseguem gerar códigos TOTP.
  Com `authenticator: false`, aprovações não exigem TOTP nem arquivo `.totp`; o `http_inbox` continua exigindo o `ref`/`code` do pedido.

## Aprovações e respostas

Quando o T3 informa um pedido pendente (`thread.needs_input` ou reconciliação), a ponte guarda uma linha de pedido, gera por canal um `ref` (curto e estável `r_<8 hex>`) e um `code` (8 caracteres aleatórios de `ABCDEFGHJKLMNPQRSTUVWXYZ23456789`), e enfileira um aviso `request.opened` para todo canal ligado cujo nível permita. `expires_at` é 24 horas depois da abertura neste build. Canais cujo webhook usa `canonical` ou `max` recebem o `ref`/`code`; `muse` não os carrega.

As respostas chegam por um adaptador de entrada e passam pelo árbitro:

- O árbitro valida id/resposta do pedido, `--user-approved` (mailbox), ref/code (http_inbox), TOTP quando exigido, faz o claim atômico do pedido e confere a projeção atual do T3 antes de escrever.
- Só um canal vence. Uma resposta posterior/duplicada recebe `already_decided` (código de saída 6 na mailbox) sem segunda ação; se o T3 já resolveu o pedido externamente, a ponte registra `already_decided` com origem `external`.
- As palavras `approve`/`deny` viram `accept`/`decline`. Uma resposta de texto (só pela mailbox) é enviada como resposta de pergunta se o pedido for uma pergunta; o tipo é lido da projeção do T3; texto em aprovação é recusado com `INVALID_APPROVAL_RESPONSE`; aprovação não aceita texto livre pelo `http_inbox` (só `approve`/`deny`).
- Quando resolvido, um aviso `request.resolved` é enfileirado para os canais elegíveis; a resolução é idempotente e sai uma vez por fato.
- A recuperação roda a cada 30 s no daemon para pedidos reivindicados mas não confirmados (queda entre claim e envio/marcação); ela reenvia o mesmo `commandId`/decisão ou registra cancelado/expirado/transporte, para um restart não responder duas vezes nem perder um claim inacabado.

### Entrada 1: pasta de comandos local (`mailbox`)

`input: {"adapter":"mailbox","path":"<pasta-absoluta>"}`. O daemon cria a pasta e as subpastas com permissões privadas e varre `inbox/` a cada 500 ms. Os arquivos de pedido e resultado são JSON; nomes são `<id>.json` (id de 1–128 chars, `[A-Za-z0-9][A-Za-z0-9._-]*`).

Estrutura da pasta:

```text
<mailbox>/
  inbox/<id>.json          pedido sendo enviado (você escreve atomicamente)
  outbox/<id>.json         resultado produzido pela ponte (você lê)
  done/<id>.request.json   cópia arquivada do pedido
  done/<id>.result.json    registro de auditoria (hashes/tamanhos em vez do conteúdo de stdout/stderr)
  done/rejected-*          envios recusados/duplicados/malformados
```

**Formato do pedido** — objeto com apenas `argv` (obrigatório, lista não vazia de strings) e opcionais `id` (se presente precisa bater com o nome do arquivo sem `.json`) e `timeout` (número de segundos, 1–600, padrão 120; alguns comandos forçam 600). Chaves desconhecidas, NUL, itens de argv não string e JSON malformado (depois de 5 s de tolerância para escrita parcial) são recusados. O arquivo precisa ser um arquivo comum do usuário da ponte, não pode ser symlink/hardlink, e precisa caber em `limits.mailbox_request_bytes`. Escreva num arquivo temporário e renomeie atomicamente para `inbox/` para a ponte nunca ver um pedido parcial; só são considerados arquivos de primeiro nível terminados em `.json`. Arquivos de outro dono, hardlinks, symlinks, nomes inválidos ou ids duplicados já presentes em `done/` são recusados/movidos para o lado. Um `id` correspondente é processado no máximo uma vez.

Exemplo de pedido (uma aprovação pela mailbox, canal com `authenticator: false`):

```json
{
  "id": "answer-1",
  "argv": ["python3", "hellt3a.py", "answer", "runtime-request:<REQUEST_ID>", "approve", "--user-approved"],
  "timeout": 60
}
```

**Formato do resultado** — gravado em `outbox/<id>.json` (e auditado em `done/`):

```json
{
  "ok": true,
  "exit_code": 0,
  "stdout": "{\"answered\":true,\"request_id\":\"runtime-request:<REQUEST_ID>\",\"thread_id\":\"<THREAD_ID>\",\"kind\":\"approval\",\"user_approved\":true,\"decision\":\"accept\",\"ack\":null,\"outcome\":\"confirmed\"}",
  "stderr": "",
  "truncated": false,
  "id": "answer-1",
  "finished_at": "2026-01-02T03:04:06+0000"
}
```

Para um resultado `Ran`, os campos são `ok`, `exit_code` (número ou `null`), `stdout`, `stderr`, `truncated`, `error` opcional, `id`, `finished_at`. Para um resultado `Failed` (comando fora da allowlist, recusa interna), os campos são `ok:false`, `error`, `id`, `finished_at`, `exit_code:null`. Note que `stdout` é uma **string** JSON contendo a saída JSON do próprio comando; faça um segundo parse para obter o objeto/lista de resultado. Erros de `hellt3a.py answer` são objetos JSON em `stderr` com `error`, `message`, `outcome`, `answered:false`, `winner_channel`/`winner_decision` e códigos de saída: 0 sucesso; 2 uso/pedido inválido/resposta de aprovação inválida; 3 token ausente/recusado/escopo; 5 issue/renew/T3CLI não encontrado; 6 pedido não encontrado/não pendente/não respondível/erros de escolha; 7 erros de servidor/TOTP/ref/canal; 4 outros erros de store/transporte.

A allowlist é fixa no código; `python3` é só uma convenção de argv — a ponte **não** executa Python, ela mesma roda o handler correspondente:

| argv | O que faz |
| --- | --- |
| `["bridge-ping"]` | Devolve `{"pong":true}` (checagem rápida de vida). |
| `["python3","hellt3r.py","status"]` / `health` | Chama MCP `t3_thread_list`/`t3_thread_read` com o token de leitura e imprime um objeto JSON de status/health. `schema` foi removido: devolve `{"error":"schema_removed",...}` com saída 2 e não lê banco nenhum. |
| `["python3","hellt3a.py","pending"]` | Lista pedidos pendentes do T3 pelo WebSocket interno usando o token de operação, no formato antigo: lista de `{request_id, thread_id, thread_title, kind:"approval"|"user-input", provider_kind, created_at:null, answerable, summary?, choices?, questions?, unanswerable_reason?}`. |
| `["python3","hellt3a.py","answer","<request-id>","<resposta>"]` | Envia resposta de texto a uma pergunta (ou `approve`/`deny` com `--user-approved` para aprovação). `approve`/`deny` exigem `--user-approved`; texto deve ter ≤4000 chars, não vazio depois de trim, sem NUL, não começar com `-`. `--user-approved` só é aceito com approve/deny. |
| `["python3","hellt3a.py","issue-token"]` | Emite nova sessão de operação de 90 dias pela `paths.t3_cli` e guarda no banco. |
| `["python3","hellt3a.py","renew"]` | Troca o token de operação guardado (nova sessão, testa, guarda, revoga a sessão antiga quando demonstrável) pela `paths.t3_cli`. |
| `["python3","hellt3w.py", ...]` | Helper de escrita permitido sobre a CLI do T3 (veja abaixo). |

Subcomandos de `hellt3w.py` (executados com `paths.t3_cli` como programa nativo, sem shell, ambiente mínimo, prazo = min(timeout do pedido, 560 s), saída limitada por `limits.mailbox_output_bytes`):

- `start <project> <message> [--title <t>] [--worktree <ref> [--branch <name>]] [--wait]` → `t3 thread start <project> - ... --json`, mensagem no stdin.
- `send <thread> <message> [--wait]` → `t3 thread send <thread> - [--wait] --json`, mensagem no stdin.
- `show <thread>` → `t3 thread show <thread> --json`.
- `list <project>` → `t3 thread list --project <project> --json`.
- `add-project <caminho-absoluto> [--title <t>]` → `t3 project add <caminho-absoluto> [--title <t>]`.

A validação é estrita (identificador `[A-Za-z0-9][A-Za-z0-9:%_.-]{0,199}`, mensagem ≤20000 chars, título ≤200/não vazio/não começa com `-`, regras de ref git sem `..`/`//` etc.; `--branch` exige `--worktree`; caminhos de `project`/`add-project` precisam começar com `/` pela regra POSIX antiga mesmo no Windows). `start`/`send` com `--wait` vão para a fila **Waiting**; os outros comandos da mailbox vão para a fila **Quick**, cada uma com seu worker, então uma espera longa não bloqueia comandos rápidos. Não há shell nem execução de Python arbitrária.

Manutenção da mailbox: resultados concluídos são gravados de forma durável antes da auditoria em `done/`; se o daemon cair no meio de um trabalho, o restart grava uma falha “interrupted by a bridge restart; it may have partly run, check before sending it again” para pedidos reivindicados mas inacabados. Entradas em `done/` com mais de 30 dias são limpas. A ponte classifica `hellt3a.py issue-token`/`renew` com timeout forçado de 600 s; os outros comandos usam o `timeout` do pedido (padrão 120 s, máximo 600 s).

### Entrada 2: inbox HTTP (`http_inbox`)

`input: {"adapter":"http_inbox","url":"https://...","max_poll_s":2}`. O poller só roda enquanto existe um pedido aberto (ou reivindicado) cujo aviso `request.opened` já foi **entregue** ao outbox do canal (`outbox.estado='entregue'`) e cujo ref ainda é válido. Isso significa que um canal com `http_inbox` também precisa ter uma saída `webhook` funcionando (e o webhook precisa aceitar o aviso do pedido) antes de o poller consultar o inbox; sem isso, ele fica ocioso. Veja [Limitações conhecidas](#limitações-conhecidas).

Contrato HTTP:

- A ponte faz `GET <url>` com `?since=<N>` (ou `&since=<N>` se a URL já tiver consulta) e cabeçalho `Authorization: Bearer <token>`, onde o token é lido de `<root>/secrets/<id>.input` (CR/LF das pontas removidos; caracteres permitidos `[A-Za-z0-9._~+/=-]`; máximo 16384 bytes).
- A URL precisa ser HTTPS; o curl roda sem proxy/redirecionamento, com connect/total limitados por `max_poll_s` (limitado a 10 s quando maior), e o corpo limitado por `limits.webhook_body_bytes`.
- Uma resposta de sucesso é HTTP 2xx com JSON `{"count": <inteiro não negativo>, "messages": [...]}`. `count` é o total de linhas do inbox, e uma leitura normal a partir de `since` devolve o sufixo de linhas, então `count == since + len(messages)`. Se `since >= count`, `messages` precisa ser `[]`.
- **Primeira leitura** envia o sentinela `since=9007199254740991` e espera `messages: []` (só `count` é usado para inicializar o cursor). Se vierem mensagens na primeira leitura, a ponte relata `first_read_not_empty` e tenta depois. É assim que ela se ancora contra histórico pré-existente sem responder mensagens antigas.
- O poller guarda `curso` (count), `ultimo_indice` (último índice processado) e `ancora` (identidade hash da última linha) em `ponte.sqlite`. Se `count` encolher ou a linha âncora mudar, ele relê desde `since=0`. Se `count != since + len(messages)` numa leitura normal, relata `count_mismatch`, não avança o estado e tenta na próxima consulta. Erros transitórios/HTTP 5xx/rede/timeout/bad-response são retentados no próximo intervalo; erros 400/401/403/segredo são classificados como `pause` pelo módulo, mas o laço de polling continua consultando a cada `max_poll_s` (não existe chave de pausa de canal para o inbox).
- Linhas ignoradas/estranhas ainda avançam o cursor; não são erro. Uma linha só é mensagem válida se for um objeto com `received_at` string e um campo `payload`. `payload` precisa ser um objeto com `type:"t3.answer"`, `decision:"approve"|"deny"` e strings ASCII imprimíveis `ref` e `code` (1–128 chars); `totp` opcional é string ou null. Outros campos/tipos/decisões são ignorados.
- Só `approve` e `deny` são aceitos pelo `http_inbox` (sem resposta de texto livre para perguntas). Os dois exigem um `ref` e um `code` de uso único válidos para aquele canal: o id do pedido é buscado pelo `code`, depois o `ref` é comparado em tempo constante com o `ref` esperado daquele canal/pedido. Refs/códigos desconhecidos, expirados, usados ou trocados são ignorados (sem mudar estado). A resposta é tratada como aprovada pelo usuário.
- Com `authenticator: true`, `approve` exige um `totp` válido no payload; `deny` não exige TOTP (mas continua exigindo `ref`/`code` válidos).
- Entrega duplicada da **mesma** resposta (mesmo índice de linha e hash do payload) é idempotente (mesmo desfecho, sem segundo envio); o mesmo código numa linha nova é ignorado depois de usado. Uma linha nova de outro canal também perde de forma limpa no árbitro.

Exemplo de resposta GET para `?since=1` (uma linha de resposta pendente):

```json
{
  "count": 2,
  "messages": [
    {
      "received_at": "2026-01-02T03:04:05.000Z",
      "payload": {
        "type": "t3.answer",
        "ref": "r_1a2b3c4d",
        "code": "ABCD2345",
        "decision": "approve",
        "totp": "123456"
      }
    }
  ]
}
```

`received_at` é uma string opaca usada na identidade da linha; a ponte não a interpreta como data. `totp` pode ser omitido ou null quando `authenticator` é false (ou em `deny`).

## Referência da CLI

Uso:

```text
ponte <create|start|hold|login-mcp|issue-operate|renew-mcp|renew-operate|verify-stored|observe|report|run> <root> [flags]
```

`<root>` é a pasta de dados que contém `config.json`, `ponte.sqlite`, `secrets/` (padrões dos instaladores: `~/Library/Application Support/ponte-blood` no macOS; `%LOCALAPPDATA%\ponte-blood` no Windows; `PONTE_BLOOD_DATA` sobrescreve no macOS). Todos os comandos adquirem `<root>/.lock` e exigem `config.json`; exceto `create`, exigem um `ponte.sqlite` existente. Erros imprimem `ERROR kind=<kind> detail=<detail>` e saem com 1. As flags são reconhecidas por todos os comandos, mas só usadas onde fazem sentido; flags desconhecidas ou sem valor falham com `kind=usage`. `--since` é obrigatória em `report` e aceita exatamente `AAAA-MM-DDTHH:MM:SSZ` ou `AAAA-MM-DDTHH:MM:SS.mmmZ` (UTC).

Flags:

- `--name <sessão>` — label da sessão/cliente (padrão: `installation.name`).
- `--home <dir>`, `--t3-home <dir>`, `--tmp <dir>` — valores passados ao ambiente mínimo da CLI do T3 / tmp de trabalho (padrão strings vazias; passe caminhos reais para `issue-operate`/`renew-operate` e comandos de CLI do T3 pela mailbox).
- `--prazo-ms <ms>` — prazo da CLI do T3 em `issue-operate`/`renew-operate` (padrão 30000).
- `--timeout-ms <ms>` — tempo de espera do callback OAuth em `login-mcp`/`renew-mcp` (padrão 300000).
- `--hold-ms <ms>` — duração da espera em `hold` (padrão 60000).
- `--since <ISO UTC>` — obrigatória em `report`.

Comandos:

| Comando | O que faz |
| --- | --- |
| `create` | Toma a trava, valida a configuração, cria `ponte.sqlite` e confere suas permissões. Falha se o banco já existir. Imprime `CREATE_OK`. Não cria `secrets/` nem tokens. |
| `start` | Sessão curta de diagnóstico: toma a trava, carrega config/banco, imprime `TOKENS mcp=<Valid|ExpiresSoon|Expired|Absent> operate=...`, relatório de sessões órfãs (`ORPHANS ...`), `START_OK`, solta a trava e imprime `SHUTDOWN_OK`. **Não** sobe o daemon. Funciona mesmo sem tokens. |
| `hold` | Como `start` mais `READY`; fica vivo até SIGTERM/SIGINT (CTRL_BREAK no Windows) ou `--hold-ms`, segurando trava/banco. Para testes e travamento manual. |
| `run` | O daemon. Exige um token `mcp-read` não vencido (senão sai com `mcp_token_missing` e sem `RUN_OK`). Sobe streams de eventos + reconciliador, outbox, tarefas de mailbox, pollers de `http_inbox`, recuperação, limpeza e tratamento de sinais. Imprime `RUN_OK channels=<n> mailbox=<n> inbox=<n>`, linhas periódicas `RUN facts=... queued=... streams=... uptime_s=...` (padrão 60 s), alertas `RUN status=alert ...` e `SHUTDOWN_OK` na parada limpa. Registra alerta se o token de operação estiver ausente/vencido. |
| `login-mcp` | Faz o login OAuth PKCE contra o T3, imprime `AUTH_URL <url>` e linhas de progresso, guarda `mcp-read` e imprime `SAVE_OK kind=mcp`. |
| `issue-operate` | Roda a CLI do T3 configurada para emitir uma sessão de 90 dias `orchestration:read orchestration:operate`, valida e guarda `t3-operate`; imprime a lista de órfãs e `SAVE_OK kind=operate`. |
| `renew-mcp` | Faz novo login OAuth, verifica o token novo contra o MCP do T3, guarda e tenta revogar o antigo via `POST /oauth/mcp/revoke`; imprime `RENEW_OK kind=mcp revocation=<revoked|none_active|left_active> warning=[...]`. Mantém o antigo se qualquer passo antes de salvar falhar. |
| `renew-operate` | Emite novo token de operação pela CLI do T3, valida com leitura real no WebSocket, guarda e depois revoga a sessão antiga pela CLI do T3 quando o id de sessão guardado bate com o token; imprime `RENEW_OK kind=operate revocation=... warning=[...]`. |
| `verify-stored` | Checagens reais com os tokens guardados: MCP `events/poll` para `mcp-read`, handshake WebSocket para `t3-operate` e leitura real `orchestration.subscribeShell` (`operate_ws=ok`); imprime `VERIFY mcp=<status> operate=<status> operate_ws=<ok|fail|absent>` e sai diferente de zero (`verify_failed`) a menos que tudo esteja aceito/ok. |
| `observe` | Modo passivo para diagnóstico: exige `mcp-read`; roda os mesmos streams de eventos e reconciliador para os canais do `config.json`, gravando fatos e linhas de outbox pendentes, mas **não** envia webhooks, **não** roda comandos de mailbox/inbox e não faz escritas no T3. Segura a trava; imprime `OBSERVE_OK channels=<n>`, linhas periódicas `OBSERVE facts=... queued=... streams=... uptime_s=...`, limpeza; para limpo com `SHUTDOWN_OK`. Se você depois subir `run` no mesmo banco, os avisos pendentes enfileirados pelo `observe` serão entregues. |
| `report` | Relatório somente leitura do `ponte.sqlite` desde `--since` (ISO UTC); imprime um objeto JSON por linha de fato: `{"type","recorded_at","occurred_at","title","channels","silent"}`. `channels` lista os canais que ainda têm linhas de outbox pendentes para aquele fato no momento da consulta. Fatos silenciosos/internos vêm com `silent:true`, `channels` vazio, `occurred_at`/`title` null. Segura a trava; não imprime `SHUTDOWN_OK`; pagina internamente (100 por página). |

Todos os comandos exceto `report` imprimem as linhas de ciclo de vida descritas; `report` imprime apenas linhas JSON. Um `run`/`observe` limpo para com SIGTERM/SIGINT (e CTRL_BREAK/Signal.Quit no Windows), solta banco/trava/umask e imprime `SHUTDOWN_OK`; encerramento forçado é recuperado na próxima partida (trabalhos de mailbox inacabados recebem resultado de interrupção; respostas ao T3 reivindicadas são recuperadas por retentativa/comparação com o T3).

## Verificar, atualizar e desinstalar

### Verificar

Com o serviço parado:

```sh
"$ROOT/bin/ponte" verify-stored "$ROOT"
```

Esperado: `VERIFY mcp=Accepted operate=Accepted operate_ws=ok` e saída 0. `start` também mostra o estado dos tokens (`TOKENS mcp=Valid operate=Valid`, ou `ExpiresSoon` nos últimos 7 dias, `Expired`, `Absent`) e lista sessões órfãs do T3. Com o daemon rodando, olhe o log em busca de `RUN_OK`, linhas periódicas `RUN facts=...` e `RUN status=alert ...`.

### Atualizar

Pare o serviço primeiro para nenhum processo segurar a trava ou usar o binário antigo; faça backup de `config.json`, `secrets/` e, se quiser, `ponte.sqlite`.

1. Puxe o código novo e recompile (`blood pkg lock && blood check && blood build --release app.main -o app/ponte` / `app/ponte.exe`).
2. Substitua o binário instalado:
   - macOS: `cp ponte/bridge/app/ponte "$ROOT/bin/ponte"` (modo `755`), ou rode `instalar-mac.sh` de novo depois de parar o agente — ele preserva o `config.json` existente, copia o binário novo e recarrega o agente;
   - Windows: `Copy-Item .\ponte\bridge\app\ponte.exe "$ROOT\bin\ponte.exe" -Force`. **Não** rode `instalar-windows.ps1` de novo numa instalação existente: o passo `ponte create` falha quando `ponte.sqlite` já existe.
3. Suba o serviço de novo: macOS `launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"`; Windows `Start-ScheduledTask -TaskName PonteBlood`.
4. Confirme `RUN_OK` no log. Se o schema do banco mudou, `create` não é o caminho de atualização; mantenha o banco e deixe a ponte validar/migrar ao abrir (o store reconhece o schema v2 e recusa schemas futuros).

Mudanças de configuração ou segredo também exigem parar e subir o serviço. Lembre que o estado de pausa do outbox fica no banco; trocar um segredo depois que um canal pausou não o retoma automaticamente (veja limitações).

### Desinstalar

macOS:

```sh
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
# Opcional: apagar dados, banco e segredos depois de revogar as sessões do T3:
# rm -rf "$HOME/Library/Application Support/ponte-blood"
```

Windows (o `-Uninstall` do instalador só remove a tarefa; dados e configuração ficam):

```powershell
powershell -ExecutionPolicy Bypass -File .\ponte\instalacao\instalar-windows.ps1 -Uninstall -Root "$env:LOCALAPPDATA\ponte-blood"
# Depois, opcionalmente remova a raiz:
# Remove-Item -Recurse -Force "$env:LOCALAPPDATA\ponte-blood"
```

Revogue as sessões do T3 criadas pela ponte pelos controles de autenticação do próprio T3 Code (por exemplo a CLI do T3 `auth session list` e `auth session revoke <session-id>`; `renew-mcp` também mostra como a ponte revoga o token OAuth MCP via `/oauth/mcp/revoke`). Remova `secrets/` e `ponte.sqlite` depois de revogar para não sobrar credencial.

## Desenvolvimento e testes

Estrutura do repositório (árvore pública):

- `ponte/bridge/app` — CLI/daemon de produção (`main.blood`, `commands.blood`, `lifecycle.blood`, `daemon.blood`, `adapter.blood`, `observe.blood`).
- `ponte/bridge/lib` — bibliotecas: `store`, `cfg`, `token`, `mcp`, `events`, `runner`, `mailbox`, `status`, `t3cli`, `http_out`, `outbox`, `ws_t3`, `arbiter`, `totp`, `http_inbox`.
- `ponte/bridge/tests/<módulo>` — programas/scripts/provas de teste por módulo; `ponte/bridge/test.sh` compila tudo e roda a suíte completa em sequência; `ponte/ci/build.sh` é o subconjunto de build/teste de CI que não depende de T3 Code instalado.
- `ponte/instalacao` — configuração de exemplo, instaladores macOS/Windows, modelo de plist, notas de instalação.
- `ponte/env.sh`, `ponte/env-win.sh`, `ponte/preparar-unix.sh`, `ponte/preparar-windows.sh` — preparação do toolchain fixado do Blood.
- `ponte/ci/build.sh` e `.github/workflows/bridge.yml` — CI (Linux em cada push; Windows/macOS em tags `gate-*`).

Compilar e testar:

```sh
cd ponte/bridge
. ../env.sh              # ou . ../env-win.sh no Windows
blood pkg lock
blood check
blood build --release app.main -o app/ponte        # app/ponte.exe no Windows

./test.sh                                           # todas as suítes; escreve tests/*/saida.txt
./tests/mailbox/provar.sh                           # uma suíte isolada (PRONTO=1 reusa binários compilados)
PRONTO=1 bash tests/status/provar.sh                # servidor MCP falso + T3 isolado opcional
```

Notas para testes:

- Os testes exigem Python 3 (`python3`, ou `python` no Git Bash do Windows). O `test.sh` completo também precisa do T3 Code instalado para que `token`, `mcp`, `app` e partes de `status`/`events`/`ws_t3`/`arbiter` subam um T3 isolado via `ponte/t3iso-win.py`/`ponte/t3iso.sh` (nunca tocando o seu `~/.t3` real; o script recusa esse caminho). `SEM_T3=1` pula as partes de T3 isolado onde houver suporte.
- `tests/token/convivencia.py` opcionalmente lê um caminho externo `RELAY_ORIGINAL`; essa cópia externa não vem incluída neste repositório e o teste é pulado com aviso explícito quando está ausente.
- `./test.sh` escreve `tests/*/saida.txt` e binários compilados ignorados pelo git; `ponte/ci/build.sh <pasta-de-saida>` exige `RUNNER_TEMP` definido (a CI define), baixa o toolchain fixado do Blood para essa pasta temporária, compila os 18 alvos e roda as 12 suítes que não dependem de T3 instalado; no Linux com sudo sem senha ele pode instalar `acl`/`lsof` e montar um tmpfs pequeno para testes de volume.
- Os scripts de build/teste aceitam `ENV_SH`, `BLOOD`, `T3ISO`, `RELAY_ORIGINAL`, `SEM_T3`, `T3CODE_APP_DIR`. Mantenha binários de teste e pastas temporárias `prova-run/` fora dos commits (já ignorados).

## Limitações conhecidas

1. **A trava de instância única cobre todos os comandos.** Toda operação da CLI (`create`, `start`, `hold`, `login-mcp`, `issue-operate`, `renew-*`, `verify-stored`, `observe`, `report`, `run`) toma `<root>/.lock` antes de ler config/banco. Com o daemon rodando, qualquer outro comando falha com `already_locked`. Os instaladores iniciam/registram o serviço sem saber de tokens/banco/segredos: no macOS pare o LaunchAgent antes de `create`/tokens; no Windows mantenha a tarefa agendada parada até concluir a configuração. Remova qualquer auto-start do serviço antes de rodar comandos de token.
2. **O instalador do macOS não cria o banco e sobe o agente imediatamente.** `instalar-mac.sh` copia binário/config e carrega um LaunchAgent com `RunAtLoad`+`KeepAlive`, mas nunca roda `ponte create`. Até `create` rodar, o agente falha/retenta (`database_missing`); a ordem documentada o para, cria o banco, cria segredos, emite os tokens, verifica e sobe de novo.
3. **Rodar o instalador do Windows de novo falha com banco existente.** `instalar-windows.ps1` preserva `config.json`, mas chama `ponte create` sempre; se `ponte.sqlite` já existe, `create` devolve `database_exists` e o instalador lança erro antes de registrar a tarefa. Atualize substituindo `bin\ponte.exe` com a tarefa parada, não rodando o instalador de novo.
4. **A CLI do T3 como `.cmd` no Windows é recusada.** O código de token e de T3CLI aceita apenas programas nativos absolutos `.exe`/`.com` no Windows. O shim da CLI do app desktop do T3 Code é um arquivo de lote `t3.cmd`, então apontar `paths.t3_cli` para ele significa:
   - comandos `hellt3w.py` da mailbox falham com `T3CLI_REFUSED: batch scripts (.bat/.cmd) are not allowed; configure a native .exe wrapper`;
   - `issue-operate`, `renew-operate` e `hellt3a.py issue-token`/`renew` da mailbox falham antes de iniciar a CLI (`spawn: caminho da CLI invalido ou nao absoluto`); a CLI de produção mostra `ERROR kind=token_error detail=spawn: ...`, enquanto os comandos da mailbox aparecem como `ISSUE_FAILED`/`RENEW_FAILED`;
   - sem token de operação, `verify-stored` mostra `operate=Absent`/`operate_ws=absent` e falha; emitir um pela ponte é justamente o que falha com `.cmd`;
   - se nenhum token `t3-operate` foi guardado antes (por exemplo emitido em outra plataforma ou via wrapper `.exe` nativo), aprovações/respostas/`pending` falham com `NO_TOKEN`; os avisos e o `login-mcp` (OAuth, sem CLI) continuam funcionando. Não há wrapper nativo incluído neste repositório, nem CLI para importar diretamente para o banco um token de operação emitido externamente.
5. **A pausa do outbox é persistente e não tem comando de retomada.** Segredo de saída ausente/inválido, 2xx diferente do esperado, 4xx, URL/corpo/cabeçalho/formato inválidos pausam o canal em `ponte.sqlite`. `store.resume_channel` existe na biblioteca, mas nenhum comando de produção o chama, e restart do daemon não limpa a pausa (o sync de canais só atualiza `ativo`). A recuperação avançada exige parar o serviço e limpar `pausado` na tabela `channels` do SQLite (faça backup antes; mantenha as permissões privadas do banco), ou recriar o banco.
6. **O `http_inbox` só consulta depois que o aviso do pedido foi entregue àquele canal.** `should_poll` exige um pedido aberto cuja linha de outbox `request.opened` esteja `entregue` para o canal. Um canal com entrada `http_inbox` sem saída `webhook` funcionando (ou com o webhook falhando/pausado) nunca consulta o inbox. Além disso, o `http_inbox` não responde perguntas com texto livre — só `approve`/`deny` com `ref`/`code`.
7. **Aprovação pela mailbox exige `authenticator: false`.** O envelope de pedido da mailbox só tem `argv`/`timeout`; não tem campo TOTP. Num canal com `authenticator: true`, um `approve` pela mailbox sempre falha com `USAGE` (saída 7) mesmo depois de cadastrar `.totp`; só `deny` funciona. Use `"authenticator": false` explícito em canais de mailbox que precisam aprovar.
8. **O comando de serviço dos instaladores omite `--home`, `--t3-home`, `--tmp`.** O plist do macOS e a tarefa do Windows rodam `ponte run <root>` sem flags extras, então em modo daemon os comandos de mailbox `hellt3a.py issue-token`/`renew` e `hellt3w.py` recebem `HOME`/`T3CODE_HOME`/`TMPDIR` vazios no ambiente mínimo da CLI do T3 (e no Windows também `USERPROFILE`/`APPDATA`/`LOCALAPPDATA`/`TEMP` vazios). Se você precisa que esses comandos da mailbox consigam chamar a CLI do T3, acrescente `--home`, `--t3-home` e `--tmp` aos `ProgramArguments` do serviço/ação da tarefa (ou rode `run` manualmente com eles); os instaladores não fazem isso.
9. **Não há comando de produção para cadastro TOTP.** Criar `secrets/<id>.totp` e cadastrar no autenticador é manual (ou via funções da biblioteca em `lib/totp`); não existe um comando `ponte enroll-totp`.
10. **As interfaces internas do T3 podem mudar.** A ponte depende da extensão/protocolo de eventos MCP do T3 (`2026-07-28`) e do endpoint/protocolo WebSocket interno (`/ws?orchestrationProtocol=2`, `orchestration.dispatchCommand`, `runtime-request.respond`). São interfaces internas do T3, não um contrato público de estabilidade; uma atualização do T3 Code pode quebrar a ponte com `T3_PROTOCOL`/`protocol_incompatible` ou erros de transporte. O token de leitura MCP e os endpoints OAuth também dependem da versão do T3.
11. **O suporte ao Windows é limitado a Git Bash + CLI nativa `.exe`; Linux não tem instalador; o pacote do macOS é só arm64.** O caminho do curl para webhook/inbox é fixo (`/usr/bin/curl` ou `C:/Windows/System32/curl.exe`), proxy/redirecionamento não são suportados, e URLs do `http_inbox` precisam ser HTTPS.
12. **O `channels` do `report` é o estado atual de entrega pendente.** Ele lista canais com linhas de outbox pendentes para o fato no momento da consulta, não os canais históricos entregues/elegíveis. O `observe` também grava fatos e linhas de outbox pendentes; subir o daemon depois nesse banco vai entregá-las.
13. **O formato `muse` remove `ref`/`code`; caminhos `project`/`add-project` do `hellt3w` precisam começar com `/`; tipos `unknown` de pedido do T3 são tratados conservadoramente.** São restrições antigas intencionais, mas podem surpreender integrações novas.

## Segurança

- **Nenhum segredo na configuração**: `config.json` é recusado se algum nome de chave contiver `token`, `secret`, `password` ou `bearer` (sem diferenciar maiúsculas), e chaves desconhecidas/repetidas são recusadas. Segredos ficam em `<root>/secrets/*` e tokens ficam só no banco SQLite privado; nada disso é impresso em stdout, logs, erros ou exibições JSON (URLs são ocultadas).
- **Arquivos privados em tudo**: raiz `0700`/DACL protegida, config `0600`, banco e laterais `0600`, segredos `0600`, pastas de mailbox `0700`/DACL protegida; checagem de dono/modo/ACL/link/hardlink é aplicada em toda leitura/escrita (`lib/cfg/secure_fs`), com recusa de symlink/junction/hardlink. Os instaladores põem a DACL protegida na raiz para os filhos herdarem.
- **Tokens do T3 com menor privilégio**: o token de leitura MCP só tem `orchestration:read` e só é enviado à origem loopback do T3; o token de operação tem `orchestration:read orchestration:operate`, é usado só para leituras/respostas no WebSocket, guarda o id de sessão para revogação e é rotacionado com confirmação (`renew-operate` valida o token novo antes de salvar/revogar).
- **Endpoint do T3 restrito a HTTP loopback**; saída webhook restrita a HTTPS (ou HTTP loopback para receptores locais); entrada `http_inbox` restrita a HTTPS; sem userinfo nas URLs.
- **TOTP e refs de uso único**: aprovação exige `ref`/`code` de uso único e (quando ligado) código TOTP de uso único, com comparações em tempo constante e bloqueio após falhas repetidas. Segredos TOTP são gerados/lidos só de arquivos privados e nunca vão para log.
- **Assinatura de webhook**: `standard-webhooks` usa HMAC-SHA256 sobre `webhook-id.timestamp.body` com chave `whsec_` e envia `webhook-signature: v1,...`; `bearer` envia `Authorization: Bearer`. Segredos vão ao curl pelo stdin de config (não no argv) e corpos vão por um arquivo temporário privado apagado depois.
- **Sem shell / comandos em allowlist**: comandos da mailbox nunca executam Python/shell; eles são comparados com uma allowlist fixa e executados por código nativo. Chamadas à CLI do T3 usam caminho absoluto, ambiente mínimo, sem shell, contenção por grupo de processos/Job Object, prazo, limite de saída, e o stdin da CLI recebe só a mensagem (`hellt3w`). Filhos são mortos junto com a árvore da ponte (Job Object no Windows).
- **Sem acesso ao banco do T3**: a ponte nunca abre o banco interno do T3; usa apenas as ferramentas MCP com o token de leitura e o único comando de escrita pelo WebSocket.
- **Fronteiras de outbox/inbox**: corpos de webhook e respostas de inbox têm limite de tamanho; o `http_inbox` só consulta enquanto um pedido aberto foi entregue; a mailbox recusa dono estranho, links, envelopes grandes/parciais/inválidos e ids duplicados.

Se você suspeitar que um segredo vazou: pare a ponte, revogue as sessões/tokens no T3 Code, rotacione os segredos de webhook/entrada e TOTP, apague o `ponte.sqlite` e os arquivos antigos de `secrets/` e suba de novo com credenciais novas.

## Licença e créditos

Este projeto é distribuído sob a **licença MIT**; veja [`LICENSE`](LICENSE).

Ele é escrito em **Blood** 0.0.23, da Anomaly: <https://github.com/anomalyco/blood> (MIT). O Blood **não vem incluído** neste repositório: os scripts de preparação (`ponte/preparar-unix.sh`, `ponte/preparar-windows.sh`) baixam o binário da release fixada e a árvore de código do commit fixado no momento do build (com verificação de SHA-256/commit), e as pastas locais de toolchain/código são ignoradas pelo git. A licença do Blood fica em [upstream `LICENSE`](https://github.com/anomalyco/blood/blob/v0.0.23/LICENSE) quando baixado (e em `ponte/toolchain-win/LICENSE`/`THIRD-PARTY-NOTICES.md` no toolchain baixado do Windows).

O T3 Code é um produto separado e não é incluído aqui. Este repositório não é afiliado nem endossado pelo T3 Code ou pela Anomaly; nomes do T3 Code são usados apenas para descrever a integração.
