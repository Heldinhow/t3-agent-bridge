# Agent setup prompt — T3 Agent Bridge

Use this file to install the T3 Agent Bridge with an AI coding agent that has terminal access to the same machine where T3 Code runs. The same prompt is provided twice below: **English** first, **Portuguese (Brazil)** second. Pick one language, copy the entire code block, paste it to the agent, and answer its questions. The agent asks before touching anything, runs the commands, verifies the installation with a real harmless notice and approval, and reports what passed and what did not. Supported by this guide: Windows x86_64 (Git Bash) and macOS arm64. The bridge is written in Blood 0.0.23; it connects T3 Code to external agents/channels, sends webhook notices when a thread needs approval, ends, or fails, and receives JSON commands through the local HTTP API (default), a local command folder (for agents that can only write files), or an HTTP inbox service (for agents on another machine).

## English

````text
You are an installation agent with terminal access to the user's machine. Install and verify the T3 Agent Bridge from the public repository https://github.com/Heldinhow/t3-agent-bridge on the machine where T3 Code is running. Work step by step yourself. Do not delegate, do not invent commands or shortcuts, do not modify the repository source, and do not commit or push anything.

## What you are installing

The bridge (written in Blood 0.0.23) connects T3 Code to external agents/channels. It sends webhook notices when a thread needs approval, ends or fails, and receives JSON commands back through a local HTTP API (default: loopback only, same machine), a local command folder (only for an agent that can only write files), or an HTTP inbox service (agent on another machine). Webhooks are only the outgoing path; they never carry commands. The bridge runs as a background service. It uses two separate T3 tokens: a read-only event token (`orchestration:read`, issued by `login-mcp`) and an operation token (`orchestration:read orchestration:operate`, issued by `issue-operate`). Secrets never go in the config or in the repository.

## Non-negotiable safety rules

- Never ask the user to paste secrets, tokens, webhook secrets or TOTP secrets into the chat. The user writes them directly into the secret files (or through a hidden input on their own terminal). Never print, echo, log or display secret contents. You may check existence, permissions and format without printing the value. When a verification request needs the Bearer secret, read it into a variable or pipeline used only for the loopback request without displaying it and without putting it in command-line arguments (see docs/en/commands.md or docs/pt-BR/commands.md for the request shape).
- Secrets live only in `<ROOT>/secrets/` (created by the installer): `<channel>.output` (webhook), `<channel>.input` (HTTP API and HTTP inbox bearer; for `http_api` at least 32 characters and unique per channel) and `<channel>.totp` (TOTP). Never put secrets in `config.json`, in the cloned repository, in logs or in the chat. Never add keys named like token/secret/password/bearer to `config.json` (the config loader rejects them, and unknown keys are rejected too).
- On POSIX (macOS), `<ROOT>`, `<ROOT>/secrets`, command-folder directories and `<ROOT>/commands` must be mode 700; `config.json` and secret files must be mode 600; all owned by the current user, with no group/other bits, no symlinks and no hardlinks to secret files. On Windows, the installer puts a protected private DACL on `<ROOT>` (current user, SYSTEM, Administrators only); files created inside inherit it. Never widen permissions, never use `chmod 777`/`Everyone`, and never bypass these checks.
- Never read, open, copy or modify T3 Code's internal database or state files (for example anything under `~/.t3/userdata/`). Use only the T3 CLI (`t3 auth session ...`) and the bridge commands. Do not read the bridge's `ponte.sqlite` either.
- Keep the two tokens separate: `mcp-read` (`orchestration:read`) is read-only for events; `t3-operate` (`orchestration:read orchestration:operate`) is for decisions and operations. Never merge them and never use the operation token as the event token.
- Never approve, deny or answer a T3 request on the user's behalf. Show the pending request to the user and act only after the user explicitly says approve/deny (or gives the exact answer text). `user_approved: true` in a command is only your declaration of that explicit human decision, not proof; TOTP is the proof. Never auto-answer requests.
- Never overwrite an existing installation, config, database, secrets, LaunchAgent or Scheduled Task that is not ours; never touch other launch agents, scheduled tasks or processes. If something already exists, stop and ask.
- If any check, permission/ownership check, SHA-256 verification, lock, config validation or command fails, stop and explain the exact error to the user and ask. Never bypass or edit around a check, never skip SHA-256 verification, never elevate privileges to silence an error, and never delete locks or files to force progress.

## 1. Detect the system, prerequisites and existing installation (read-only)

- System: on Windows use PowerShell (`$env:OS`, `$env:PROCESSOR_ARCHITECTURE`, `[Environment]::Is64BitOperatingSystem`) and Git Bash (`uname -s`, `uname -m`); on macOS use `uname -s` and `uname -m`. Continue only on Windows x86_64 (Git Bash/MSYS/MINGW) or macOS arm64 (Darwin arm64). On any other OS/architecture (including Linux, Intel Mac or ARM Windows), stop and explain that this flow only covers Windows x86_64 and macOS arm64 with the pinned toolchains; do not try to adapt it.
- Prerequisites: T3 Code installed and running locally with a reachable local HTTP endpoint; a browser on the same machine to approve the OAuth login; a T3 CLI executable path. On Windows: Git for Windows/Git Bash (`bash`, `git`, `curl`, `sha256sum`, `cygpath`), `C:/Windows/System32/tar.exe`, `C:/Windows/System32/curl.exe`, and PowerShell. On macOS: `bash`, `git`, `curl`, `tar`, `shasum` (or `sha256sum`), `launchctl`, and Xcode Command Line Tools if git/curl are missing. No Blood installation is needed: the preparation scripts download Blood 0.0.23, verify its SHA-256 and clone the pinned Blood source commit. If a prerequisite is missing, stop and explain what to install. Do not install system packages without asking.
- Existing installation: check (without modifying) for `<ROOT>/config.json`, `<ROOT>/ponte.sqlite`, `<ROOT>/secrets`, a LaunchAgent plist `~/Library/LaunchAgents/com.ponte.blood.plist` or label `com.ponte.blood`, a Scheduled Task `PonteBlood`, a running `ponte`/`ponte.exe` process, and whether the target `<REPO>` directory already exists. If any of these exist, do not overwrite or delete anything: report what you found and ask whether to abort or to use a different empty `<ROOT>`/`<REPO>`.
- If T3 Code is not running or the T3 address is unreachable, stop and ask the user to start T3 Code first.

## 2. Ask the user and record answers BEFORE touching anything

Ask one topic at a time, confirm each answer back in writing (without secrets), and summarise everything before installing. You need:

1. Local T3 Code address: only `http://127.0.0.1:<port>` or `http://localhost:<port>` (HTTP, loopback host, port required; no path/query except an optional trailing `/`; no HTTPS, no userinfo). Example format `http://127.0.0.1:4891`; use the actual port of their T3. Check reachability with a harmless request (for example `GET /mcp` returning 401) without reading T3's database.
2. T3 CLI path: an absolute path. Ask the user to run `command -v t3` (macOS) or `Get-Command t3` / `where.exe t3` (Windows, check for `t3.exe`/`t3.com`/`t3.cmd`; the default `t3.cmd` launcher works for `t3.start`/`t3.send` and the legacy command-folder thread commands). Also ask for T3 Code's data directory (`T3CODE_HOME`; default is `<HOME>/.t3`, i.e. macOS `$HOME/.t3`, Windows `%USERPROFILE%\.t3`) if they run T3 Code with a custom base directory. The bridge runs the T3 CLI with a minimal environment (`HOME`, `T3CODE_HOME`, `TMPDIR`/`TEMP`, `PATH=/usr/bin:/bin` on macOS or `C:\Windows\System32;C:\Windows` on Windows), so the CLI must work with just those variables.
   - IMPORTANT Windows limitation (verified in code): thread commands (`t3.start`, `t3.send` and legacy command-folder thread commands) accept the default `t3.cmd` launcher: the bridge reads it, checks it matches what T3 Code writes, and starts the T3 executable directly; `.bat` and any other `.cmd` are refused. `issue-operate`, `renew-operate` and token CLI commands still refuse `.cmd`/`.bat` and require a native `.exe` or `.com`. If the user only has `t3.cmd`, `issue-operate` cannot run (`ERROR kind=token_error detail=spawn: caminho da CLI invalido ou nao absoluto`), and there is no wrapper in the repository. Tell the user honestly: without a native `.exe`/`.com` T3 CLI they cannot issue the operation token; webhook notices can still work with the `mcp-read` token, but bridge-side approvals/answers and `t3.pending` cannot work (`no_token`); `t3.start`/`t3.send` work through `t3.cmd`. There is no supported workaround for the token; ask whether they have a native `.exe`/`.com` CLI or want to continue without the operation token (notifications only). Do not create fake wrappers and do not edit the code.
3. Installation folder `<ROOT>` (absolute): default macOS `$HOME/Library/Application Support/ponte-blood` (custom path via `PONTE_BLOOD_DATA` for the installer), default Windows `%LOCALAPPDATA%\ponte-blood` (custom path via `-Root`). Clone folder `<REPO>` (absolute; must not exist or be empty). Confirm you may write inside them.
4. Installation name `<NAME>`: config `installation.name`, format `[a-z0-9][a-z0-9-]{0,47}`, default `ponte-blood`. It becomes the bridge's session/client label in T3 (keep it stable once tokens are issued). Locale: `pt-BR` or `en` (default `pt-BR`; controls notice wording).
5. Channels (1 to 16, unique ids matching `[a-z0-9][a-z0-9_-]{0,31}`, not `external`). For each channel ask:
   - `id`, whether `enabled` (default true), and `level`: `all` = everything including `run.completed`, `run.cancelled`, `run.failed`; `important` (default) = requests, resolutions and failures; `requests` = requests and resolutions only; `bridge.alert` is always sent at every level. Explain that `run.completed` only arrives on `all`.
   - Output webhook (optional): URL must be HTTPS; plain HTTP is accepted only for `127.0.0.1` or `[::1]`, no userinfo and no fragment. `auth`: `bearer` (bridge sends `Authorization: Bearer <secret>`, expects HTTP 200) or `standard-webhooks` (sends `webhook-id`, `webhook-timestamp`, `webhook-signature: v1,<hmac>`, expects HTTP 202). Other 2xx, 4xx or a bad URL pause the channel; 408/429/5xx retry. `format`: `canonical`, `muse` or `max`.
   - Input (optional): choose by where the agent runs and what it can do:
     - `http_api` (default, recommended when the agent is on the same machine and can make HTTP calls): loopback-only server on `127.0.0.1`; requires a top-level `http_api` block with a port 1024–65535 and an enabled channel using it; requires `<ROOT>/secrets/<id>.input` with at least 32 characters, unique per channel. It refuses any `Host` other than `127.0.0.1:<port>` or `localhost:<port>` (a reverse proxy or tunnel that rewrites Host gets 403); proxies, tunnels and remote access were not validated and are not supported. Use `POST /v1/commands` with `Authorization: Bearer <secret>`, `Content-Type: application/json`, and a JSON envelope `{"id":"...","type":"..."}`; no CORS, no TLS.
     - `command_folder` (only when the agent can only write files on the same machine): absolute private path, preferably `<ROOT>/commands/<id>`; the bridge polls `inbox/<id>.json` and writes results to `outbox/<id>.json`. The preferred request is the same JSON envelope with a top-level `"type"` field and `id` equal to the file stem; the legacy argv envelope is still accepted.
     - `http_inbox` (agent on another machine): HTTPS URL the bridge polls with `GET <url>?since=<N>` and `Authorization: Bearer <secret>` (optional `max_poll_s` 1–60, default 2). The external inbox service must return JSON `{"count": <int>, "messages": [...]}` where `count == since + messages.len()`; each item needs `received_at` (string) and `payload`; the payload must be `{"type":"t3.answer","decision":"approve"|"deny","ref":"<ref>","code":"<code>","totp":"<6 digits>"}` (`totp` is required for approve when the authenticator is on). The first read uses a huge `since` value and must return zero messages. Only `approve`/`deny` are accepted, never free-text answers. For approval replies the responder needs the one-time `ref` and `code` from the request notice: `canonical` includes them in `request.ref`/`request.code`, `max` includes them as tags `ref:...`/`code:...`; `muse` does not include them. If using `http_inbox`, use `canonical` or `max`, and note the channel needs a working webhook output that delivered the request notice before the inbox is polled.
     - or no input (notifications only; approvals are answered in T3 Code itself).
   - `authenticator` (default true): ask the user explicitly. Explain the risk: `true` requires a 6-digit TOTP code plus the request `ref` for approvals (needs `<ROOT>/secrets/<id>.totp` and the same Base32 secret in an authenticator app; without a valid file the bridge alerts `totp_not_enrolled` and only denies). `http_api` and JSON-envelope `command_folder` commands can carry the TOTP code; the legacy argv format cannot. `http_inbox` requires TOTP for approve when enabled. With `false`, anyone who can write to the command folder or send with the channel's Bearer/input secret can approve; keep the folder and secret private. `user_approved: true` records the human decision but is not proof; TOTP is the proof. Let the user choose; never decide silently.
6. Authorisation: ask explicit permission to (a) clone/build the repository and write in `<REPO>` and `<ROOT>`, (b) run the installer that registers the startup service (Scheduled Task `PonteBlood` on Windows or LaunchAgent `com.ponte.blood` on macOS), (c) run `login-mcp` (browser OAuth) and `issue-operate` (T3 CLI) to issue the two T3 tokens, and (d) start the service. Explain that you will stop and ask at the first error.

## 3. Order of operations (do not reorder)

- Every `ponte` command opens the bridge root and takes an exclusive lock (`.lock`). While the daemon (`ponte run`) is running, ALL other `ponte` commands fail with `ERROR kind=already_locked ...`. Therefore `login-mcp`, `issue-operate`, `renew-mcp`, `renew-operate`, `verify-stored`, `create`, `report` and `observe` must only run while the service is stopped. Never try to issue or renew tokens while the daemon is running; stop the service first and verify the process is gone.
- Windows order: stage config -> clone/build -> run the installer (it creates the private root, copies binary/config, runs `ponte create` and registers the `PonteBlood` task; it does NOT start the task) -> write secrets -> run `login-mcp`, `issue-operate` and `verify-stored` (task still stopped) -> start the task -> verify.
- macOS order: stage config -> clone/build -> run the installer (it creates the private root, copies binary/config, writes the plist and immediately bootstraps the LaunchAgent; it does NOT run `ponte create`) -> immediately `launchctl bootout` the agent to stop the restart loop -> run `ponte create` to create the database -> write secrets -> run `login-mcp`, `issue-operate` and `verify-stored` -> `launchctl bootstrap` the agent -> verify.
- Never start the service before the tokens and secrets are ready and verified. Never run a foreground `ponte run` alongside the installed service (lock conflict).

## 4. Clone the repository

Run in bash (Git Bash on Windows, bash on macOS):

```bash
if [ -e "<REPO>" ]; then
  echo "target exists; stop and ask the user"
else
  git clone https://github.com/Heldinhow/t3-agent-bridge.git "<REPO>"
fi
```

Do not clone into an existing non-empty directory. Do not copy the bridge from another location.

## 5. Prepare the pinned toolchain and build the bridge

Use bash in `<REPO>/ponte`. The preparation scripts download Blood 0.0.23, verify its SHA-256 and clone the pinned Blood source commit; never skip or alter that verification. If `toolchain`, `toolchain-win` or `blood-repo` already exists but is incomplete, the script stops; do not delete it, stop and ask.

Windows (Git Bash):

```bash
cd "<REPO>/ponte"
bash preparar-windows.sh
. ./env-win.sh
cd bridge
blood pkg lock
blood check
blood build --release app.main -o app/ponte.exe
```

macOS (bash):

```bash
cd "<REPO>/ponte"
bash preparar-unix.sh
. ./env.sh
cd bridge
blood pkg lock
blood check
blood build --release app.main -o app/ponte
```

Keep the same shell with the environment loaded for the commands that use `blood`; if you open a new shell, source `env-win.sh`/`env.sh` again. Expected artifacts: `<REPO>/ponte/bridge/app/ponte.exe` (Windows) or `<REPO>/ponte/bridge/app/ponte` (macOS). If any command fails, stop and report; do not edit build scripts or checksums.

## 6. Write config.json (staging, no secrets)

Create a private staging file outside the repository and outside `<ROOT>` (for example `<STAGE>/config.json`; directory 700 and file 600 on macOS; user-private folder on Windows). It contains JSON only, UTF-8, at most 64 KiB. Unknown keys, duplicate keys and keys containing `token`, `secret`, `password` or `bearer` are rejected. Do not add comments. The template below uses valid example values (channel id `agent`, port 8173, example.invalid webhooks, `/usr/local/bin/t3`); replace every value with the user's answers, keeping the same structure. The `http_api` block is top-level and required when any enabled channel has `input.adapter: "http_api"`. Template:

```json
{
  "version": 2,
  "installation": { "name": "ponte-blood", "locale": "pt-BR" },
  "http_api": { "port": 8173 },
  "t3": { "address": "http://127.0.0.1:4891" },
  "channels": [
    {
      "id": "agent",
      "enabled": true,
      "level": "important",
      "authenticator": true,
      "output": {
        "adapter": "webhook",
        "url": "https://webhook.example.invalid/agent",
        "auth": "bearer",
        "format": "canonical"
      },
      "input": { "adapter": "http_api" }
    }
  ],
  "paths": { "t3_cli": "/usr/local/bin/t3" }
}
```

Rules to check against the user's answers:
- `version` must be the integer 2. `installation.name` uses `[a-z0-9][a-z0-9-]{0,47}`; `installation.locale` is `pt-BR` or `en`.
- `t3.address` is `http://127.0.0.1:<port>` or `http://localhost:<port>` only (no HTTPS, no path/query except optional `/`, no userinfo).
- `http_api` (top level), if present: only `port`, integer 1024–65535; required when any enabled channel uses `http_api`; one port per bridge; omitted or unused by enabled channels opens no port.
- `channels` has 1 to 16 entries with unique ids (`[a-z0-9][a-z0-9_-]{0,31}`, not `external`). `level` is `all`, `important` or `requests`; `authenticator` is `true` or `false` (default true if omitted; set it explicitly).
- `output`, if present: `adapter` is `webhook`; `url` must be HTTPS (or HTTP only on `127.0.0.1`/`[::1]`, no userinfo/fragment); `auth` is `bearer` or `standard-webhooks`; `format` is `canonical`, `muse` or `max`.
- `input`, if present: `{"adapter":"http_api"}` (no extra fields; requires the top-level `http_api` block), or `{"adapter":"command_folder","path":"<absolute private path>"}` (absolute native path; on Windows use forward slashes like `C:/Users/<YOU>/AppData/Local/ponte-blood/commands/<id>` or escaped backslashes), or `{"adapter":"http_inbox","url":"https://<...>","max_poll_s":2}` (`url` HTTPS only; `max_poll_s` 1–60, default 2). Omit `input` for notifications only.
- `paths.t3_cli` is required and must be an absolute path. On Windows, thread commands (`t3.start`, `t3.send` and legacy command-folder thread commands) accept the default T3 Code `t3.cmd` launcher (read, never run); `.bat` and any other `.cmd` are refused. `issue-operate`, `renew-operate` and legacy token commands still require a native `.exe`/`.com`, even if config validation accepts the absolute path.
- Optional `intervals.reconcile_s` is 5–3600 (default 60). Optional `limits`: `command_request_bytes` and `command_output_bytes`, `webhook_body_bytes` each 1024–16777216, and `request_timeout_s` 1–3600 (defaults 524288, 200000, 1048576, 600). Omit them unless the user asks.
- Do not put secrets in this file. The installer copies it to `<ROOT>/config.json` and makes it private; if `<ROOT>/config.json` already exists the installer preserves it, so stop and ask before that situation occurs.

## 7. Run the installer

Windows (PowerShell; substitute real absolute paths):

```powershell
$Root = "<ROOT>"
$Config = "<STAGE>\config.json"
Set-Location "<REPO>\ponte\instalacao"
powershell -ExecutionPolicy Bypass -File .\instalar-windows.ps1 -PonteExe ..\bridge\app\ponte.exe -Config $Config -Root $Root
```

Expected output line: `INSTALL_OK tarefa=PonteBlood ...`. The script creates the private DACL root, copies the binary to `bin\ponte.exe`, copies `config.json` if absent, runs `bin\ponte.exe create <ROOT>` (it prints `CREATE_OK` when creating the database) and registers the logon Scheduled Task `PonteBlood` with restart and log at `<ROOT>\ponte.log`. It does not start the task. Keep `$Root` set to `<ROOT>` in PowerShell for the later commands; if you open a new PowerShell session, redefine it. If the script throws (config invalid, DACL failure, `ponte create` failed), stop and report; do not bypass.

macOS (bash; export `PONTE_BLOOD_DATA` only if the user chose a custom root):

```bash
export PONTE_BLOOD_DATA="<ROOT>"   # omit this line to use $HOME/Library/Application Support/ponte-blood
cd "<REPO>/ponte/instalacao"
./instalar-mac.sh ../bridge/app/ponte "<STAGE>/config.json"
```

Expected output: `INSTALL_OK label=com.ponte.blood data=...`. Note the actual `<ROOT>` from the output if you omitted `PONTE_BLOOD_DATA`. The script creates the root, `bin`, `secrets` and `commands` with mode 700, copies the binary to `bin/ponte`, copies `config.json` if absent, writes `~/Library/LaunchAgents/com.ponte.blood.plist` and immediately bootstraps the LaunchAgent. It does not call `ponte create`, so the agent will fail until the database exists: immediately go to step 8.

## 8. macOS: stop the agent and create the database

Windows skips this step: the installer already ran `ponte create`. On macOS:

```bash
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true
"<ROOT>/bin/ponte" create "<ROOT>"
```

Expected: `CREATE_OK`. If the command says `already_locked`, verify the agent/process is really stopped (do not delete `.lock`); if it says `database_exists`, stop and ask, do not overwrite. Do not start the agent again yet.

## 9. Write the secrets (the user writes them; you never display them)

The installer created `<ROOT>/secrets` with private permissions. The user must write each required file directly (for example with their own editor or a hidden prompt on their own terminal). Do not ask them to paste the value into the chat, and do not print or read the file content. You may give the user templates to run themselves; never run a secret-reading command whose transcript you can see. After the user says the files are written, check only existence, permissions and format.

Required files (only for enabled channels that need them):

- `<id>.output` — for every enabled channel with `output` webhook.
  - `auth: "bearer"`: one line, token characters only `[A-Za-z0-9._~+/=-]` (a trailing newline is fine). The receiver must accept `Authorization: Bearer <token>` and return HTTP 200.
  - `auth: "standard-webhooks"`: one line `whsec_<base64>` (the base64 must decode to a non-empty HMAC key). The receiver must verify `webhook-id`, `webhook-timestamp` and `webhook-signature: v1,<base64 hmac_sha256 of "<webhook-id>.<timestamp>.<body>">` and return HTTP 202.
- `<id>.input` — for every enabled channel with `input` `http_api` or `http_inbox`: one line bearer token with the same character set, generated per channel. For `http_api` it must have at least 32 characters and must be unique per channel (equal secrets across enabled `http_api` channels prevent startup with `ERROR kind=http_api_secret`). The external inbox service must accept it as `Authorization: Bearer <token>` on `GET <url>?since=N`. Generate it without displaying it:
  - macOS: `umask 077; openssl rand -base64 32 > "<ROOT>/secrets/<ID>.input"; chmod 600 "<ROOT>/secrets/<ID>.input"`
  - Windows PowerShell: `$b = New-Object byte[] 32; [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b) | Set-Content -NoNewline -Encoding ascii "$Root\secrets\<ID>.input"` (create it directly inside `<ROOT>\secrets` so it inherits the private DACL).
- `<id>.totp` — for every enabled channel with `authenticator: true`: Base32 secret (decoded length 10–128 bytes; recommended 20 random bytes = 32 Base32 characters; optional padding/newline). The user must also add the same secret to an authenticator app. The otpauth URI format is `otpauth://totp/<NAME>:<CHANNEL_ID>?secret=<BASE32>&issuer=<NAME>&algorithm=SHA1&digits=6&period=30`. The user can generate a secret locally without displaying it, for example `python3 -c "import base64,secrets,sys; sys.stdout.write(base64.b32encode(secrets.token_bytes(20)).decode()+'\n')" > "<ROOT>/secrets/<ID>.totp"` and `chmod 600` it; there is no bridge CLI command for TOTP enrollment.

Permission checks (never display content):

- macOS:
  ```bash
  ls -ld "<ROOT>" "<ROOT>/secrets"   # expect drwx------ (700), owner is the current user
  ls -l "<ROOT>/secrets"              # expect -rw------- (600) for each secret file
  ```
  If a channel uses `command_folder`, also check its directory is `drwx------` (700). Verify format without printing the value, e.g. `test -s <file>` and `grep -Eq '^[A-Za-z0-9._~+/=-]+$' <file>` (bearer/input), `grep -Eq '^whsec_[A-Za-z0-9+/=]+$' <file>` (standard-webhooks), `grep -Eq '^[A-Z2-7]+=*$' <file>` (TOTP). If mode is too open, `chmod 600 "<ROOT>/secrets/<file>"` is allowed; never use broader permissions. Do not create hardlinks or symlinks.
- Windows:
  ```powershell
  icacls "$Root"
  icacls "$Root\secrets"
  icacls "$Root\secrets\<file>"
  ```
  Every allow ACE must be only for the current user, SYSTEM, Administrators (or OWNER RIGHTS); there must be no Everyone/Users/Authenticated Users entries. Files must be regular files inside `<ROOT>\secrets` (no symlinks/junctions/hardlinks). If a user-written file has extra ACEs, ask them to create it directly inside `<ROOT>\secrets` so it inherits the protected DACL; do not widen permissions yourself.

Behaviour if a file is missing or invalid:
- Missing/invalid webhook secret pauses that channel; the daemon log shows `RUN status=alert kind=channel_paused reason=secret_missing|secret_unsafe|secret_invalid|secret_empty|secret_too_large|secret_auth_invalid`. The pause is stored in the bridge database and does NOT clear on restart, and there is no resume command. So get every secret right before the first start; if a channel is already paused, stop and report it to the user.
- Missing/invalid `<id>.totp` with `authenticator: true` logs `RUN status=alert kind=totp_not_enrolled count=<N>` at startup and the channel can only deny approvals.
- Missing/invalid/short/repeated `<id>.input` for an enabled `http_api` channel prevents the daemon from starting (`ERROR kind=http_api_secret ...`) and no port opens. Missing/invalid `<id>.input` for `http_inbox` prevents polling/answers; do not assume success without a real test.

## 10. Issue and verify the two tokens (service must be stopped)

Confirm the service is stopped first: Windows task not running and no `ponte.exe run` process for `<ROOT>`; macOS after `launchctl bootout` and no `ponte run` process for `<ROOT>`. All commands below fail with `already_locked` if the daemon is running.

`--home`, `--t3-home` and `--tmp` are optional: when omitted, the bridge resolves `HOME`/`USERPROFILE`, `T3CODE_HOME` or `<home>/.t3`, and `<ROOT>/tmp` (created private). Explicit flags override the defaults; you may pass them as shown below. Create a private temp directory for the T3 CLI if you pass `--tmp`:
- macOS: `mkdir -p -m 700 "<ROOT>/tmp"`
- Windows PowerShell: `New-Item -ItemType Directory -Force -Path "$Root\tmp" | Out-Null`

### 10.1 `login-mcp` (read-only event token, browser OAuth)

- macOS: `"<ROOT>/bin/ponte" login-mcp "<ROOT>"`
- Windows: `& "$Root\bin\ponte.exe" login-mcp "$Root"`

The bridge starts a temporary callback listener on `127.0.0.1:<ephemeral>/callback` and prints a line `AUTH_URL <url>`. Show that URL to the user and ask them to open it in a browser on the same machine, sign in to T3 Code and approve the consent. Do not approve for them and do not read or copy tokens. The command waits up to 300 seconds by default (`--timeout-ms <ms>` is accepted if more time is needed). Success lines: `LOGIN_OK ...` and `SAVE_OK kind=mcp`. Errors are `ERROR kind=token_error detail=...` or `LOGIN_ERR ...`; stop and report them. The token scope is `orchestration:read`; the bridge stores the expiry returned by T3 (nominally 30 days). It uses `installation.name` unless `--name` is given; keep the same name for both tokens.

### 10.2 `issue-operate` (operation token, T3 CLI)

- macOS:
  ```bash
  "<ROOT>/bin/ponte" issue-operate "<ROOT>" --home "$HOME" --t3-home "<T3_DATA_DIR>" --tmp "<ROOT>/tmp"
  ```
  Use `<T3_DATA_DIR>` = the user's `T3CODE_HOME` (default `$HOME/.t3`).
- Windows PowerShell (native drive paths, not Git Bash `/c/...` paths):
  ```powershell
  & "$Root\bin\ponte.exe" issue-operate "$Root" --home "$env:USERPROFILE" --t3-home "<T3_DATA_DIR>" --tmp "$Root\tmp"
  ```
  Use `<T3_DATA_DIR>` = the user's `T3CODE_HOME`, for example `C:/Users/<YOU>/.t3`.

The bridge runs `<t3_cli> auth session issue --scope orchestration:read --scope orchestration:operate --ttl 90d --label <NAME> --subject <NAME> --token-only` with a minimal environment and validates/stores the token. It never prints the token. Expected: `SAVE_OK kind=operate`. If it fails, report the exact `ERROR kind=... detail=...` and stop. On Windows with `t3.cmd` this fails with `ERROR kind=token_error detail=spawn: caminho da CLI invalido ou nao absoluto`; there is no supported workaround in the repository — do not edit the config to a fake program, do not create wrappers, do not insert tokens into the database. Without the operation token the daemon can still send notifications if the `mcp-read` token is valid, but bridge-side approvals/answers/`t3.pending` fail with `no_token`, and the daemon logs `RUN status=alert kind=operate_token reason=missing`; `t3.start`/`t3.send` still work through `t3.cmd`.

### 10.3 `verify-stored` (live check against T3)

- macOS: `"<ROOT>/bin/ponte" verify-stored "<ROOT>"`
- Windows: `& "$Root\bin\ponte.exe" verify-stored "$Root"`

Expected exit code 0 and line `VERIFY mcp=Accepted operate=Accepted operate_ws=ok`. It probes T3 with the MCP `events/poll` call and the operate WebSocket `orchestration.subscribeShell`. If any value is not Accepted/ok, stop and report the exact line; do not proceed claiming success. This check requires both tokens. If the operation token was intentionally not issued (Windows `t3.cmd` limitation), this command cannot pass; record the token status from the daemon log (`TOKENS mcp=... operate=Absent`) and mark operate-token verification as not done.

## 11. Start the service

Windows (PowerShell):

```powershell
Start-ScheduledTask -TaskName PonteBlood
Get-ScheduledTask -TaskName PonteBlood | Select-Object TaskName, State
Get-Content "<ROOT>\ponte.log" -Tail 40
```

The task also starts at logon and restarts on failure every minute. Look for `RUN_OK channels=<N> command_folder=<M> inbox=<K> http_api=<H>` and no fatal `ERROR kind=...`. If `ponte.log` shows `already_locked`, another bridge process is running; stop and ask.

macOS:

```bash
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
tail -n 40 "<ROOT>/ponte.log"
```

The LaunchAgent is loaded with `RunAtLoad` and `KeepAlive`; after bootout/bootstrap it starts `bin/ponte run <ROOT>` and logs to `<ROOT>/ponte.log`. Look for `RUN_OK channels=<N> command_folder=<M> inbox=<K> http_api=<H>` and no fatal error. If it fails, logs repeat every ~10 seconds; stop it with `launchctl bootout "gui/$(id -u)/com.ponte.blood"` and report.

## 12. Verify with a real harmless notice and a real harmless approval

Never claim success without evidence. Use the configured channel(s) and report every result.

1. Input pipeline check (only for configured input adapters):
   - `http_api`: send a harmless `t3.status` command with a unique `id` (format `[A-Za-z0-9][A-Za-z0-9._-]*`) to `http://127.0.0.1:<port>/v1/commands` with `Content-Type: application/json` and `Authorization: Bearer` from `<ROOT>/secrets/<id>.input` (read it into a variable/pipeline without printing it; see the curl/PowerShell examples in `docs/en/commands.md` or `docs/pt-BR/commands.md`). Expect HTTP 200 and `"ok":true` with a `result` object. A 401/403 means the secret, Host or Origin is wrong; `already_locked` is not relevant here. Do not print the secret.
   - `command_folder`: write `<COMMAND_FOLDER>/inbox/<id>.json` atomically (temporary file + rename) owned by the current user with mode 600 on POSIX, containing `{"id":"<id>","type":"t3.status"}`; the JSON `id` must equal the file stem. Wait up to ~10 s for `<COMMAND_FOLDER>/outbox/<id>.json` and expect `"ok":true`. If it fails or times out, stop and report.
   - `http_inbox`: the external inbox service must deliver replies; you cannot fabricate them. Confirm the channel has a working webhook output and the user's service is ready.
2. Real thread notice and approval: ask the user to create a harmless test thread in a scratch/non-production project in T3 Code, in a permission mode that asks before running commands, and ask its agent to run a harmless command such as `echo ponte-test-ok`. (If the user's level is `all`, a harmless thread that completes also produces `run.completed`; at `important`/`requests` that event is filtered, so the approval request itself is the real notice.)
   - Wait for the configured webhook receiver to show `request.opened` (canonical payload has `type`, `text`, `thread.title`, `request.kind`, `request.ref`, `request.code`, `request.expires_at`; `max` carries the same text and `ref:`/`code:` tags; `muse` carries text/state/title without ref/code — if the format is `muse`, call `t3.pending` to obtain the `ref` for that channel). Confirm the receiver returned HTTP 200 for `bearer` or 202 for `standard-webhooks`. If nothing arrives, inspect `<ROOT>/ponte.log` for `channel_paused`/errors and report the failure; do not claim delivery.
   - Show the pending request (title/summary) to the user and ask explicitly whether to approve or deny (never decide for them). If the channel has `authenticator: true` and the user chooses approve, ask the user for the current 6-digit TOTP code from their authenticator app at that moment; do not store or log it. Send `t3.answer` through the channel's input adapter with a new `id`, the `ref` from the notice or `t3.pending`, `decision` `approve` or `deny`, `user_approved: true`, and `totp` when approving with `authenticator: true`. `t3.answer` uses only `ref`, never `code`; every new attempt needs a new `id` (repeating the same id after a wrong TOTP returns the same failure), and the same id is only for retrying after a lost connection. If a result is `interrupted`, the command may have run: check before trying again with a new id. `user_approved: true` is your declaration of the user's explicit decision, not proof.
     - `http_api`: POST the JSON envelope to `http://127.0.0.1:<port>/v1/commands` with the channel's Bearer secret (do not print the secret). Expect HTTP 200 and `"ok":true` with `result.outcome` `"confirmed"` and `result.decision` `"accept"`/`"decline"` (or `"answer"` for a question with `text`).
     - `command_folder`: write `<COMMAND_FOLDER>/inbox/<id>.json` atomically with the same JSON envelope (id equals file stem); read `<COMMAND_FOLDER>/outbox/<id>.json` and expect `"ok":true` and `outcome` `"confirmed"`.
     - `http_inbox`: the external inbox service must deliver the reply payload described in section 2 (with `ref`, `code` and `totp` for approve when the authenticator is on); confirm with the user that their service sent it and verify the result through the resolved notice/thread.
   - Confirm the follow-up: expect a `request.resolved` webhook at any level; if level is `all`, expect `run.completed` after the thread finishes; confirm in T3 Code that the harmless command actually ran (or was denied as chosen) and the thread finished. If the user chose `deny`, confirm the thread shows the denial and the resolved notice arrived.
3. Optional diagnostic after stopping the service: `"<ROOT>/bin/ponte" report "<ROOT>" --since "<YYYY-MM-DDTHH:MM:SSZ>"` prints one JSON line per recorded fact (`type`, `recorded_at`, `occurred_at`, `title`, `channels`, `silent`). It only shows facts recorded in the local database, not proof that the webhook was delivered, and it fails with `already_locked` while the service runs.
4. Report to the user: exact install paths, service status, token status (issued/verified/absent), secret files present and private (never values), each test PASS/FAIL with concrete evidence (log line, command result fields, webhook receipt/status, T3 thread outcome), and every item that could not be verified (for example Windows `t3.cmd` lacking the operation token, http_inbox responder not ready, or a notification not received). Do not call the installation successful if a required check lacks proof. Clean up the test thread/request files if the user asks.

## 13. How to undo

Only remove what this installation created; ask the user to confirm exact paths before deleting. Deleting local files does not revoke tokens on the T3 side.

Windows:
1. Stop the service if running: `Stop-ScheduledTask -TaskName PonteBlood`; confirm no `ponte.exe run` process for `<ROOT>` remains (if one remains from the task, identify it by command line and ask before stopping it).
2. Unregister: `powershell -ExecutionPolicy Bypass -File "<REPO>\ponte\instalacao\instalar-windows.ps1" -Uninstall -Root "<ROOT>"`. This only removes the Scheduled Task; data, config and secrets stay.
3. Revoke tokens on T3: the operation session has label/subject `<NAME>`; use `t3 auth session list` and `t3 auth session revoke <session-id>` (or T3 Code's own auth UI). For the `mcp-read` OAuth token, revoke it in T3 Code's authorization/session UI or with the T3 CLI/help (the bridge has no revoke command for it).
4. After revocation, delete `<ROOT>` (database, secrets, config, logs) and the staging config file; delete `<REPO>` if the user does not want the clone/toolchains. Never delete unrelated paths.

macOS:
1. `launchctl bootout "gui/$(id -u)/com.ponte.blood"` and confirm the `bin/ponte run` process is gone.
2. `rm -f "$HOME/Library/LaunchAgents/com.ponte.blood.plist"`.
3. Revoke tokens as above (`t3 auth session list` / `t3 auth session revoke <id>` for the operation session; revoke the `mcp-read` OAuth token in T3 Code's auth UI/CLI).
4. After revocation, remove `<ROOT>` (default `$HOME/Library/Application Support/ponte-blood`, or the custom `PONTE_BLOOD_DATA` path), the staging config and `<REPO>` if the user wants. Never touch other LaunchAgents or user files.

Maintenance note: `renew-mcp` (needs browser again) and `renew-operate` must also run with the service stopped; they replace the stored tokens and revoke the old session/token when confirmed. Do not run any token command while the daemon is running.
````

## Português (Brasil)

````text
Você é um agente de instalação com acesso ao terminal da máquina do usuário. Instale e verifique a T3 Agent Bridge a partir do repositório público https://github.com/Heldinhow/t3-agent-bridge na máquina onde o T3 Code está rodando. Trabalhe passo a passo você mesmo. Não delegue, não invente comandos ou atalhos, não modifique o código do repositório e não faça commit nem push.

## O que você está instalando

A ponte (escrita em Blood 0.0.23) liga o T3 Code a agentes/canais externos. Ela envia avisos por webhook quando uma thread precisa de aprovação, termina ou falha, e recebe comandos JSON de volta por uma HTTP API local (padrão: só loopback, mesma máquina), por uma pasta de comandos local (somente para agente que só sabe gravar arquivos) ou por um serviço de HTTP inbox (agente em outra máquina). Webhook é só o caminho de saída; ele nunca leva comandos. A ponte roda como serviço em segundo plano. Usa dois tokens separados do T3: um token de eventos só-leitura (`orchestration:read`, emitido por `login-mcp`) e um token de operação (`orchestration:read orchestration:operate`, emitido por `issue-operate`). Segredos nunca vão para a configuração nem para o repositório.

## Regras de segurança inegociáveis

- Nunca peça ao usuário para colar segredos, tokens, segredos de webhook ou segredos TOTP no chat. O usuário grava os segredos diretamente nos arquivos (ou por entrada oculta no terminal dele). Nunca imprima, ecoe, registre em log nem exiba o conteúdo de segredos. Você pode verificar existência, permissões e formato sem exibir o valor. Quando um pedido de verificação precisar do segredo Bearer, leia em uma variável ou pipeline usada só no pedido de loopback sem exibir e sem colocar em argumentos de linha de comando (veja o formato dos pedidos em docs/pt-BR/commands.md ou docs/en/commands.md).
- Segredos ficam somente em `<ROOT>/secrets/` (criado pelo instalador): `<channel>.output` (webhook), `<channel>.input` (Bearer do HTTP API e do HTTP inbox; para `http_api` no mínimo 32 caracteres e único por canal) e `<channel>.totp` (TOTP). Nunca coloque segredos em `config.json`, no repositório clonado, em logs ou no chat. Nunca acrescente chaves com cara de token/secret/password/bearer em `config.json` (o carregador recusa essas chaves e também recusa chaves desconhecidas).
- No POSIX (macOS), `<ROOT>`, `<ROOT>/secrets`, as pastas de comandos e `<ROOT>/commands` precisam ter modo 700; `config.json` e arquivos de segredo precisam ter modo 600; tudo do usuário atual, sem bits de grupo/outros, sem symlinks e sem hardlinks para arquivos de segredo. No Windows, o instalador põe uma DACL privada protegida em `<ROOT>` (somente usuário atual, SYSTEM e Administrators); os arquivos criados dentro herdam essa DACL. Nunca amplie permissões, nunca use `chmod 777`/`Everyone` e nunca contorne essas verificações.
- Nunca leia, abra, copie nem modifique o banco interno ou arquivos de estado do T3 Code (por exemplo, nada dentro de `~/.t3/userdata/`). Use apenas a CLI do T3 (`t3 auth session ...`) e os comandos da ponte. Não leia o `ponte.sqlite` da ponte também.
- Mantenha os dois tokens separados: `mcp-read` (`orchestration:read`) é só-leitura para eventos; `t3-operate` (`orchestration:read orchestration:operate`) é para decisões e operações. Nunca junte os dois e nunca use o token de operação como token de eventos.
- Nunca aprove, negue nem responda um pedido do T3 em nome do usuário. Mostre o pedido pendente ao usuário e só aja depois que o usuário disser explicitamente aprovar/negar (ou der o texto exato da resposta). `user_approved: true` num comando é só a sua declaração dessa decisão humana explícita, não é prova; o TOTP é a prova. Nunca responda pedidos automaticamente.
- Nunca sobrescreva instalação, configuração, banco, segredos, LaunchAgent ou Tarefa Agendada que já existam e não sejam nossos; nunca toque em outros launch agents, tarefas agendadas ou processos. Se algo já existir, pare e pergunte.
- Se qualquer verificação, checagem de permissão/dono, verificação de SHA-256, trava, validação de configuração ou comando falhar, pare, explique o erro exato ao usuário e pergunte. Nunca contorne ou edite em volta de uma verificação, nunca pule a verificação de SHA-256, nunca eleve privilégios para silenciar um erro e nunca apague travas ou arquivos para forçar o progresso.

## 1. Detectar o sistema, pré-requisitos e instalação existente (somente leitura)

- Sistema: no Windows use PowerShell (`$env:OS`, `$env:PROCESSOR_ARCHITECTURE`, `[Environment]::Is64BitOperatingSystem`) e Git Bash (`uname -s`, `uname -m`); no macOS use `uname -s` e `uname -m`. Continue somente em Windows x86_64 (Git Bash/MSYS/MINGW) ou macOS arm64 (Darwin arm64). Em qualquer outro sistema/arquitetura (incluindo Linux, Mac Intel ou Windows ARM), pare e explique que este fluxo cobre somente Windows x86_64 e macOS arm64 com as toolchains fixadas; não tente adaptar.
- Pré-requisitos: T3 Code instalado e rodando localmente com endpoint HTTP local alcançável; um navegador na mesma máquina para aprovar o login OAuth; um caminho de executável da CLI do T3. No Windows: Git para Windows/Git Bash (`bash`, `git`, `curl`, `sha256sum`, `cygpath`), `C:/Windows/System32/tar.exe`, `C:/Windows/System32/curl.exe` e PowerShell. No macOS: `bash`, `git`, `curl`, `tar`, `shasum` (ou `sha256sum`), `launchctl` e Xcode Command Line Tools se git/curl faltarem. Não é preciso instalar o Blood: os scripts de preparação baixam o Blood 0.0.23, conferem o SHA-256 e clonam o commit fixado do código do Blood. Se faltar um pré-requisito, pare e explique o que instalar. Não instale pacotes do sistema sem perguntar.
- Instalação existente: verifique (sem modificar) se existe `<ROOT>/config.json`, `<ROOT>/ponte.sqlite`, `<ROOT>/secrets`, um plist de LaunchAgent `~/Library/LaunchAgents/com.ponte.blood.plist` ou label `com.ponte.blood`, uma Tarefa Agendada `PonteBlood`, um processo `ponte`/`ponte.exe` rodando, e se a pasta `<REPO>` de destino já existe. Se qualquer um existir, não sobrescreva nem apague nada: relate o que encontrou e pergunte se deve abortar ou usar outra `<ROOT>`/`<REPO>` vazia.
- Se o T3 Code não estiver rodando ou o endereço do T3 não responder, pare e peça ao usuário para iniciar o T3 Code primeiro.

## 2. Perguntar ao usuário e registrar as respostas ANTES de mexer em qualquer coisa

Pergunte um assunto de cada vez, confirme cada resposta por escrito (sem segredos) e resuma tudo antes de instalar. Você precisa de:

1. Endereço local do T3 Code: somente `http://127.0.0.1:<porta>` ou `http://localhost:<porta>` (HTTP, host de loopback, porta obrigatória; sem caminho/consulta exceto uma `/` final opcional; sem HTTPS e sem usuário/senha na URL). Exemplo de formato `http://127.0.0.1:4891`; use a porta real do T3 deles. Teste a alcançabilidade com uma requisição inofensiva (por exemplo, `GET /mcp` devolvendo 401) sem ler o banco do T3.
2. Caminho da CLI `t3`: um caminho absoluto. Peça ao usuário para rodar `command -v t3` (macOS) ou `Get-Command t3` / `where.exe t3` (Windows, confira `t3.exe`/`t3.com`/`t3.cmd`; o lançador padrão `t3.cmd` funciona para `t3.start`/`t3.send` e para os comandos de thread do formato antigo da pasta de comandos). Pergunte também a pasta de dados do T3 Code (`T3CODE_HOME`; padrão `<HOME>/.t3`, isto é, macOS `$HOME/.t3`, Windows `%USERPROFILE%\.t3`) se ele roda o T3 Code com um diretório base personalizado. A ponte executa a CLI do T3 com ambiente mínimo (`HOME`, `T3CODE_HOME`, `TMPDIR`/`TEMP`, `PATH=/usr/bin:/bin` no macOS ou `C:\Windows\System32;C:\Windows` no Windows), então a CLI precisa funcionar só com essas variáveis.
   - LIMITAÇÃO IMPORTANTE no Windows (conferida no código): os comandos de thread (`t3.start`, `t3.send` e os comandos de thread do formato antigo da pasta de comandos) aceitam o lançador padrão `t3.cmd`: a ponte lê o arquivo, confere que ele é exatamente o que o T3 Code escreve e inicia o executável do T3 direto; `.bat` e qualquer outro `.cmd` são recusados. `issue-operate`, `renew-operate` e os comandos de CLI de token ainda recusam `.cmd`/`.bat` e exigem um `.exe` ou `.com` nativo. Se o usuário só tiver `t3.cmd`, `issue-operate` não roda (`ERROR kind=token_error detail=spawn: caminho da CLI invalido ou nao absoluto`), e não existe wrapper no repositório. Seja honesto com o usuário: sem uma CLI do T3 nativa `.exe`/`.com` ele não consegue emitir o token de operação; avisos por webhook ainda podem funcionar com o token `mcp-read`, mas aprovações/respostas e `t3.pending` pela ponte não funcionam (`no_token`); `t3.start`/`t3.send` funcionam pelo `t3.cmd`. Não há contorno suportado para o token; pergunte se ele tem uma CLI nativa `.exe`/`.com` ou se quer seguir sem o token de operação (somente notificações). Não crie wrappers falsos e não edite o código.
3. Pasta de instalação `<ROOT>` (absoluta): padrão macOS `$HOME/Library/Application Support/ponte-blood` (caminho personalizado via `PONTE_BLOOD_DATA` para o instalador), padrão Windows `%LOCALAPPDATA%\ponte-blood` (caminho personalizado via `-Root`). Pasta do clone `<REPO>` (absoluta; não pode existir ou precisa estar vazia). Confirme que você pode escrever dentro delas.
4. Nome da instalação `<NAME>`: `installation.name` da config, formato `[a-z0-9][a-z0-9-]{0,47}`, padrão `ponte-blood`. Ele vira o rótulo de sessão/cliente da ponte no T3 (mantenha estável depois de emitir os tokens). Idioma: `pt-BR` ou `en` (padrão `pt-BR`; controla o texto dos avisos).
5. Canais (1 a 16, ids únicos no formato `[a-z0-9][a-z0-9_-]{0,31}`, exceto `external`). Para cada canal pergunte:
   - `id`, se `enabled` (padrão true) e `level`: `all` = tudo incluindo `run.completed`, `run.cancelled`, `run.failed`; `important` (padrão) = pedidos, desfechos e falhas; `requests` = somente pedidos e desfechos; `bridge.alert` sai sempre em todos os níveis. Explique que `run.completed` só chega no nível `all`.
   - Saída webhook (opcional): a URL precisa ser HTTPS; HTTP puro só é aceito em `127.0.0.1` ou `[::1]`, sem usuário/senha e sem fragmento. `auth`: `bearer` (a ponte envia `Authorization: Bearer <segredo>`, espera HTTP 200) ou `standard-webhooks` (envia `webhook-id`, `webhook-timestamp` e `webhook-signature: v1,<hmac>`, espera HTTP 202). Outro 2xx, 4xx ou URL inválida pausa o canal; 408/429/5xx tentam de novo. `format`: `canonical`, `muse` ou `max`.
   - Entrada (opcional): escolha por onde o agente roda e o que ele consegue fazer:
     - `http_api` (padrão, recomendado quando o agente está na mesma máquina e faz chamadas HTTP): servidor só loopback em `127.0.0.1`; exige bloco de topo `http_api` com porta 1024–65535 e um canal ligado usando; exige `<ROOT>/secrets/<id>.input` com no mínimo 32 caracteres, único por canal. Recusa qualquer `Host` diferente de `127.0.0.1:<porta>` ou `localhost:<porta>` (proxy reverso ou túnel que reescreve Host recebe 403); proxy, túnel e acesso remoto não foram validados e não são suportados. Use `POST /v1/commands` com `Authorization: Bearer <segredo>`, `Content-Type: application/json` e envelope JSON `{"id":"...","type":"..."}`; sem CORS, sem TLS.
     - `command_folder` (somente quando o agente só grava arquivos na mesma máquina): caminho privado absoluto, preferencialmente `<ROOT>/commands/<id>`; a ponte consulta `inbox/<id>.json` e grava resultados em `outbox/<id>.json`. O pedido preferido é o mesmo envelope JSON com campo de topo `"type"` e `id` igual ao nome do arquivo; o envelope argv antigo ainda é aceito.
     - `http_inbox` (agente em outra máquina): URL HTTPS que a ponte consulta com `GET <url>?since=<N>` e `Authorization: Bearer <segredo>` (opcional `max_poll_s` 1–60, padrão 2). O serviço de inbox externo precisa devolver JSON `{"count": <int>, "messages": [...]}` com `count == since + messages.len()`; cada item precisa de `received_at` (string) e `payload`; o payload precisa ser `{"type":"t3.answer","decision":"approve"|"deny","ref":"<ref>","code":"<code>","totp":"<6 dígitos>"}` (`totp` é obrigatório para aprovar quando o autenticador está ligado). A primeira leitura usa um `since` enorme e precisa devolver zero mensagens. Só `approve`/`deny` são aceitos, nunca resposta livre. Para responder aprovações o respondedor precisa do `ref` e do `code` de uso único que vêm no aviso do pedido: `canonical` os inclui em `request.ref`/`request.code`, `max` os inclui como tags `ref:...`/`code:...`; `muse` não os inclui. Se usar `http_inbox`, use `canonical` ou `max`, e note que o canal precisa de saída webhook funcionando que entregou o aviso do pedido antes de a inbox ser consultada.
     - ou sem entrada (somente notificações; aprovações são respondidas no próprio T3 Code).
   - `authenticator` (padrão true): pergunte explicitamente ao usuário. Explique o risco: `true` exige código TOTP de 6 dígitos mais o `ref` do pedido para aprovações (precisa de `<ROOT>/secrets/<id>.totp` e do mesmo segredo Base32 no aplicativo autenticador; sem arquivo válido a ponte avisa `totp_not_enrolled` e só nega). Comandos `http_api` e `command_folder` em envelope JSON conseguem carregar o código TOTP; o formato argv antigo não. `http_inbox` exige TOTP para aprovar quando ligado. Com `false`, qualquer um que consiga escrever na pasta de comandos ou enviar com o segredo Bearer/input do canal pode aprovar; mantenha a pasta e o segredo privados. `user_approved: true` registra a decisão humana mas não é prova; o TOTP é a prova. Deixe o usuário escolher; nunca decida em silêncio.
6. Autorização: peça permissão explícita para (a) clonar/compilar o repositório e escrever em `<REPO>` e `<ROOT>`, (b) rodar o instalador que registra o serviço de inicialização (Tarefa Agendada `PonteBlood` no Windows ou LaunchAgent `com.ponte.blood` no macOS), (c) rodar `login-mcp` (OAuth no navegador) e `issue-operate` (CLI do T3) para emitir os dois tokens do T3, e (d) iniciar o serviço. Explique que você vai parar e perguntar no primeiro erro.

## 3. Ordem das operações (não reordene)

- Todo comando `ponte` abre a raiz da ponte e adquire uma trava exclusiva (`.lock`). Enquanto o daemon (`ponte run`) está rodando, TODOS os outros comandos `ponte` falham com `ERROR kind=already_locked ...`. Portanto `login-mcp`, `issue-operate`, `renew-mcp`, `renew-operate`, `verify-stored`, `create`, `report` e `observe` só podem rodar com o serviço parado. Nunca tente emitir nem renovar tokens com o daemon ligado; pare o serviço antes e confirme que o processo sumiu.
- Ordem no Windows: config em staging -> clone/build -> instalador (cria a raiz privada, copia binário/config, roda `ponte create` e registra a tarefa `PonteBlood`; ele NÃO inicia a tarefa) -> gravar segredos -> rodar `login-mcp`, `issue-operate` e `verify-stored` (tarefa ainda parada) -> iniciar a tarefa -> verificar.
- Ordem no macOS: config em staging -> clone/build -> instalador (cria a raiz privada, copia binário/config, gera o plist e faz bootstrap imediato do LaunchAgent; ele NÃO roda `ponte create`) -> imediatamente `launchctl bootout` do agente para parar o laço de reinício -> rodar `ponte create` para criar o banco -> gravar segredos -> rodar `login-mcp`, `issue-operate` e `verify-stored` -> `launchctl bootstrap` do agente -> verificar.
- Nunca inicie o serviço antes de os tokens e segredos estarem prontos e verificados. Nunca rode um `ponte run` em primeiro plano junto com o serviço instalado (conflito de trava).

## 4. Clonar o repositório

Rode em bash (Git Bash no Windows, bash no macOS):

```bash
if [ -e "<REPO>" ]; then
  echo "target exists; stop and ask the user"
else
  git clone https://github.com/Heldinhow/t3-agent-bridge.git "<REPO>"
fi
```

Não clone em uma pasta existente não vazia. Não copie a ponte de outro lugar.

## 5. Preparar a toolchain fixada e compilar a ponte

Use bash em `<REPO>/ponte`. Os scripts de preparação baixam o Blood 0.0.23, conferem o SHA-256 e clonam o commit fixado do código do Blood; nunca pule nem altere essa verificação. Se `toolchain`, `toolchain-win` ou `blood-repo` já existirem mas estiverem incompletos, o script para; não apague, pare e pergunte.

Windows (Git Bash):

```bash
cd "<REPO>/ponte"
bash preparar-windows.sh
. ./env-win.sh
cd bridge
blood pkg lock
blood check
blood build --release app.main -o app/ponte.exe
```

macOS (bash):

```bash
cd "<REPO>/ponte"
bash preparar-unix.sh
. ./env.sh
cd bridge
blood pkg lock
blood check
blood build --release app.main -o app/ponte
```

Mantenha o mesmo shell com o ambiente carregado para os comandos que usam `blood`; se abrir outro shell, carregue `env-win.sh`/`env.sh` de novo. Artefatos esperados: `<REPO>/ponte/bridge/app/ponte.exe` (Windows) ou `<REPO>/ponte/bridge/app/ponte` (macOS). Se algum comando falhar, pare e relate; não edite scripts de build nem checksums.

## 6. Escrever config.json (staging, sem segredos)

Crie um arquivo de staging privado fora do repositório e fora de `<ROOT>` (por exemplo `<STAGE>/config.json`; pasta 700 e arquivo 600 no macOS; pasta privada do usuário no Windows). Contém somente JSON, UTF-8, no máximo 64 KiB. Chaves desconhecidas, chaves repetidas e chaves contendo `token`, `secret`, `password` ou `bearer` são recusadas. Não coloque comentários. O modelo abaixo usa valores de exemplo válidos (canal `agent`, porta 8173, webhooks example.invalid, `/usr/local/bin/t3`); substitua cada valor pelas respostas do usuário mantendo a mesma estrutura. O bloco `http_api` é de topo e obrigatório quando algum canal ligado tem `input.adapter: "http_api"`. Modelo:

```json
{
  "version": 2,
  "installation": { "name": "ponte-blood", "locale": "pt-BR" },
  "http_api": { "port": 8173 },
  "t3": { "address": "http://127.0.0.1:4891" },
  "channels": [
    {
      "id": "agent",
      "enabled": true,
      "level": "important",
      "authenticator": true,
      "output": {
        "adapter": "webhook",
        "url": "https://webhook.example.invalid/agent",
        "auth": "bearer",
        "format": "canonical"
      },
      "input": { "adapter": "http_api" }
    }
  ],
  "paths": { "t3_cli": "/usr/local/bin/t3" }
}
```

Regras para conferir com as respostas do usuário:
- `version` precisa ser o inteiro 2. `installation.name` usa `[a-z0-9][a-z0-9-]{0,47}`; `installation.locale` é `pt-BR` ou `en`.
- `t3.address` é somente `http://127.0.0.1:<porta>` ou `http://localhost:<porta>` (sem HTTPS, sem caminho/consulta exceto `/` opcional, sem usuário/senha).
- `http_api` (topo), se presente: só `port`, inteiro 1024–65535; obrigatório quando algum canal ligado usa `http_api`; uma porta por ponte; omitido ou sem canal ligado que o use não abre porta.
- `channels` tem de 1 a 16 entradas com ids únicos (`[a-z0-9][a-z0-9_-]{0,31}`, exceto `external`). `level` é `all`, `important` ou `requests`; `authenticator` é `true` ou `false` (padrão true se omitido; coloque explícito).
- `output`, se presente: `adapter` é `webhook`; `url` precisa ser HTTPS (ou HTTP somente em `127.0.0.1`/`[::1]`, sem usuário/senha nem fragmento); `auth` é `bearer` ou `standard-webhooks`; `format` é `canonical`, `muse` ou `max`.
- `input`, se presente: `{"adapter":"http_api"}` (sem campo extra; exige o bloco de topo `http_api`), ou `{"adapter":"command_folder","path":"<caminho privado absoluto>"}` (caminho absoluto nativo; no Windows use barras normais como `C:/Users/<YOU>/AppData/Local/ponte-blood/commands/<id>` ou barras invertidas escapadas), ou `{"adapter":"http_inbox","url":"https://<...>","max_poll_s":2}` (`url` somente HTTPS; `max_poll_s` 1–60, padrão 2). Omita `input` para somente notificações.
- `paths.t3_cli` é obrigatório e precisa ser caminho absoluto. No Windows, os comandos de thread (`t3.start`, `t3.send` e os comandos de thread do formato antigo da pasta de comandos) aceitam o lançador padrão `t3.cmd` do T3 Code (lido, nunca executado); `.bat` e qualquer outro `.cmd` são recusados. `issue-operate`, `renew-operate` e comandos legados de token ainda exigem um `.exe`/`.com` nativo, mesmo que a validação da config aceite o caminho absoluto.
- `intervals.reconcile_s` opcional é 5–3600 (padrão 60). `limits` opcional: `command_request_bytes` e `command_output_bytes`, `webhook_body_bytes` cada um 1024–16777216 e `request_timeout_s` 1–3600 (padrões 524288, 200000, 1048576, 600). Omita a menos que o usuário peça.
- Não coloque segredos neste arquivo. O instalador copia para `<ROOT>/config.json` e torna privado; se `<ROOT>/config.json` já existir, o instalador preserva, então pare e pergunte antes que essa situação ocorra.

## 7. Rodar o instalador

Windows (PowerShell; substitua caminhos absolutos reais):

```powershell
$Root = "<ROOT>"
$Config = "<STAGE>\config.json"
Set-Location "<REPO>\ponte\instalacao"
powershell -ExecutionPolicy Bypass -File .\instalar-windows.ps1 -PonteExe ..\bridge\app\ponte.exe -Config $Config -Root $Root
```

Linha esperada: `INSTALL_OK tarefa=PonteBlood ...`. O script cria a raiz com DACL privada, copia o binário para `bin\ponte.exe`, copia `config.json` se não existir, roda `bin\ponte.exe create <ROOT>` (imprime `CREATE_OK` ao criar o banco) e registra a Tarefa Agendada de logon `PonteBlood` com reinício e log em `<ROOT>\ponte.log`. Ele não inicia a tarefa. Mantenha `$Root` definido como `<ROOT>` no PowerShell para os comandos seguintes; se abrir outra sessão PowerShell, defina de novo. Se o script lançar erro (config inválida, falha de DACL, `ponte create` falhou), pare e relate; não contorne.

macOS (bash; exporte `PONTE_BLOOD_DATA` somente se o usuário escolheu raiz personalizada):

```bash
export PONTE_BLOOD_DATA="<ROOT>"   # omita esta linha para usar $HOME/Library/Application Support/ponte-blood
cd "<REPO>/ponte/instalacao"
./instalar-mac.sh ../bridge/app/ponte "<STAGE>/config.json"
```

Saída esperada: `INSTALL_OK label=com.ponte.blood data=...`. Anote a `<ROOT>` real da saída se você omitiu `PONTE_BLOOD_DATA`. O script cria a raiz, `bin`, `secrets` e `commands` com modo 700, copia o binário para `bin/ponte`, copia `config.json` se não existir, escreve `~/Library/LaunchAgents/com.ponte.blood.plist` e faz bootstrap imediato do LaunchAgent. Ele não chama `ponte create`, então o agente vai falhar até o banco existir: vá imediatamente para o passo 8.

## 8. macOS: parar o agente e criar o banco

O Windows pula este passo: o instalador já rodou `ponte create`. No macOS:

```bash
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true
"<ROOT>/bin/ponte" create "<ROOT>"
```

Esperado: `CREATE_OK`. Se o comando disser `already_locked`, confirme que o agente/processo parou de verdade (não apague `.lock`); se disser `database_exists`, pare e pergunte, não sobrescreva. Ainda não inicie o agente de novo.

## 9. Gravar os segredos (o usuário grava; você nunca os exibe)

O instalador criou `<ROOT>/secrets` com permissões privadas. O usuário precisa gravar cada arquivo necessário diretamente (por exemplo, no editor dele ou por entrada oculta no terminal dele). Não peça para ele colar o valor no chat e não imprima nem leia o conteúdo do arquivo. Você pode entregar modelos para o usuário rodar por conta própria; nunca rode um comando que lê segredo cujo transcrito você consegue ver. Depois que o usuário disser que gravou os arquivos, verifique somente existência, permissões e formato.

Arquivos necessários (somente para canais ligados que precisam):

- `<id>.output` — para cada canal ligado com `output` webhook.
  - `auth: "bearer"`: uma linha, somente caracteres de token `[A-Za-z0-9._~+/=-]` (quebra de linha final é permitida). O receptor precisa aceitar `Authorization: Bearer <segredo>` e devolver HTTP 200.
  - `auth: "standard-webhooks"`: uma linha `whsec_<base64>` (o base64 precisa decodificar para uma chave HMAC não vazia). O receptor precisa verificar `webhook-id`, `webhook-timestamp` e `webhook-signature: v1,<base64 do hmac_sha256 de "<webhook-id>.<timestamp>.<body>">` e devolver HTTP 202.
- `<id>.input` — para cada canal ligado com `input` `http_api` ou `http_inbox`: uma linha com token bearer, mesmo conjunto de caracteres, gerado por canal. Para `http_api` precisa ter no mínimo 32 caracteres e ser único por canal (segredos iguais em canais `http_api` ligados impedem a partida com `ERROR kind=http_api_secret`). O serviço de inbox externo precisa aceitá-lo como `Authorization: Bearer <segredo>` no `GET <url>?since=N`. Gere sem exibir:
  - macOS: `umask 077; openssl rand -base64 32 > "<ROOT>/secrets/<ID>.input"; chmod 600 "<ROOT>/secrets/<ID>.input"`
  - Windows PowerShell: `$b = New-Object byte[] 32; [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b) | Set-Content -NoNewline -Encoding ascii "$Root\secrets\<ID>.input"` (crie diretamente dentro de `<ROOT>\secrets` para herdar a DACL privada).
- `<id>.totp` — para cada canal ligado com `authenticator: true`: segredo Base32 (comprimento decodificado 10–128 bytes; recomendado 20 bytes aleatórios = 32 caracteres Base32; padding/quebra de linha opcionais). O usuário também precisa cadastrar o mesmo segredo em um aplicativo autenticador. O formato da URI otpauth é `otpauth://totp/<NAME>:<CHANNEL_ID>?secret=<BASE32>&issuer=<NAME>&algorithm=SHA1&digits=6&period=30`. O usuário pode gerar um segredo localmente sem exibir, por exemplo `python3 -c "import base64,secrets,sys; sys.stdout.write(base64.b32encode(secrets.token_bytes(20)).decode()+'\n')" > "<ROOT>/secrets/<ID>.totp"` e `chmod 600`; não há comando de CLI da ponte para cadastrar TOTP.

Verificação de permissões (nunca exiba o conteúdo):

- macOS:
  ```bash
  ls -ld "<ROOT>" "<ROOT>/secrets"   # esperado drwx------ (700), dono é o usuário atual
  ls -l "<ROOT>/secrets"              # esperado -rw------- (600) para cada segredo
  ```
  Se um canal usa `command_folder`, confira também que a pasta é `drwx------` (700). Verifique formato sem imprimir o valor, por exemplo `test -s <arquivo>` e `grep -Eq '^[A-Za-z0-9._~+/=-]+$' <arquivo>` (bearer/input), `grep -Eq '^whsec_[A-Za-z0-9+/=]+$' <arquivo>` (standard-webhooks), `grep -Eq '^[A-Z2-7]+=*$' <arquivo>` (TOTP). Se o modo estiver aberto demais, `chmod 600 "<ROOT>/secrets/<arquivo>"` é permitido; nunca use permissões mais amplas. Não crie hardlinks nem symlinks.
- Windows:
  ```powershell
  icacls "$Root"
  icacls "$Root\secrets"
  icacls "$Root\secrets\<file>"
  ```
  Todo ACE allow precisa ser somente do usuário atual, SYSTEM, Administrators (ou OWNER RIGHTS); não pode haver Everyone/Users/Authenticated Users. Os arquivos precisam ser arquivos regulares dentro de `<ROOT>\secrets` (sem symlinks/junctions/hardlinks). Se um arquivo escrito pelo usuário tiver ACEs extras, peça para ele criar diretamente dentro de `<ROOT>\secrets` para herdar a DACL protegida; não amplie permissões você mesmo.

Comportamento se faltar ou estiver inválido:
- Segredo de webhook ausente/inválido pausa o canal; o log do daemon mostra `RUN status=alert kind=channel_paused reason=secret_missing|secret_unsafe|secret_invalid|secret_empty|secret_too_large|secret_auth_invalid`. A pausa fica gravada no banco da ponte, NÃO sai com reinício e não existe comando para retomar. Por isso, deixe todos os segredos corretos antes da primeira partida; se um canal já estiver pausado, pare e relate ao usuário.
- `<id>.totp` ausente/inválido com `authenticator: true` registra `RUN status=alert kind=totp_not_enrolled count=<N>` na partida e o canal só consegue negar aprovações.
- `<id>.input` ausente/inválido/curto/repetido em canal `http_api` ligado impede a partida do daemon (`ERROR kind=http_api_secret ...`) e nenhuma porta abre. `<id>.input` ausente/inválido no `http_inbox` impede a consulta/resposta; não presuma sucesso sem teste real.

## 10. Emitir e verificar os dois tokens (serviço precisa estar parado)

Confirme primeiro que o serviço está parado: no Windows a tarefa não está rodando e não há processo `ponte.exe run` para `<ROOT>`; no macOS depois do `launchctl bootout` e sem processo `ponte run` para `<ROOT>`. Todos os comandos abaixo falham com `already_locked` se o daemon estiver rodando.

`--home`, `--t3-home` e `--tmp` são opcionais: quando omitidos, a ponte resolve `HOME`/`USERPROFILE`, `T3CODE_HOME` ou `<home>/.t3`, e `<ROOT>/tmp` (criado privado). Flags explícitas vencem os padrões; você pode passá-las como abaixo. Crie uma pasta temporária privada para a CLI do T3 se passar `--tmp`:
- macOS: `mkdir -p -m 700 "<ROOT>/tmp"`
- Windows PowerShell: `New-Item -ItemType Directory -Force -Path "$Root\tmp" | Out-Null`

### 10.1 `login-mcp` (token de eventos só-leitura, OAuth no navegador)

- macOS: `"<ROOT>/bin/ponte" login-mcp "<ROOT>"`
- Windows: `& "$Root\bin\ponte.exe" login-mcp "$Root"`

A ponte sobe um servidor temporário de callback em `127.0.0.1:<porta efêmera>/callback` e imprime uma linha `AUTH_URL <url>`. Mostre essa URL ao usuário e peça para abrir no navegador na mesma máquina, entrar no T3 Code e aprovar o consentimento. Não aprove por ele e não leia nem copie tokens. O comando espera até 300 segundos por padrão (`--timeout-ms <ms>` é aceito se precisar de mais tempo). Linhas de sucesso: `LOGIN_OK ...` e `SAVE_OK kind=mcp`. Erros são `ERROR kind=token_error detail=...` ou `LOGIN_ERR ...`; pare e relate. O escopo do token é `orchestration:read`; a ponte grava a expiração devolvida pelo T3 (nominalmente 30 dias). Usa `installation.name` a menos que `--name` seja passado; use o mesmo nome nos dois tokens.

### 10.2 `issue-operate` (token de operação, CLI do T3)

- macOS:
  ```bash
  "<ROOT>/bin/ponte" issue-operate "<ROOT>" --home "$HOME" --t3-home "<T3_DATA_DIR>" --tmp "<ROOT>/tmp"
  ```
  Use `<T3_DATA_DIR>` = o `T3CODE_HOME` do usuário (padrão `$HOME/.t3`).
- Windows PowerShell (caminhos nativos com unidade, não caminhos `/c/...` do Git Bash):
  ```powershell
  & "$Root\bin\ponte.exe" issue-operate "$Root" --home "$env:USERPROFILE" --t3-home "<T3_DATA_DIR>" --tmp "$Root\tmp"
  ```
  Use `<T3_DATA_DIR>` = o `T3CODE_HOME` do usuário, por exemplo `C:/Users/<YOU>/.t3`.

A ponte executa `<t3_cli> auth session issue --scope orchestration:read --scope orchestration:operate --ttl 90d --label <NAME> --subject <NAME> --token-only` com ambiente mínimo e valida/guarda o token. Ela nunca imprime o token. Esperado: `SAVE_OK kind=operate`. Se falhar, relate o `ERROR kind=... detail=...` exato e pare. No Windows com `t3.cmd` falha com `ERROR kind=token_error detail=spawn: caminho da CLI invalido ou nao absoluto`; não há contorno suportado no repositório — não edite a config para um programa falso, não crie wrappers e não insira tokens no banco. Sem o token de operação o daemon ainda pode enviar notificações se o token `mcp-read` estiver válido, mas aprovações/respostas/`t3.pending` pela ponte falham com `no_token`, e o daemon registra `RUN status=alert kind=operate_token reason=missing`; `t3.start`/`t3.send` continuam funcionando pelo `t3.cmd`.

### 10.3 `verify-stored` (checagem ao vivo contra o T3)

- macOS: `"<ROOT>/bin/ponte" verify-stored "<ROOT>"`
- Windows: `& "$Root\bin\ponte.exe" verify-stored "$Root"`

Esperado: código de saída 0 e linha `VERIFY mcp=Accepted operate=Accepted operate_ws=ok`. Ele testa o T3 com a chamada MCP `events/poll` e com o WebSocket de operação `orchestration.subscribeShell`. Se algum valor não for Accepted/ok, pare e relate a linha exata; não continue alegando sucesso. Essa checagem exige os dois tokens. Se o token de operação foi deliberadamente não emitido (limitação do `t3.cmd` no Windows), este comando não pode passar; registre o estado dos tokens pelo log do daemon (`TOKENS mcp=... operate=Absent`) e marque a verificação do token de operação como não feita.

## 11. Iniciar o serviço

Windows (PowerShell):

```powershell
Start-ScheduledTask -TaskName PonteBlood
Get-ScheduledTask -TaskName PonteBlood | Select-Object TaskName, State
Get-Content "<ROOT>\ponte.log" -Tail 40
```

A tarefa também inicia no logon e reinicia em falha a cada minuto. Procure `RUN_OK channels=<N> command_folder=<M> inbox=<K> http_api=<H>` e nenhum `ERROR kind=...` fatal. Se `ponte.log` mostrar `already_locked`, há outro processo da ponte rodando; pare e pergunte.

macOS:

```bash
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
tail -n 40 "<ROOT>/ponte.log"
```

O LaunchAgent está carregado com `RunAtLoad` e `KeepAlive`; depois do bootout/bootstrap ele inicia `bin/ponte run <ROOT>` e grava o log em `<ROOT>/ponte.log`. Procure `RUN_OK channels=<N> command_folder=<M> inbox=<K> http_api=<H>` e nenhum erro fatal. Se falhar, os logs se repetem a cada ~10 segundos; pare com `launchctl bootout "gui/$(id -u)/com.ponte.blood"` e relate.

## 12. Verificar com um aviso real inofensivo e uma aprovação real inofensiva

Nunca alegue sucesso sem prova. Use o(s) canal(is) configurado(s) e relate cada resultado.

1. Checagem do caminho de entrada (somente para os adaptadores de entrada configurados):
   - `http_api`: mande um comando inofensivo `t3.status` com `id` único (formato `[A-Za-z0-9][A-Za-z0-9._-]*`) para `http://127.0.0.1:<porta>/v1/commands` com `Content-Type: application/json` e `Authorization: Bearer` de `<ROOT>/secrets/<id>.input` (leia em variável/pipeline sem imprimir; veja os exemplos curl/PowerShell em `docs/pt-BR/commands.md` ou `docs/en/commands.md`). Espere HTTP 200 e `"ok":true` com objeto `result`. 401/403 significa segredo, Host ou Origin errado; `already_locked` não se aplica aqui. Não imprima o segredo.
   - `command_folder`: escreva atomicamente `<COMMAND_FOLDER>/inbox/<id>.json` (arquivo temporário + rename), do usuário atual e modo 600 no POSIX, contendo `{"id":"<id>","type":"t3.status"}`; o `id` do JSON precisa ser igual ao nome do arquivo. Espere até ~10 s por `<COMMAND_FOLDER>/outbox/<id>.json` e espere `"ok":true`. Se falhar ou estourar o tempo, pare e relate.
   - `http_inbox`: o serviço de inbox externo precisa entregar as respostas; você não pode fabricá-las. Confirme que o canal tem saída webhook funcionando e que o serviço do usuário está pronto.
2. Aviso e aprovação reais de uma thread: peça ao usuário para criar uma thread de teste inofensiva em um projeto descartável/fora de produção no T3 Code, em um modo de permissão que pergunta antes de rodar comandos, e pedir ao agente dela para rodar um comando inofensivo como `echo ponte-test-ok`. (Se o nível do usuário for `all`, uma thread inofensiva que conclui também gera `run.completed`; em `important`/`requests` esse evento é filtrado, então o próprio pedido de aprovação é o aviso real.)
   - Espere o receptor de webhook configurado mostrar `request.opened` (o payload canônico tem `type`, `text`, `thread.title`, `request.kind`, `request.ref`, `request.code`, `request.expires_at`; `max` leva o mesmo texto e tags `ref:`/`code:`; `muse` leva texto/estado/título sem ref/code — se o formato for `muse`, chame `t3.pending` para obter o `ref` daquele canal). Confirme que o receptor devolveu HTTP 200 para `bearer` ou 202 para `standard-webhooks`. Se nada chegar, inspecione `<ROOT>/ponte.log` em busca de `channel_paused`/erros e relate a falha; não alegue entrega.
   - Mostre o pedido pendente (título/resumo) ao usuário e pergunte explicitamente se deve aprovar ou negar (nunca decida por ele). Se o canal tem `authenticator: true` e o usuário escolher aprovar, peça ao usuário o código TOTP de 6 dígitos atual do aplicativo autenticador naquele momento; não guarde nem registre o código. Envie `t3.answer` pelo adaptador de entrada do canal com um `id` novo, o `ref` do aviso ou do `t3.pending`, `decision` `approve` ou `deny`, `user_approved: true` e `totp` ao aprovar com `authenticator: true`. `t3.answer` usa só `ref`, nunca `code`; cada tentativa nova precisa de `id` novo (repetir o mesmo id depois de TOTP errado devolve a mesma falha), e o mesmo id serve só para repetir após queda de conexão. Se o resultado for `interrupted`, o comando pode ter executado: confira antes de tentar de novo com id novo. `user_approved: true` é a sua declaração da decisão explícita do usuário, não é prova.
     - `http_api`: faça POST do envelope JSON para `http://127.0.0.1:<porta>/v1/commands` com o segredo Bearer do canal (não imprima o segredo). Espere HTTP 200 e `"ok":true` com `result.outcome` `"confirmed"` e `result.decision` `"accept"`/`"decline"` (ou `"answer"` para pergunta com `text`).
     - `command_folder`: escreva atomicamente `<COMMAND_FOLDER>/inbox/<id>.json` com o mesmo envelope JSON (id igual ao nome do arquivo); leia `<COMMAND_FOLDER>/outbox/<id>.json` e espere `"ok":true` e `outcome` `"confirmed"`.
     - `http_inbox`: o serviço de inbox externo precisa entregar o payload de resposta descrito na seção 2 (com `ref`, `code` e `totp` para aprovar quando o autenticador está ligado); confirme com o usuário que o serviço dele enviou e valide o resultado pelo aviso resolvido/thread.
   - Confirme o desfecho: espere um webhook `request.resolved` em qualquer nível; se o nível for `all`, espere `run.completed` depois que a thread terminar; confirme no T3 Code que o comando inofensivo realmente rodou (ou foi negado conforme escolha) e a thread terminou. Se o usuário escolheu `deny`, confirme que a thread mostra a negação e o aviso resolvido chegou.
3. Diagnóstico opcional depois de parar o serviço: `"<ROOT>/bin/ponte" report "<ROOT>" --since "<YYYY-MM-DDTHH:MM:SSZ>"` imprime uma linha JSON por fato gravado (`type`, `recorded_at`, `occurred_at`, `title`, `channels`, `silent`). Isso só mostra fatos gravados no banco local, não prova que o webhook foi entregue, e falha com `already_locked` enquanto o serviço roda.
4. Relate ao usuário: caminhos exatos de instalação, estado do serviço, estado dos tokens (emitido/verificado/ausente), arquivos de segredo presentes e privados (nunca valores), cada teste PASSOU/FALHOU com prova concreta (linha de log, campos do resultado do comando, recebimento/status do webhook, desfecho da thread no T3) e todo item que não pôde ser verificado (por exemplo Windows `t3.cmd` sem token de operação, respondedor http_inbox não pronto ou notificação não recebida). Não declare a instalação bem-sucedida se uma checagem obrigatória não tiver prova. Limpe a thread/pedidos de teste se o usuário pedir.

## 13. Como desfazer

Remova somente o que esta instalação criou; peça ao usuário para confirmar os caminhos exatos antes de apagar. Apagar arquivos locais não revoga tokens do lado do T3.

Windows:
1. Pare o serviço se estiver rodando: `Stop-ScheduledTask -TaskName PonteBlood`; confirme que não sobrou processo `ponte.exe run` para `<ROOT>` (se sobrou da tarefa, identifique pela linha de comando e pergunte antes de parar).
2. Desregistre: `powershell -ExecutionPolicy Bypass -File "<REPO>\ponte\instalacao\instalar-windows.ps1" -Uninstall -Root "<ROOT>"`. Isso só remove a Tarefa Agendada; dados, config e segredos ficam.
3. Revogue tokens no T3: a sessão de operação tem label/subject `<NAME>`; use `t3 auth session list` e `t3 auth session revoke <session-id>` (ou a UI de auth do T3 Code). Para o token OAuth `mcp-read`, revogue na UI de autorização/sessão do T3 Code ou com a CLI/ajuda do T3 (a ponte não tem comando de revogação para ele).
4. Depois de revogar, apague `<ROOT>` (banco, segredos, config, logs) e o arquivo de config de staging; apague `<REPO>` se o usuário não quiser o clone/toolchains. Nunca apague caminhos não relacionados.

macOS:
1. `launchctl bootout "gui/$(id -u)/com.ponte.blood"` e confirme que o processo `bin/ponte run` sumiu.
2. `rm -f "$HOME/Library/LaunchAgents/com.ponte.blood.plist"`.
3. Revogue tokens como acima (`t3 auth session list` / `t3 auth session revoke <id>` para a sessão de operação; revogue o token OAuth `mcp-read` na UI/CLI de auth do T3 Code).
4. Depois de revogar, remova `<ROOT>` (padrão `$HOME/Library/Application Support/ponte-blood`, ou o caminho personalizado `PONTE_BLOOD_DATA`), o config de staging e `<REPO>` se o usuário quiser. Nunca toque em outros LaunchAgents nem arquivos do usuário.

Nota de manutenção: `renew-mcp` (precisa do navegador de novo) e `renew-operate` também precisam rodar com o serviço parado; eles substituem os tokens salvos e revogam a sessão/token antigo quando confirmado. Não rode nenhum comando de token com o daemon rodando.
````
