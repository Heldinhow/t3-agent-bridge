# Instalação

[English](../en/installation.md) | [Português (Brasil)](installation.md)

Este guia instala a ponte na mesma máquina onde o T3 Code roda, cria os arquivos privados e emite os dois tokens do T3. A ponte foi testada no Windows x86_64 (Git Bash + PowerShell) e o Linux é coberto pelo CI; os passos para macOS estão incluídos mas ainda não foram verificados neste branch. Troque portas, caminhos, ids de canal e domínios `example.invalid` de exemplo pelos seus valores. Nunca coloque segredos reais em arquivos de configuração, commits ou chat.

## Requisitos

- **T3 Code** rodando localmente e alcançável em loopback (`http://127.0.0.1:<porta>` ou `http://localhost:<porta>`), com MCP `/mcp` (descoberta OAuth/PKCE e a extensão de eventos) e o WebSocket interno (`/ws?orchestrationProtocol=2`). A ponte nunca abre o banco do T3.
- **CLI do T3** em um caminho absoluto. No Windows, os comandos de thread aceitam o lançador padrão `t3.cmd` do T3 Code (lido, nunca executado); `.bat` e qualquer outro `.cmd` são recusados. Emitir e renovar token ainda exigem uma CLI do T3 nativa `.exe` ou `.com` (veja [operações](operations.md#limitações-conhecidas)).
- **Ferramentas de build** (não precisam existir com um binário pronto): `bash`, `git`, `curl`, `tar`, `sha256sum` ou `shasum`. Os scripts de preparação baixam o Blood 0.0.23, conferem o SHA-256 e clonam o commit fixado do fonte do Blood em pastas ignoradas; o Blood não está neste repositório.
- **Runtime**: `curl` em `/usr/bin/curl` no macOS/Linux ou `C:/Windows/System32/curl.exe` no Windows para webhooks e `http_inbox`.
- **Python 3** apenas para as suítes de teste.

## Clonar e compilar

```sh
git clone https://github.com/Heldinhow/t3-agent-bridge.git
cd t3-agent-bridge
```

Windows (Git Bash):

```sh
bash ponte/preparar-windows.sh
cd ponte/bridge
. ../env-win.sh
blood pkg lock
blood check
blood build --release app.main -o app/ponte.exe
```

macOS (bash):

```sh
bash ponte/preparar-unix.sh
cd ponte/bridge
. ../env.sh
blood pkg lock
blood check
blood build --release app.main -o app/ponte
```

O Linux usa os comandos de build do macOS com `ponte/preparar-unix.sh` e `ponte/env.sh`. Não há script de instalação para Linux: crie uma raiz privada você mesmo (`0700`), coloque um `config.json` privado (`0600`) nela, rode `ponte create <raiz>`, grave segredos e emita tokens com o daemon parado, depois rode `ponte run <raiz>` sob o seu supervisor.

## Arquivos e permissões

A raiz instalada (`<ROOT>`) contém:

- `config.json` — configuração (privada, `0600` no POSIX / DACL privada no Windows);
- `ponte.sqlite` (+ `-wal`, `-shm`, `-journal` quando presentes) — estado, tokens, cursores e uso de TOTP;
- `secrets/` — arquivos de segredo privados (abaixo);
- `bin/` — o binário instalado (instaladores);
- `journal/` — diário durável de comandos, criado e mantido privado pelo daemon;
- `tmp/` — pasta temporária privada criada pelo daemon quando `--tmp` é omitido;
- `commands/` — pasta pai criada pelos instaladores como sugestão para entradas `command_folder`;
- `ponte.log` — log do daemon gravado pelo serviço instalado.

No POSIX a raiz, `secrets/`, as pastas de comandos e os arquivos precisam ter dono do usuário atual, sem bits de grupo/outros (`0700` para pastas, `0600` para arquivos), sem symlinks em nenhum ponto do caminho e sem hardlinks para arquivos de segredo/banco. O daemon também aplica `umask 077`. No Windows o instalador põe uma DACL protegida em `<ROOT>` (somente usuário atual, SYSTEM, Administrators) e os filhos herdam; os arquivos precisam ser regulares dentro de `<ROOT>\secrets`, sem reparse points/junctions/symlinks e sem ACEs allow extras. A ponte recusa permissões frouxas em vez de ignorá-las.

## Configuração

Comece por [`ponte/instalacao/config.example.json`](../../ponte/instalacao/config.example.json), edite para a sua máquina e salve como `<ROOT>/config.json`. O exemplo tem três canais: `agent` com `http_api`, `inbox` com `http_inbox` e `folder`, desligado, com `command_folder`. Referência completa dos campos: [configuração](configuration.md). Mantenha os domínios de exemplo (`example.invalid`) apenas na documentação, nunca como endpoints reais dos quais você depende.

Escolha da entrada do canal:

- **Mesma máquina e o agente faz chamadas HTTP** — use `http_api` (padrão). A ponte escuta só em `127.0.0.1` e confere o cabeçalho `Host` (`127.0.0.1:<porta>` ou `localhost:<porta>`); proxy reverso ou túnel que muda o `Host` recebe 403. Proxy e túnel não foram validados e não são suportados.
- **Mesma máquina e o agente só grava arquivos** — use `command_folder` com um caminho privado absoluto, de preferência `<ROOT>/commands/<id>`.
- **Agente em outra máquina** — use `http_inbox` com uma URL HTTPS exposta pelo seu serviço externo.

## Segredos

Arquivos de segredo ficam em `<ROOT>/secrets/`. Não coloque segredos no `config.json`; chaves com `token`, `secret`, `password` ou `bearer` no nome são recusadas. Nunca imprima um segredo: gere direto no arquivo e confira apenas existência, permissões e formato.

| Arquivo | Usado por | Formato |
| --- | --- | --- |
| `<id>.output` | saída webhook do canal `<id>` | `bearer`: uma linha com token `[A-Za-z0-9._~+/=-]`; `standard-webhooks`: `whsec_<base64>`. Máx. 16384 bytes. |
| `<id>.input` | Bearer do `http_api` e `http_inbox` do canal `<id>` | uma linha com token `[A-Za-z0-9._~+/=-]`, máx. 16384 bytes. Para `http_api` precisa ter **no mínimo 32 caracteres** e ser **único por canal** (dois canais `http_api` ligados com o mesmo segredo impedem a partida). |
| `<id>.totp` | autenticador TOTP do canal `<id>` | Base32 RFC 4648 (comprimento decodificado 10–128 bytes; recomenda-se 20 bytes aleatórios = 32 caracteres Base32), padding/quebra de linha opcionais. |

Gere `<id>.input` sem exibir na tela (use arquivo e valor diferentes para cada canal):

macOS:

```sh
umask 077
openssl rand -base64 32 > "$ROOT/secrets/agent.input"
chmod 600 "$ROOT/secrets/agent.input"
```

Windows PowerShell:

```powershell
$bytes = New-Object byte[] 32
[System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
[Convert]::ToBase64String($bytes) | Set-Content -NoNewline -Encoding ascii "$Root\secrets\agent.input"
```

Segredo de saída webhook (um valor por canal de saída):

```sh
umask 077
openssl rand -base64 32 > "$ROOT/secrets/agent.output"
chmod 600 "$ROOT/secrets/agent.output"
```

Para `standard-webhooks`, grave `whsec_<chave base64>` em `<id>.output`: gere 32 bytes aleatórios, codifique em Base64 e prefixe `whsec_`. Para `http_inbox` o mesmo token de `<id>.input` é enviado como `Authorization: Bearer <token>` no GET de consulta.

### Cadastro TOTP

Não há comando de produção de CLI que cadastre TOTP. Quando `authenticator` é `true` (padrão), aprovar exige um código TOTP de 6 dígitos mais o `ref` do pedido; sem `<id>.totp` válido o daemon registra `RUN status=alert kind=totp_not_enrolled count=<n>` e aprovações falham com `totp_not_enrolled` (negar continua funcionando; negar nunca exige TOTP). A biblioteca `ponte/bridge/lib/totp` tem `generate_secret()`, `enroll_random(root, id)`, `enroll_with_secret(root, id, raw)`, `load_secret(root, id)` e `otpauth_uri(issuer, account, secret)`.

Gere um segredo Base32 sem exibir e grave no arquivo privado:

```sh
umask 077
python3 -c 'import base64,secrets,sys; sys.stdout.write(base64.b32encode(secrets.token_bytes(20)).decode()+"\n")' > "$ROOT/secrets/agent.totp"
chmod 600 "$ROOT/secrets/agent.totp"
```

Cadastre o mesmo segredo no aplicativo autenticador com este formato de URI:

```text
otpauth://totp/<INSTALLATION_NAME>:<CHANNEL_ID>?secret=<BASE32>&issuer=<INSTALLATION_NAME>&algorithm=SHA1&digits=6&period=30
```

Regras TOTP: HMAC-SHA1, 6 dígitos, passo de 30 s, janela aceita ±1 passo, uso único por canal por passo (`totp_reused`), 5 códigos errados em 15 minutos bloqueiam aprovações naquele canal por 15 minutos (`totp_locked`).

No Windows, crie os arquivos de segredo diretamente dentro de `<ROOT>\secrets` para herdarem a DACL protegida; não mova arquivos de uma pasta com outra ACL. Confira permissões com `icacls "$Root\secrets"`; no POSIX use `ls -ld "$ROOT" "$ROOT/secrets"` (esperado `drwx------`) e `ls -l "$ROOT/secrets"` (esperado `-rw-------`). Confira o formato sem imprimir o valor, por exemplo `test -s <arquivo>` e `grep -Eq '^[A-Za-z0-9._~+/=-]+$' <arquivo>`.

## Instalação no Windows

Rode do PowerShell na raiz do repositório:

```powershell
powershell -ExecutionPolicy Bypass -File .\ponte\instalacao\instalar-windows.ps1 `
  -PonteExe .\ponte\bridge\app\ponte.exe `
  -Config .\ponte\instalacao\config.json
```

Raiz padrão: `%LOCALAPPDATA%\ponte-blood` (`-Root` altera). O instalador cria a raiz e subpastas com DACL protegida, copia o binário para `bin\ponte.exe`, copia `config.json` só se não existir, roda `ponte.exe create <raiz>` e registra a Tarefa Agendada de logon `PonteBlood` (reinício em falha, saída em `ponte.log`). Ele **não** inicia a tarefa.

Ordem com a trava: todo comando pega `<ROOT>/.lock`; enquanto o daemon roda, todos os outros comandos da ponte falham com `already_locked`. Mantenha a tarefa parada até o setup terminar:

```powershell
$ROOT = Join-Path $env:LOCALAPPDATA "ponte-blood"
Stop-ScheduledTask -TaskName PonteBlood -ErrorAction SilentlyContinue

# 1. Grave os segredos em "$ROOT\secrets" (inclusive <id>.input e <id>.totp).
# 2. Emita e verifique os dois tokens com a tarefa parada.
& "$ROOT\bin\ponte.exe" login-mcp $ROOT --timeout-ms 300000
& "$ROOT\bin\ponte.exe" issue-operate $ROOT
& "$ROOT\bin\ponte.exe" verify-stored $ROOT

# 3. Inicie o serviço somente depois que verify-stored passar.
Start-ScheduledTask -TaskName PonteBlood
Get-Content "$ROOT\ponte.log" -Tail 20
```

Rodar `instalar-windows.ps1` de novo numa raiz que já tem `ponte.sqlite` falha porque `ponte create` recusa banco existente. Para atualizar, pare a tarefa e substitua `bin\ponte.exe` (veja [operações](operations.md#atualizar)).

## Instalação no macOS

```sh
cd ponte/instalacao
./instalar-mac.sh ../bridge/app/ponte ./config.json
cd ../..
```

O script cria `~/Library/Application Support/ponte-blood` (ou `$PONTE_BLOOD_DATA`), copia binário/config sem sobrescrever `config.json` existente, escreve `~/Library/LaunchAgents/com.ponte.blood.plist` e faz bootstrap imediato do LaunchAgent (`RunAtLoad` + `KeepAlive`). Ele **não** roda `ponte create`. Como o daemon segura a trava de instância enquanto roda, pare-o antes, termine o setup e carregue de novo:

```sh
ROOT="$HOME/Library/Application Support/ponte-blood"

# 1. Pare o LaunchAgent para nenhum daemon segurar a trava.
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true

# 2. Crie o banco (config.json já precisa estar em $ROOT).
"$ROOT/bin/ponte" create "$ROOT"

# 3. Grave os segredos em "$ROOT/secrets" (inclusive <id>.input e <id>.totp).

# 4. Emita e verifique os tokens com o serviço parado.
"$ROOT/bin/ponte" login-mcp "$ROOT" --timeout-ms 300000
"$ROOT/bin/ponte" issue-operate "$ROOT"
"$ROOT/bin/ponte" verify-stored "$ROOT"

# 5. Inicie o LaunchAgent de novo.
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
tail -n 20 "$ROOT/ponte.log"
```

`--home`, `--t3-home` e `--tmp` são opcionais: quando omitidos, a ponte resolve `HOME`/`USERPROFILE`, `T3CODE_HOME` ou `<home>/.t3`, e `<ROOT>/tmp` (criado privado, modo 0700). Flags explícitas sempre vencem os padrões. Se editar `config.json` ou segredos depois, faça bootout do agente, altere e faça bootstrap de novo; reiniciar é necessário para mudanças de canal/segredo. O estado persistente de pausa de canal fica no banco e não é limpo por reinício.

## Tokens do T3

Dois tokens ficam em `ponte.sqlite`:

| Token | Escopo | Obtido por | Usado para |
| --- | --- | --- | --- |
| `mcp-read` | `orchestration:read` | `ponte login-mcp <raiz>` | streams de eventos MCP, lista/leitura de threads |
| `t3-operate` | `orchestration:read orchestration:operate` | `ponte issue-operate <raiz>` | pedidos pendentes, aprovações/respostas pelo WebSocket do T3 |

`login-mcp` faz OAuth 2.0 Authorization Code + PKCE (S256) contra os endpoints de loopback do T3, imprime `AUTH_URL <url>` (não abre navegador) e espera o callback em `127.0.0.1:<efêmera>/callback`; abra a URL no navegador na mesma máquina e aprove. O sucesso imprime `LOGIN_OK ...` e `SAVE_OK kind=mcp`. A validade vem da resposta do T3; não há refresh token armazenado, então renovar significa fazer login de novo.

`issue-operate` executa `paths.t3_cli` com ambiente mínimo (`HOME`, `T3CODE_HOME`, pasta temporária, sem `PATH` do usuário no POSIX) e o equivalente a `t3 auth session issue --scope orchestration:read --scope orchestration:operate --ttl 90d --label <nome> --subject <nome> --token-only`. No sucesso imprime `SAVE_OK kind=operate`; sessões existentes para o mesmo subject/label são listadas como `ORPHANS ...` e não são revogadas automaticamente. `--prazo-ms <ms>` muda o timeout da CLI (padrão 30000) e `--name <sessão>` sobrepõe o rótulo/subject da sessão (padrão `installation.name`).

`verify-stored` confere os dois tokens ao vivo contra o T3 e imprime `VERIFY mcp=Accepted operate=Accepted operate_ws=ok` no sucesso; senão sai diferente de zero com `verify_failed`. O daemon precisa de um token `mcp-read` não vencido (senão sai com `mcp_token_missing`). Um `t3-operate` ausente/vencido não derruba o daemon: ele registra `RUN status=alert kind=operate_token reason=missing|expired`, avisos continuam saindo, e comandos que precisam de operação falham com `no_token` (ou `NO_TOKEN` no caminho argv antigo).

No Windows com só `t3.cmd`, `t3.start`/`t3.send` funcionam pelo lançador, mas `issue-operate` e `renew-operate` ainda falham com `ERROR kind=token_error detail=spawn: caminho da CLI invalido ou nao absoluto`; não há wrapper neste repositório nem CLI para importar token emitido fora. Avisos por webhook e `login-mcp` continuam funcionando; sem token de operação, aprovações, respostas, `t3.pending` e `verify-stored` pela ponte não funcionam.

## Checklist da primeira partida

1. `config.json` está privado e válido; `paths.t3_cli` é um caminho absoluto da CLI do T3 (um executável nativo ou o lançador padrão `t3.cmd` no Windows).
2. Todo canal ligado tem os segredos necessários: `<id>.output` para webhook, `<id>.input` para `http_api`/`http_inbox` (32+ caracteres e único para `http_api`), `<id>.totp` quando `authenticator` é true.
3. `ponte create <raiz>` rodou uma vez.
4. `verify-stored <raiz>` imprimiu tudo aceito/ok com o serviço parado.
5. Inicie o serviço e confira em `ponte.log` `RUN_OK channels=<n> command_folder=<n> inbox=<n> http_api=<0|1>` e linhas periódicas `RUN facts=... queued=... streams=... uptime_s=...`. Com `http_api=1` a porta está ligada em `127.0.0.1`; se a porta estiver ocupada o daemon sai com `ERROR kind=http_api_port detail=...`. Segredos de `http_api` ausentes/curtos/repetidos saem com `ERROR kind=http_api_secret ...`.
