# Instalação da ponte Blood

Arquivos de exemplo para instalar o canal novo (`ponte-blood`).
Nada aqui é executado automaticamente pelas provas.

## Conteúdo

- `config.example.json`: configuração `version: 2` com 3 canais de exemplo
  (Muse por command_folder + webhook no formato `muse`; Max com `http_inbox` + `standard-webhooks`
  no formato `max`; um canal desligado). Troque endereços, caminhos e nomes.
  No Windows, `paths.t3_cli` precisa ser um executável nativo absoluto (`.exe`/`.com`);
  `.cmd`/`.bat` são recusados. Caminhos de command_folder também precisam ser absolutos no sistema.
- `com.ponte.blood.plist`: modelo de LaunchAgent do macOS, label própria `com.ponte.blood`
  (`RunAtLoad`, `KeepAlive`, `ThrottleInterval` 10, `Umask` 63, log em `ponte.log`).
  Os marcadores `__BIN__` e `__DATA__` são substituídos por `instalar-mac.sh`.
- `instalar-mac.sh`: cria a pasta de dados 0700, copia o binário e a configuração (sem
  sobrescrever configuração existente), gera o plist e carrega o LaunchAgent novo.
  Não altera nenhum outro LaunchAgent. Não roda `ponte create`: o banco precisa ser
  criado com o serviço parado (veja a seção macOS).
- `instalar-windows.ps1`: cria a pasta privada com DACL protegida (usuário atual, SYSTEM,
  Administrators), copia o binário para `bin\ponte.exe`, preserva `config.json` existente,
  roda `ponte create` (confere a pasta/config e cria `ponte.sqlite`) e registra a Tarefa
  Agendada `PonteBlood` no logon com reinício e log em `ponte.log`.

## Segredos (sempre 0600 no POSIX / DACL privada no Windows)

Ficam em `<raiz>/secrets/`, nunca no `config.json`:

- `<id>.output`: segredo do webhook de saída do canal `<id>`.
  - `auth: bearer`: um token em uma linha (`[A-Za-z0-9._~+/=-]`).
  - `auth: standard-webhooks`: `whsec_<base64>` (chave HMAC decodificada em base64).
- `<id>.input`: Bearer de leitura do `http_inbox` do canal `<id>` (GET `?since=`).
- `<id>.totp`: segredo TOTP base32 (RFC 4648, 10–128 bytes decodificados; recomenda-se
  20 bytes aleatórios, 32 caracteres base32) para o cadastro local do autenticador do canal.
  O arquivo pode conter só o base32 com quebra de linha no fim.

Cadastro TOTP: com `channel.authenticator` ligado (padrão), aprovar exige o código de 6
dígitos e o `ref`/`code` do pedido; sem `<id>.totp` válido a aprovação falha
(`TOTP_NOT_ENROLLED`) e o canal só consegue negar; a ponte avisa
`RUN status=alert kind=totp_not_enrolled`. Gere o segredo (por exemplo 20 bytes aleatórios
em base32, ou via `totp.enroll_random(raiz, id)` do módulo `lib/totp`), grave em
`secrets/<id>.totp` com permissão privada e cadastre no aplicativo autenticador com
`totp.otpauth_uri(install_name, id, segredo)`. A entrada `command_folder` não tem campo TOTP no
envelope, então aprovar pelo command_folder só funciona com `"authenticator": false` explícito
(como no canal Muse de instalação); negar continua funcionando com o autenticador ligado.
Não há comando de produção de CLI para cadastrar TOTP; o cadastro é manual (ou pelas
funções do módulo `lib/totp`). O canal nunca imprime o segredo em log nem em resposta.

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
# crie os segredos em "$ROOT/secrets" (inclusive <id>.totp) com permissão privada antes de subir de novo
"$ROOT/bin/ponte" login-mcp "$ROOT" --timeout-ms 300000
"$ROOT/bin/ponte" issue-operate "$ROOT" --home "$HOME" --t3-home "$HOME/.t3" --tmp "${TMPDIR:-/tmp}"
"$ROOT/bin/ponte" verify-stored "$ROOT"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
```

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
