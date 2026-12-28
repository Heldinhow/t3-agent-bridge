# Installation

[English](installation.md) | [Português (Brasil)](../pt-BR/installation.md)

This guide installs the bridge on the same machine where T3 Code runs, creates the private files and issues the two T3 tokens. The bridge has been tested on Windows x86_64 (Git Bash + PowerShell) and Linux is covered by CI; macOS step-by-step instructions are included but are not verified yet in this branch. Replace example ports, paths, channel ids and `example.invalid` domains with your own values. Never put real secrets in configuration files, commits or chat.

## Requirements

- **T3 Code** running locally and reachable on loopback (`http://127.0.0.1:<port>` or `http://localhost:<port>`), with MCP `/mcp` (OAuth discovery/PKCE and the events extension) and the internal WebSocket (`/ws?orchestrationProtocol=2`). The bridge never opens T3's database.
- **T3 CLI** at an absolute path. On Windows, thread commands accept the default T3 Code `t3.cmd` launcher (read, never run); `.bat` and any other `.cmd` are refused. Token issuance and renewal still require a native `.exe` or `.com` T3 CLI (see [operations](operations.md#known-limitations)).
- **Build tools** (not needed with a prebuilt binary): `bash`, `git`, `curl`, `tar`, `sha256sum` or `shasum`. The prepare scripts download Blood 0.0.23, verify its SHA-256 and clone the pinned Blood source commit into ignored folders; Blood is not included in this repository.
- **Runtime**: `curl` at `/usr/bin/curl` on macOS/Linux or `C:/Windows/System32/curl.exe` on Windows for webhooks and `http_inbox`.
- **Python 3** only for the test suites.

## Clone and build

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

Linux uses the macOS build commands with `ponte/preparar-unix.sh` and `ponte/env.sh`. There is no installer script for Linux: create a private root yourself (`0700`), put a private `config.json` (`0600`) in it, run `ponte create <root>`, write secrets and issue tokens while the daemon is stopped, then run `ponte run <root>` under your own supervisor.

## Files and permissions

The installed root (`<ROOT>`) contains:

- `config.json` — configuration (private, `0600` on POSIX / private DACL on Windows);
- `ponte.sqlite` (+ `-wal`, `-shm`, `-journal` when present) — state, tokens, cursors and TOTP usage;
- `secrets/` — private secret files (below);
- `bin/` — the installed binary (installers);
- `journal/` — durable command journal, created and kept private by the daemon;
- `tmp/` — private temporary directory created by the daemon when `--tmp` is omitted;
- `commands/` — parent folder created by the installers as a suggestion for `command_folder` inputs;
- `ponte.log` — daemon log written by the installed service.

On POSIX the root, `secrets/`, command-folder directories and files must be owned by the current user with no group/other bits (`0700` for folders, `0600` for files), no symlinks anywhere in the path and no hardlinks for secret/database files. The daemon also sets `umask 077`. On Windows the installer puts a protected DACL on `<ROOT>` (current user, SYSTEM, Administrators only) and children inherit it; files must be regular files inside `<ROOT>\secrets` with no reparse points/junctions/symlinks and no extra allow ACEs. The bridge refuses loose permissions instead of ignoring them.

## Configuration

Start from [`ponte/instalacao/config.example.json`](../../ponte/instalacao/config.example.json), edit it for your machine and save it as `<ROOT>/config.json`. The example has three channels: `agent` with `http_api`, `inbox` with `http_inbox`, and a disabled `folder` with `command_folder`. Full field reference: [configuration](configuration.md). Keep the example domains (`example.invalid`) only in documentation, never as real endpoints you rely on.

Channel input choice:

- **Same machine and the agent can make HTTP calls** — use `http_api` (default). The bridge listens only on `127.0.0.1` and checks the `Host` header (`127.0.0.1:<port>` or `localhost:<port>`); a reverse proxy or tunnel that changes `Host` receives 403. Proxies and tunnels were not validated and are not supported.
- **Same machine and the agent can only write files** — use `command_folder` with an absolute private path, preferably `<ROOT>/commands/<id>`.
- **Agent on another machine** — use `http_inbox` with an HTTPS URL that your external service exposes.

## Secrets

Secret files live in `<ROOT>/secrets/`. Do not put secrets in `config.json`; keys whose names contain `token`, `secret`, `password` or `bearer` are rejected. Never print a secret: generate it straight into the file and check only existence, permissions and format.

| File | Used by | Format |
| --- | --- | --- |
| `<id>.output` | webhook output of channel `<id>` | `bearer`: one token line `[A-Za-z0-9._~+/=-]`; `standard-webhooks`: `whsec_<base64>`. Max 16384 bytes. |
| `<id>.input` | `http_api` and `http_inbox` Bearer for channel `<id>` | one token line `[A-Za-z0-9._~+/=-]`, max 16384 bytes. For `http_api` it must have **at least 32 characters** and must be **unique per channel** (two enabled `http_api` channels with the same secret prevent startup). |
| `<id>.totp` | TOTP authenticator of channel `<id>` | Base32 RFC 4648 (decoded length 10–128 bytes; 20 random bytes = 32 Base32 characters recommended), optional padding/newline. |

Generate `<id>.input` without displaying it (use a different file and value for every channel):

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

Webhook output secret (one value per output channel):

```sh
umask 077
openssl rand -base64 32 > "$ROOT/secrets/agent.output"
chmod 600 "$ROOT/secrets/agent.output"
```

For `standard-webhooks`, write `whsec_<base64 key>` in `<id>.output` instead: generate 32 random bytes, Base64-encode them and prefix `whsec_`. For `http_inbox` the same `<id>.input` token is sent as `Authorization: Bearer <token>` on the poll GET.

### TOTP enrollment

There is no production CLI command that enrolls TOTP. When `authenticator` is `true` (default), approving requires a 6-digit TOTP code plus the request `ref`; without a valid `<id>.totp` the daemon logs `RUN status=alert kind=totp_not_enrolled count=<n>` and approvals fail with `totp_not_enrolled` (deny still works; deny never requires TOTP). The library `ponte/bridge/lib/totp` has `generate_secret()`, `enroll_random(root, id)`, `enroll_with_secret(root, id, raw)`, `load_secret(root, id)` and `otpauth_uri(issuer, account, secret)`.

Generate a Base32 secret without displaying it and write it to the private file:

```sh
umask 077
python3 -c 'import base64,secrets,sys; sys.stdout.write(base64.b32encode(secrets.token_bytes(20)).decode()+"\n")' > "$ROOT/secrets/agent.totp"
chmod 600 "$ROOT/secrets/agent.totp"
```

Add the same secret to your authenticator app using this URI format:

```text
otpauth://totp/<INSTALLATION_NAME>:<CHANNEL_ID>?secret=<BASE32>&issuer=<INSTALLATION_NAME>&algorithm=SHA1&digits=6&period=30
```

TOTP rules: HMAC-SHA1, 6 digits, 30 s step, accepted window ±1 step, single-use per channel per step (`totp_reused`), 5 failed codes within 15 minutes lock approvals on that channel for 15 minutes (`totp_locked`).

On Windows, create secret files directly inside `<ROOT>\secrets` so they inherit the protected DACL; do not move files in from a folder with a different ACL. Check permissions with `icacls "$Root\secrets"`; on POSIX use `ls -ld "$ROOT" "$ROOT/secrets"` (expect `drwx------`) and `ls -l "$ROOT/secrets"` (expect `-rw-------`). Check format without printing values, e.g. `test -s <file>` and `grep -Eq '^[A-Za-z0-9._~+/=-]+$' <file>`.

## Windows installation

Run from PowerShell at the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File .\ponte\instalacao\instalar-windows.ps1 `
  -PonteExe .\ponte\bridge\app\ponte.exe `
  -Config .\ponte\instalacao\config.json
```

Default root: `%LOCALAPPDATA%\ponte-blood` (`-Root` changes it). The installer creates the root and subfolders with a protected DACL, copies the binary to `bin\ponte.exe`, copies `config.json` only if it does not exist, runs `ponte.exe create <root>` and registers the logon Scheduled Task `PonteBlood` (restart on failure, output to `ponte.log`). It does **not** start the task.

Order with the lock: every command takes `<ROOT>/.lock`; while the daemon runs, all other bridge commands fail with `already_locked`. Keep the task stopped until setup is complete:

```powershell
$ROOT = Join-Path $env:LOCALAPPDATA "ponte-blood"
Stop-ScheduledTask -TaskName PonteBlood -ErrorAction SilentlyContinue

# 1. Write secrets into "$ROOT\secrets" (including <id>.input and <id>.totp).
# 2. Issue and verify the two tokens while the task is stopped.
& "$ROOT\bin\ponte.exe" login-mcp $ROOT --timeout-ms 300000
& "$ROOT\bin\ponte.exe" issue-operate $ROOT
& "$ROOT\bin\ponte.exe" verify-stored $ROOT

# 3. Start the service only after verify-stored succeeds.
Start-ScheduledTask -TaskName PonteBlood
Get-Content "$ROOT\ponte.log" -Tail 20
```

Re-running `instalar-windows.ps1` on a root that already has `ponte.sqlite` fails because `ponte create` refuses an existing database. To update, stop the task and replace `bin\ponte.exe` (see [operations](operations.md#update)).

## macOS installation

```sh
cd ponte/instalacao
./instalar-mac.sh ../bridge/app/ponte ./config.json
cd ../..
```

The script creates `~/Library/Application Support/ponte-blood` (or `$PONTE_BLOOD_DATA`), copies the binary/config without overwriting an existing `config.json`, writes `~/Library/LaunchAgents/com.ponte.blood.plist` and bootstraps the LaunchAgent immediately (`RunAtLoad` + `KeepAlive`). It does **not** run `ponte create`. Because the daemon holds the instance lock while running, stop it first, finish setup, then load it again:

```sh
ROOT="$HOME/Library/Application Support/ponte-blood"

# 1. Stop the LaunchAgent so no daemon holds the lock.
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true

# 2. Create the database (config.json must already be in $ROOT).
"$ROOT/bin/ponte" create "$ROOT"

# 3. Write secrets in "$ROOT/secrets" (including <id>.input and <id>.totp).

# 4. Issue and verify the tokens while the service is stopped.
"$ROOT/bin/ponte" login-mcp "$ROOT" --timeout-ms 300000
"$ROOT/bin/ponte" issue-operate "$ROOT"
"$ROOT/bin/ponte" verify-stored "$ROOT"

# 5. Start the LaunchAgent again.
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
tail -n 20 "$ROOT/ponte.log"
```

`--home`, `--t3-home` and `--tmp` are optional: when omitted, the bridge resolves `HOME`/`USERPROFILE`, `T3CODE_HOME` or `<home>/.t3`, and `<ROOT>/tmp` (created private, mode 0700). Explicit flags always override the defaults. If you edit `config.json` or secrets later, bootout the agent, make the change and bootstrap it again; restarting is required for channel/secret changes. Persistent channel pause state is stored in the database and is not cleared by a restart.

## T3 tokens

Two tokens are stored in `ponte.sqlite`:

| Token | Scope | Obtained by | Used for |
| --- | --- | --- | --- |
| `mcp-read` | `orchestration:read` | `ponte login-mcp <root>` | MCP event streams, thread list/read |
| `t3-operate` | `orchestration:read orchestration:operate` | `ponte issue-operate <root>` | pending requests, approvals/answers over the T3 WebSocket |

`login-mcp` runs OAuth 2.0 Authorization Code + PKCE (S256) against T3's loopback endpoints, prints `AUTH_URL <url>` (it does not open a browser) and waits for the callback on `127.0.0.1:<ephemeral>/callback`; open the URL in a browser on the same machine and approve. Success prints `LOGIN_OK ...` and `SAVE_OK kind=mcp`. The token lifetime comes from T3; no refresh token is stored, so renewal means logging in again.

`issue-operate` runs `paths.t3_cli` with a minimal environment (`HOME`, `T3CODE_HOME`, temporary directory, no user `PATH` on POSIX) and the equivalent of `t3 auth session issue --scope orchestration:read --scope orchestration:operate --ttl 90d --label <name> --subject <name> --token-only`. On success it prints `SAVE_OK kind=operate`; existing sessions for the same subject/label are listed as `ORPHANS ...` and not revoked automatically. `--prazo-ms <ms>` changes the CLI timeout (default 30000) and `--name <session>` overrides the session label/subject (default `installation.name`).

`verify-stored` checks both tokens live against T3 and prints `VERIFY mcp=Accepted operate=Accepted operate_ws=ok` on success; otherwise it exits non-zero with `verify_failed`. The daemon needs an unexpired `mcp-read` token (it exits with `mcp_token_missing` otherwise). A missing/expired `t3-operate` does not stop the daemon: it logs `RUN status=alert kind=operate_token reason=missing|expired`, notices still flow, and commands that need operate fail with `no_token` (or `NO_TOKEN` in the legacy argv path).

On Windows with only `t3.cmd`, `t3.start`/`t3.send` work through the launcher, but `issue-operate` and `renew-operate` still fail with `ERROR kind=token_error detail=spawn: caminho da CLI invalido ou nao absoluto`; there is no wrapper in this repository and no CLI to import an externally issued token. Webhook notices and `login-mcp` still work; without the operation token bridge-side approvals, answers, `t3.pending` and `verify-stored` cannot work.

## First start checklist

1. `config.json` is private and valid; `paths.t3_cli` is an absolute T3 CLI path (a native executable, or the default `t3.cmd` launcher on Windows).
2. Every enabled channel has its required secrets: `<id>.output` for webhook, `<id>.input` for `http_api`/`http_inbox` (32+ chars and unique for `http_api`), `<id>.totp` when `authenticator` is true.
3. `ponte create <root>` ran once.
4. `verify-stored <root>` printed all accepted/ok while the service was stopped.
5. Start the service and check `ponte.log` for `RUN_OK channels=<n> command_folder=<n> inbox=<n> http_api=<0|1>` and periodic `RUN facts=... queued=... streams=... uptime_s=...` lines. For `http_api=1` the port is bound on `127.0.0.1`; if the port is busy the daemon exits with `ERROR kind=http_api_port detail=...`. Missing/short/duplicate `http_api` secrets exit with `ERROR kind=http_api_secret ...`.
