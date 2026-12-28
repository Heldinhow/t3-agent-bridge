# Instalação da ponte Blood

Arquivos de exemplo para instalar a ponte (`ponte-blood`). Nada aqui é executado
automaticamente pelas provas.

## Conteúdo

- `config.example.json`: configuração `version: 2` com o bloco `http_api` no topo
  (`port: 8173`) e 3 canais de exemplo:
  1. `agent`, ligado, entrada `http_api` (o padrão para agente na mesma máquina
     que faz chamadas HTTP), saída webhook `canonical` com `bearer`;
  2. `inbox`, ligado, entrada `http_inbox`, saída webhook `max` com
     `standard-webhooks`;
  3. `folder`, desligado, entrada `command_folder` (para agente que só grava
     arquivos; caminho absoluto privado).
  Troque endereços, portas, caminhos, ids, formatos e nomes. No Windows,
  `paths.t3_cli` usa o lançador padrão `t3.cmd` do T3 Code (lido, nunca
  executado), por exemplo `C:/Users/<YOU>/.t3/bin/t3.cmd`; arquivos nativos
  absolutos (`.exe`/`.com`) também funcionam. Outros `.cmd` e todo `.bat` são
  recusados, e se o T3 Code mudar o formato do lançador aparece erro claro até
  atualizar a ponte. Caminhos de
  `command_folder` também precisam ser
  absolutos no sistema operacional (ex.: `<RAIZ>/commands/<id>` no macOS ou
  `<RAIZ>\commands\<id>` no Windows, ambos criados pelo instalador).
  O `http_api` só escuta em `127.0.0.1` e recusa outro `Host`; não há opção de
  endereço, proxy ou túnel.
- `com.ponte.blood.plist`: modelo de LaunchAgent do macOS, label própria
  `com.ponte.blood` (`RunAtLoad`, `KeepAlive`, `ThrottleInterval` 10, `Umask` 63,
  log em `ponte.log`). Os marcadores `__BIN__` e `__DATA__` são substituídos por
  `instalar-mac.sh`.
- `instalar-mac.sh`: cria a pasta de dados 0700, copia o binário e a configuração
  (sem sobrescrever configuração existente), gera o plist e carrega o LaunchAgent
  novo. Não altera nenhum outro LaunchAgent. Não roda `ponte create`: o banco
  precisa ser criado com o serviço parado (veja a seção macOS).
- `instalar-windows.ps1`: cria a pasta privada com DACL protegida (usuário atual,
  SYSTEM, Administrators), copia o binário para `bin\ponte.exe`, preserva
  `config.json` existente, roda `ponte create` (confere a pasta/config e cria
  `ponte.sqlite`) e registra a Tarefa Agendada `PonteBlood` no logon com
  reinício e log em `ponte.log`.

Documentação completa em
[`docs/pt-BR/installation.md`](../../docs/pt-BR/installation.md) e
[`docs/pt-BR/configuration.md`](../../docs/pt-BR/configuration.md); em inglês,
[`docs/en/installation.md`](../../docs/en/installation.md).

## Segredos (sempre 0600 no POSIX / DACL privada no Windows)

Ficam em `<raiz>/secrets/`, nunca no `config.json`:

- `<id>.output`: segredo do webhook de saída do canal `<id>`.
  - `auth: bearer`: um token em uma linha (`[A-Za-z0-9._~+/=-]`).
  - `auth: standard-webhooks`: `whsec_<base64>` (chave HMAC decodificada em base64).
- `<id>.input`: Bearer do canal `<id>`, usado pelo `http_api` (cabeçalho
  `Authorization: Bearer`) e pelo `http_inbox` (GET `?since=`). Para `http_api`
  precisa de **no mínimo 32 caracteres** e o mesmo valor não pode ser usado por
  dois canais `http_api` ligados (a ponte recusa a partida). Gere um valor por
  canal sem exibir na tela:
  - macOS: `umask 077; openssl rand -base64 32 > "$ROOT/secrets/agent.input"; chmod 600 "$ROOT/secrets/agent.input"`
  - Windows PowerShell: `$b = New-Object byte[] 32; [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b) | Set-Content -NoNewline -Encoding ascii "$Root\secrets\agent.input"`
- `<id>.totp`: segredo TOTP base32 (RFC 4648, 10–128 bytes decodificados; recomenda-se
  20 bytes aleatórios, 32 caracteres base32) para o cadastro local do autenticador do canal.
  O arquivo pode conter só o base32 com quebra de linha no fim.

Cadastro TOTP: com `channel.authenticator` ligado (padrão), aprovar exige o código de 6
dígitos e o `ref` do pedido; sem `<id>.totp` válido a aprovação falha
(`totp_not_enrolled`) e o canal só consegue negar; a ponte avisa
`RUN status=alert kind=totp_not_enrolled`. Gere o segredo (por exemplo 20 bytes aleatórios
em base32, ou via `totp.enroll_random(raiz, id)` do módulo `lib/totp`), grave em
`secrets/<id>.totp` com permissão privada e cadastre no aplicativo autenticador com
`totp.otpauth_uri(install_name, id, segredo)`. A entrada `command_folder` aceita TOTP
no envelope JSON novo (`t3.answer` com `ref` + `totp`); o formato argv antigo não tem
campo TOTP, então aprovar pelo argv antigo só funciona com `"authenticator": false`
explícito. Não há comando de produção de CLI para cadastrar TOTP; o cadastro é manual
(ou pelas funções do módulo `lib/totp`). O canal nunca imprime o segredo em log nem em
resposta.

## macOS

```sh
./instalar-mac.sh ../bridge/app/ponte ./config.json
```

O script instala em `~/Library/Application Support/ponte-blood` (ou
`PONTE_BLOOD_DATA`), copia o binário para `bin/ponte` e carrega
`~/Library/LaunchAgents/com.ponte.blood.plist` com `launchctl bootstrap`.
O LaunchAgent (`RunAtLoad`/`KeepAlive`) começa na hora, mas o script **não** cria o banco
e todo comando da ponte usa a mesma trava de instância do daemon. Depois de instalar,
pare o agente, crie o banco e os segredos, emita os dois tokens e verifique antes de subir
de novo:

```sh
ROOT="$HOME/Library/Application Support/ponte-blood"
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true
"$ROOT/bin/ponte" create "$ROOT"
# crie os segredos em "$ROOT/secrets" (inclusive <id>.input e <id>.totp) com permissão privada antes de subir de novo
"$ROOT/bin/ponte" login-mcp "$ROOT" --timeout-ms 300000
"$ROOT/bin/ponte" issue-operate "$ROOT" --home "$HOME" --t3-home "$HOME/.t3" --tmp "${TMPDIR:-/tmp}"
"$ROOT/bin/ponte" verify-stored "$ROOT"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
```

`--home`, `--t3-home` e `--tmp` podem ser omitidos: a ponte usa `HOME`/`USERPROFILE`,
`T3CODE_HOME` ou `<home>/.t3`, e `<raiz>/tmp` privado (flags explícitas mandam sempre).

Remoção:

```sh
launchctl bootout "gui/$(id -u)/com.ponte.blood"
rm -f ~/Library/LaunchAgents/com.ponte.blood.plist
# opcional: apagar ~/Library/Application Support/ponte-blood depois de revogar a sessão
# do T3 com a CLI do T3 (auth session list/revoke).
```

## Windows

```powershell
powershell -ExecutionPolicy Bypass -File .\instalar-windows.ps1 `
  -PonteExe ..\bridge\app\ponte.exe -Config .\config.json
```

A pasta padrão é `%LOCALAPPDATA%\ponte-blood` (`-Root` altera). O script cria a DACL
privada, copia o binário para `bin\ponte.exe`, preserva `config.json` se já existir, chama
`ponte.exe create <raiz>` e registra a tarefa `PonteBlood` no logon do usuário atual, com
reinício em falha e `cmd.exe /c` redirecionando a saída para `ponte.log`.
A tarefa é registrada para o logon, não é iniciada pelo instalador; crie os segredos e
emita os tokens antes de iniciá-la (`Start-ScheduledTask -TaskName PonteBlood`) ou do
próximo logon, enquanto ela estiver parada (senão a trava de instância recusa
`login-mcp`/`issue-operate` com `already_locked`). Rodar o instalador de novo numa raiz que já tem `ponte.sqlite` falha
porque `ponte create` recusa banco existente; para atualizar, pare a tarefa e substitua
`bin\ponte.exe`.
Remoção (os dados e a configuração ficam):

```powershell
powershell -ExecutionPolicy Bypass -File .\instalar-windows.ps1 -Uninstall -Root "$env:LOCALAPPDATA\ponte-blood"
```

Para revogar a sessão do T3, use a CLI do T3 (`auth session list` / `auth session revoke`)
e apague a pasta se quiser remover banco e segredos.
