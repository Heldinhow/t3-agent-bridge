# T3 Agent Bridge

**English** | [Português (Brasil)](README.pt-BR.md)

A standalone bridge written in [Blood](https://github.com/anomalyco/blood) 0.0.23 that connects **T3 Code** to external agents and channels. It watches T3 threads through T3's MCP event streams, sends webhook notifications when a thread needs approval, finishes, fails, or is cancelled, and accepts decisions back through a local command folder or an HTTP inbox, forwarding them to T3 over T3's internal WebSocket.

> Setting things up with a coding agent? Point it at [`AGENT_SETUP_PROMPT.md`](AGENT_SETUP_PROMPT.md).

> **Terminology — "mailbox"**: in this project, `mailbox` is a **local command folder**, not e-mail. It is a directory on the local machine where trusted local processes drop JSON command files and read JSON result files. The configuration key and the adapter are named `mailbox`.

## What it does and who it is for

T3 Agent Bridge is for people who run T3 Code locally and want to:

- get notified outside T3 when a thread finishes, fails, is cancelled, waits for approval, or waits for an answer;
- approve or deny tool calls, or answer questions, from another channel (a bot, a phone automation, a script, a local control process);
- keep a durable local record of notices, pending requests and answers;
- drive a small allowlisted set of T3 CLI actions from the same channels.

It is **not** a T3 Code plugin and does not read T3 Code's internal database. It is a separate process with its own SQLite state (`ponte.sqlite`), its own lock and its own secrets folder.

## Features

- **Events from T3 via MCP**: listens to the three MCP event streams (`thread.run_settled`, `thread.needs_input`, `thread.input_resolved`) using a read-only token with scope `orchestration:read`, plus periodic reconciliation with MCP thread list/read calls.
- **Six notice types**: `run.completed`, `run.failed`, `run.cancelled`, `request.opened`, `request.resolved`, `bridge.alert` (bridge/T3 connectivity, token refusal, insufficient scope, protocol incompatibility, recovery).
- **Per-channel levels**: `all`, `important` (default), `requests`. `bridge.alert` is delivered on every level.
- **Webhook output**: one webhook adapter with three wire formats (`canonical`, `muse`, `max`) and two authentication modes (`bearer`, `standard-webhooks`).
- **Durable outbox**: one FIFO queue per channel, independent workers, exponential retry from 1 s up to 60 s, per-channel pause on non-retryable failures, and 30-day cleanup.
- **Two input adapters**:
  - `mailbox` — a local command folder with a strict command allowlist, two execution lanes, durable request/response records and audit hashes;
  - `http_inbox` — a cursor/anchor-based poller for an HTTPS inbox endpoint returning `{count, messages}` and accepting `t3.answer` lines (`approve`/`deny`) with single-use `ref`/`code` and optional TOTP.
- **TOTP authenticator per channel** (optional, on by default): RFC 6238, HMAC-SHA1, 6 digits, 30 s step, 1-step clock window, single-use codes, single-use request `ref`/`code`, failure lockout.
- **Arbiter**: exactly one channel wins a request; duplicates, lost races, external decisions in T3, expired/cancelled requests and transport failures are handled deterministically and idempotently.
- **Local state only**: `ponte.sqlite` stores facts, outbox rows, requests, answers, refs, tokens, cursors and TOTP state. Tokens are stored in the database, never in the secrets folder and never printed.
- **Secure files**: POSIX owner/mode/ACL checks and symlink/hardlink refusal; Windows protected DACL checks and reparse-point refusal; roots and files created privately by the installers and by the bridge.
- **Single instance**: an exclusive lock (`<root>/.lock`) serializes the daemon and every CLI command.
- **CLI utilities**: token login/issuance/renewal/verification, diagnostics (`start`, `hold`), passive observation (`observe`) and a read-only JSON report (`report`).
- **Works on macOS (arm64 build package), Linux (x86_64/arm64 build packages) and Windows (x86_64, Git Bash build; PowerShell installer)**. Installer scripts are provided for macOS and Windows; Linux has no installer script.

## Architecture

```mermaid
flowchart LR
  subgraph T3["T3 Code (local)"]
    MCP["MCP /mcp + OAuth<br/>read token: orchestration:read"]
    WS["Internal WebSocket<br/>/ws?orchestrationProtocol=2"]
  end

  subgraph Bridge["Bridge process (ponte run)"]
    EV["Event streams + reconciler"]
    DB[("ponte.sqlite<br/>facts, outbox, requests,<br/>refs, tokens, cursors, TOTP")]
    OB["Outbox per channel<br/>FIFO + retries"]
    MB["Mailbox task per channel<br/>local command folder"]
    HI["http_inbox poller per channel"]
    AR["Arbiter<br/>claim / winner / idempotency"]
  end

  WEB["Webhook receiver"]
  LOCAL["Local processes<br/>(mailbox files)"]
  INBOX["HTTPS inbox endpoint<br/>{count, messages}"]

  MCP -- "event streams + t3_thread_list/read<br/>(cursors, reconciliation)" --> EV
  EV --> DB
  DB --> OB
  OB -- "POST webhook<br/>bearer or standard-webhooks" --> WEB
  LOCAL -- "inbox/ID.json" --> MB
  MB -- "outbox/ID.json + done/ audit" --> LOCAL
  MB --> AR
  HI -- "GET ?since=N<br/>Bearer ID.input" --> INBOX
  INBOX -- "t3.answer lines" --> HI
  HI --> AR
  AR -- "claim, finish, refs, TOTP state" --> DB
  AR -- "orchestration.dispatchCommand<br/>runtime-request.respond" --> WS
  CB["Allowlisted commands<br/>hellt3r / hellt3a / hellt3w"] --> MB
  MB -- "orchestrate/pending/answer,<br/>issue/renew, T3 CLI writes" --> WS
  MB -- "T3 CLI (native binary)" --> CLI["paths.t3_cli"]
```

Key points:

- **T3 Code is watched through MCP**, not through its database. The bridge opens three event streams and stores its cursor for each one in `ponte.sqlite`. A periodic reconciler (every `intervals.reconcile_s`, default 60 s) calls `t3_thread_list`/`t3_thread_read` through MCP to cover gaps, emit a baseline, close requests resolved outside the bridge, and notice recent unfinished runs.
- **All bridge state is local** in `<root>/ponte.sqlite`: facts, per-channel outbox rows, requests, answers, single-use refs, tokens, cursors and TOTP state. The T3 internal database is never opened.
- **The arbiter decides the winner** of each request and sends the decision to T3 using the internal WebSocket handshake (`/ws?orchestrationProtocol=2`) and the single write call `orchestration.dispatchCommand` with type `runtime-request.respond` (approval decisions `accept`/`decline`, or question answers).
- **The outbox** delivers notice payloads to webhooks. It retries transient failures and pauses channels on configuration/permanent failures. A channel can have no output (then it just stores events, but see the `http_inbox` caveat in [Known limitations](#known-limitations)).
- **Inputs**: each enabled channel may have one input adapter. `mailbox` is a local command folder; `http_inbox` polls an external inbox over HTTPS with a bearer token. Both feed the same arbiter.
- **One process**: `ponte run <root>` runs event streams, reconciler, outbox, one mailbox task per mailbox channel, one inbox poller per `http_inbox` channel, request recovery and cleanup. A clean stop (SIGTERM/SIGINT, CTRL_BREAK on Windows) closes the database, releases the lock and prints `SHUTDOWN_OK`.

## Requirements

- **OS / platform**
  - macOS arm64 (pinned Blood package in `ponte/preparar-unix.sh`);
  - Linux x86_64 or arm64 (same prepare script; no installer script, run `ponte run` under your own supervisor);
  - Windows x86_64 with **Git Bash** (pinned package in `ponte/preparar-windows.sh`) and PowerShell for the installer.
- **Build tools**: `bash`, `git`, `curl`, `tar` (Windows prepare uses `C:/Windows/System32/tar.exe`), `sha256sum` or `shasum`. The prepare scripts download Blood 0.0.23 from GitHub releases, verify its SHA-256, clone the pinned Blood source commit (`f3fc22cb0beab5bef698feaf274a7d472deb61af`) and keep both under ignored folders (`ponte/toolchain*`, `ponte/blood-repo`) — Blood is downloaded, not included in this repository.
- **Runtime dependency for webhooks and `http_inbox`**: `curl` at the path the bridge uses: `/usr/bin/curl` on macOS/Linux or `C:/Windows/System32/curl.exe` on Windows. The bridge invokes it without a shell, with `--noproxy *`, without following redirects, with a minimal environment; headers (secrets) are passed through stdin `--config -`.
- **T3 Code** installed and running locally, reachable only on loopback:
  - `t3.address` must be `http://127.0.0.1:<port>` or `http://localhost:<port>` (plain HTTP, explicit port, no userinfo/path/query/fragment; optional trailing `/`).
  - MCP endpoint `/mcp` with OAuth discovery/PKCE and the events extension (`2026-07-28` protocol in this build);
  - internal WebSocket `/ws?orchestrationProtocol=2`;
  - local T3 CLI for `issue-operate`/`renew-operate` and for the mailbox `hellt3a.py issue-token|renew` and `hellt3w.py ...` commands. `paths.t3_cli` must be an absolute path. On Windows it must be a native `.exe` or `.com`; `.cmd`/`.bat` are refused (see [Known limitations](#known-limitations)).
- **For running tests only** (not for running the production binary): Python 3, and T3 Code for the isolated-T3 suites (`token`, `mcp`, `app`, parts of `status`, `events`, `ws_t3`, `arbiter`).

## Installation

All examples use placeholders. Replace `<ROOT>`, `<HOME>`, `<T3_HOME>`, `<T3_PORT>`, `<CHANNEL_ID>`, `<INSTALLATION_NAME>` and example domains with your own values. Never put real tokens or personal paths in a public fork.

### 1. Clone and build

Clone the public repository:

```sh
git clone https://github.com/Heldinhow/t3-agent-bridge.git
cd t3-agent-bridge
```

**macOS** (Git Bash not needed):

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

`ponte/env.sh` and `ponte/env-win.sh` put the local Blood toolchain first in `PATH`, enable offline/local package mode and point the official package repository at `ponte/blood-repo`. The package cache is kept outside the repository (in `$XDG_CACHE_HOME` or `%LOCALAPPDATA%`).

**Linux**: use the macOS build steps with `ponte/preparar-unix.sh` and `ponte/env.sh`; there is no installer script. Create a private root directory yourself (`0700`), put a private `config.json` (`0600`) in it, run `create`, issue tokens while the daemon is stopped, then run `ponte run <root>` from your supervisor.

### 2. Create and edit the configuration

The example configuration is [`ponte/instalacao/config.example.json`](ponte/instalacao/config.example.json). It contains three sample channels (`muse` with a mailbox input, `max` with `http_inbox`, and a disabled channel) and placeholder URLs. Copy it and edit it for your machine:

```sh
cp ponte/instalacao/config.example.json ponte/instalacao/config.json
chmod 600 ponte/instalacao/config.json
```

Things you must change before installing:

- `t3.address` — the actual loopback address/port of your T3 Code server. The example uses `http://127.0.0.1:4891`; set the port your T3 server listens on.
- `paths.t3_cli` — absolute path of the T3 CLI executable. On macOS this is often the T3 Code CLI shim `t3` under your T3 home (`$T3CODE_HOME/bin/t3`, default `~/.t3/bin/t3`); on Linux use the `t3` binary path. On Windows it must be a native `.exe` or `.com` (not the desktop app's `t3.cmd`; see [Known limitations](#known-limitations)).
- Mailbox paths in `input.path` must be absolute for the target OS (`/...` on POSIX; `C:/...` or `C:\...` on Windows). The supplied example uses a Linux-style placeholder and is not writable on macOS/Windows as-is; point it at a folder inside `<ROOT>` or another private absolute folder.
- Webhook URLs (`output.url`) must be HTTPS with a valid host, or plain HTTP only for loopback (`127.0.0.1` / `[::1]`). `http_inbox.url` must be HTTPS.
- Channel IDs and `installation.name` must be lowercase (`[a-z0-9]` start, `[a-z0-9-]` for installation names; `[a-z0-9_-]` for channel IDs).
- Keep `config.json` private: POSIX mode with no group/other bits (use `0600`), or a Windows DACL restricted to the current user, SYSTEM and Administrators. The bridge refuses loose permissions, symlinks/hardlinks and unknown/secret-looking keys.

You can find the complete field reference below in [Configuration reference](#configuration-reference).

### 3. macOS installation and first-time setup

The macOS installer creates `~/Library/Application Support/ponte-blood` (or `$PONTE_BLOOD_DATA`), copies the binary and configuration (without overwriting an existing `config.json`), creates `bin/`, `secrets/` and `mailbox/`, writes `~/Library/LaunchAgents/com.ponte.blood.plist` and loads it with `launchctl bootstrap`.

```sh
cd ponte/instalacao
./instalar-mac.sh ../bridge/app/ponte ./config.json
cd ../..
```

> **Order matters.** The installer loads the LaunchAgent immediately (`RunAtLoad` + `KeepAlive`), before the database and tokens exist. It also does **not** run `ponte create` (the Windows installer does). Every bridge command takes the instance lock, and the daemon holds it while running. Therefore: stop the freshly loaded agent, finish setup, then load it again.

```sh
ROOT="$HOME/Library/Application Support/ponte-blood"

# 1. Stop the LaunchAgent so no daemon holds the lock.
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true

# 2. Create the database (config.json must already be in $ROOT).
"$ROOT/bin/ponte" create "$ROOT"

# 3. Create secret files in "$ROOT/secrets" with mode 0600 and the TOTP file
#    (see "Secrets and permissions" and "TOTP enrollment" below) BEFORE starting the daemon.

# 4. Issue the two T3 tokens while the service is stopped.
"$ROOT/bin/ponte" login-mcp "$ROOT" --timeout-ms 300000
"$ROOT/bin/ponte" issue-operate "$ROOT" --home "$HOME" --t3-home "$HOME/.t3" --tmp "${TMPDIR:-/tmp}"

# 5. Verify both tokens.
"$ROOT/bin/ponte" verify-stored "$ROOT"

# 6. Start the LaunchAgent again.
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
tail -n 20 "$ROOT/ponte.log"
```

Expected markers:

- `login-mcp`: prints `AUTH_URL <url>`, waits for the local OAuth callback, then `SAVE_OK kind=mcp`.
- `issue-operate`: `SAVE_OK kind=operate`.
- `verify-stored`: `VERIFY mcp=Accepted operate=Accepted operate_ws=ok` (exit 0).
- daemon log: `RUN_OK channels=<n> mailbox=<n> inbox=<n>` and periodic `RUN facts=... queued=... streams=... uptime_s=...` lines.

If you edit `config.json` or secret files later, stop the agent (`launchctl bootout "gui/$(id -u)/com.ponte.blood"`), make the change, then `launchctl bootstrap` again. Restarting is also required after adding/changing channels or secrets.

### 4. Windows installation and first-time setup

Run the installer from PowerShell at the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File .\ponte\instalacao\instalar-windows.ps1 `
  -PonteExe .\ponte\bridge\app\ponte.exe `
  -Config .\ponte\instalacao\config.json
```

The default root is `%LOCALAPPDATA%\ponte-blood` (use `-Root` to change it). The installer:

- creates the root with a protected DACL (current user, SYSTEM, Administrators);
- creates `bin\`, `secrets\`, `mailbox\`;
- copies the binary to `bin\ponte.exe`;
- copies `config.json` only if it does not already exist (existing config is preserved);
- runs `ponte.exe create <root>` (creates `ponte.sqlite`);
- registers the Scheduled Task `PonteBlood` to run at logon, with restart on failure and output redirected to `ponte.log`.

The task is **not** started by the installer; it will run at the next logon. Complete the first-time setup while it is stopped (if you started it or logged in already, stop it first):

```powershell
$ROOT = Join-Path $env:LOCALAPPDATA "ponte-blood"
Stop-ScheduledTask -TaskName PonteBlood -ErrorAction SilentlyContinue

# Create secret files in "$ROOT\secrets" before starting the daemon.
# Files created inside the installed private root inherit its protected DACL.
# See "Secrets and permissions" and "TOTP enrollment".

& "$ROOT\bin\ponte.exe" login-mcp $ROOT --timeout-ms 300000
& "$ROOT\bin\ponte.exe" issue-operate $ROOT --home $env:USERPROFILE --t3-home (Join-Path $env:USERPROFILE ".t3") --tmp $env:TEMP
& "$ROOT\bin\ponte.exe" verify-stored $ROOT

Start-ScheduledTask -TaskName PonteBlood
Get-Content "$ROOT\ponte.log" -Tail 20
```

Notes:

- If your configuration has a custom `installation.name`, the session label/subject defaults to it; add `--name <INSTALLATION_NAME>` to override explicitly.
- `--t3-home` must be the T3 Code data directory (the `T3CODE_HOME` value; T3 Code's default is `~/.t3`, on Windows `%USERPROFILE%\.t3`). `--home` is the user profile passed as `HOME`/`USERPROFILE` to the T3 CLI.
- `issue-operate` fails if `paths.t3_cli` is a `.cmd`/`.bat` file. See [Known limitations](#known-limitations).
- The Windows installer calls `ponte create` unconditionally. Re-running it on a root that already has `ponte.sqlite` fails with `database_exists` (existing config is preserved, but the script exits with an error). Use the update procedure in [Verifying, updating and uninstalling](#verifying-updating-and-uninstalling) instead of re-running the installer.

### 5. T3 token issuance

Two tokens are needed:

| Token in DB | Scope | Obtained by | Used for |
| --- | --- | --- | --- |
| `mcp-read` | `orchestration:read` | `ponte login-mcp <root> [--timeout-ms <ms>]` | MCP event streams, `t3_thread_list`, `t3_thread_read` (reading only) |
| `t3-operate` | `orchestration:read orchestration:operate` | `ponte issue-operate <root> --home <dir> --t3-home <dir> --tmp <dir>` (runs the T3 CLI) | reading pending requests, sending approvals/answers over the internal WebSocket |

`login-mcp` performs OAuth 2.0 Authorization Code + PKCE S256 against T3's loopback OAuth endpoints, registers a dynamic client, opens a temporary callback listener on `127.0.0.1:<random>/callback`, prints `AUTH_URL <url>` (it does not open a browser itself), exchanges the code, validates scope `orchestration:read`, and stores the token in `ponte.sqlite`. Open the URL in a browser on the same machine and approve it; the callback answers “Aprovado. Pode fechar esta janela.” on success. The token lifetime comes from T3's token response; there is no refresh token stored, so renewal means running the login again. `login-mcp` does not need the T3 CLI, so it also works on Windows with a `t3.cmd` shim.

`issue-operate` executes your configured T3 CLI (absolute native path in `paths.t3_cli`) with the equivalent of:

```text
t3 auth session issue --scope orchestration:read --scope orchestration:operate --ttl 90d --label <name> --subject <name> --token-only
```

using a minimal environment (`HOME=<--home>`, `T3CODE_HOME=<--t3-home>`, `TMPDIR/TEMP=<--tmp>`, no user `PATH` on POSIX, minimal Windows variables on Windows). It validates the token claims (subject/label, exact scopes, 90-day TTL, session id), stores it as `t3-operate`, and prints `SAVE_OK kind=operate`. Pass `--prazo-ms <ms>` to change the T3 CLI timeout (default 30000 ms) and `--name <session>` to override the session label/subject (default: `installation.name`). Existing sessions with the same subject/label other than the stored session are listed as `ORPHANS ...`; they are not revoked automatically.

**The daemon needs an unexpired `mcp-read` token**: if it is absent or expired, `ponte run` exits with `mcp_token_missing` and the installer service keeps retrying. An absent/expired `t3-operate` token does **not** stop the daemon; it logs `RUN status=alert kind=operate_token reason=missing|expired`, notifications still flow, and commands that need operate (approvals, answers, `pending`, `issue-token`, `renew`) refuse with `NO_TOKEN`.

All CLI commands acquire the same `.lock` in `<root>`. Stop the service before running `create`, `start`, `hold`, `login-mcp`, `issue-operate`, `renew-mcp`, `renew-operate`, `verify-stored`, `observe`, `report`, or a second `run`; otherwise you get `ERROR kind=already_locked ...`.

## Configuration reference

`config.json` is a single UTF-8 JSON object, at most **65536 bytes**. Unknown keys, duplicate keys, invalid types, and keys whose names contain `token`, `secret`, `password` or `bearer` (case-insensitive) are rejected. The file must be private (see [Secrets and permissions](#secrets-and-permissions)). `version` must be exactly `2`.

### Top-level fields

| Field | Required | Default | Rules |
| --- | --- | --- | --- |
| `version` | yes | — | Integer `2` only. |
| `installation` | no | `{"name":"ponte-blood","locale":"pt-BR"}` | Object with only `name` and `locale`. `name`: 1–48 chars, `[a-z0-9][a-z0-9-]*`. `locale`: `pt-BR` or `en`; controls notice text language. |
| `t3` | yes | — | Object with only `address`. `address` must be `http://127.0.0.1:<port>` or `http://localhost:<port>` (plain HTTP, explicit valid port, no userinfo, no path/query/fragment except optional trailing `/`), max 4096 chars. |
| `channels` | yes | — | Array of channel objects, max **16**. May be empty. Channel `id`s must be unique. |
| `paths` | yes | — | Object with only `t3_cli`. `t3_cli` is required, absolute, no control/NUL, max 4096 chars. POSIX: starts with `/`. Windows: drive-absolute (`X:\...` or `X:/...`, no other `:`). At runtime the Windows token/T3CLI code additionally accepts only `.exe`/`.com`. |
| `intervals` | no | `{"reconcile_s":60}` | Object with only `reconcile_s`. Integer 5–3600. Interval of MCP reconciliation passes. |
| `limits` | no | see below | Object with only the four keys below. |

### `limits`

| Field | Default | Range | Used for |
| --- | --- | --- | --- |
| `mailbox_request_bytes` | 524288 | 1024–16777216 | Maximum request file size read from a mailbox `inbox/`. |
| `mailbox_output_bytes` | 200000 | 1024–16777216 | Maximum captured output for `hellt3w.py` T3 CLI commands. |
| `webhook_body_bytes` | 1048576 | 1024–16777216 | Maximum outbound webhook body size and maximum `http_inbox` HTTP response body size. |
| `request_timeout_s` | 600 | 1–3600 | Ceiling for token CLI operations from the mailbox (converted to ms, capped at 60 s in the mailbox handler). |

### Channel fields

| Field | Required | Default | Rules |
| --- | --- | --- | --- |
| `id` | yes | — | 1–32 chars, `[a-z0-9][a-z0-9_-]*`; reserved value `external` rejected; unique. Also determines secret file names. |
| `enabled` | no | `true` | Boolean. Disabled channels get no notices, no outbox worker, no mailbox/inbox task. |
| `level` | no | `important` | `all`, `important`, or `requests`. See the levels table. |
| `authenticator` | no | `true` | Boolean. When `true`, approving a request on this channel requires a valid TOTP code plus the request `ref`/`code`. Denying does not require TOTP. See [TOTP enrollment](#totp-enrollment) and [Approvals and answers](#approvals-and-answers). |
| `output` | no | — | Optional object; only adapter `webhook`. If omitted, nothing is delivered for this channel. |
| `input` | no | — | Optional object; adapters `mailbox` or `http_inbox`. If omitted, no commands/answers are read for this channel. |

`output` object (only when present):

| Field | Required | Default | Rules |
| --- | --- | --- | --- |
| `adapter` | yes | — | Must be `webhook`. Unknown adapters rejected. |
| `url` | yes | — | HTTPS URL with valid host, or HTTP only for loopback (`http://127.0.0.1[:port]...` / `http://[::1][:port]...`). No userinfo, no spaces/controls, max 4096 chars. For HTTP loopback, fragments are refused. |
| `auth` | no | `bearer` | `bearer` or `standard-webhooks`. |
| `format` | no | `canonical` | `canonical`, `muse`, or `max`. |

`input` object (only when present):

| Field | Required | Default | Rules |
| --- | --- | --- | --- |
| `adapter` | yes | — | `mailbox` or `http_inbox`. |
| `path` (mailbox) | yes | — | Absolute path (POSIX `/...`; Windows drive-absolute without extra `:`), no control chars, max 4096 chars. It is created/prepared privately by the daemon (`inbox/`, `outbox/`, `done/` inside it). |
| `url` (http_inbox) | yes | — | Must be `https://` with a valid host (no `http://`, no userinfo; max 4096 chars). |
| `max_poll_s` (http_inbox) | no | `2` | Integer 1–60. Also bounds each poll's connect/total time (capped at 10 s when larger). |

Unknown keys inside `output`/`input`/`installation`/`t3`/`paths`/`intervals`/`limits` are rejected. The old top-level format without `version: 2` is not supported.

### Levels

The filter runs before rows are enqueued. `bridge.alert` is delivered on all levels.

| Notice type | `all` | `important` (default) | `requests` |
| --- | --- | --- | --- |
| `request.opened` | yes | yes | yes |
| `request.resolved` | yes | yes | yes |
| `run.failed` | yes | yes | no |
| `run.completed` | yes | no | no |
| `run.cancelled` | yes | no | no |
| `bridge.alert` | yes | yes | yes |

### Canonical payload and webhook formats

The canonical payload (used verbatim by `format: "canonical"`) is a JSON object:

```json
{
  "v": 2,
  "id": "<64 lowercase hex chars: sha256 of the internal fact id>",
  "type": "request.opened",
  "occurred_at": "2026-01-02T03:04:05.000Z",
  "thread": {"title": "Example thread"},
  "text": "\"Example thread\" espera sua aprovação.",
  "request": {
    "kind": "approval",
    "ref": "r_1a2b3c4d",
    "code": "ABCD2345",
    "choices": ["approve", "deny"],
    "expires_at": "2026-01-03T03:04:05.000Z"
  }
}
```

- `thread.title` is cleaned/truncated (max 80 chars) or `null`.
- `request.kind` is normalized from T3 kinds to `approval`, `question`, or `unknown`.
- `request` is present only for `request.opened` and `request.resolved`. For `request.resolved` it has only `kind`. For `request.opened`, generated per channel, it has `kind`, `ref`, `code`, `choices` (`["approve","deny"]`) and `expires_at` (request TTL is 24 h in this build). Legacy/synthetic requests without generated refs may have only `kind`.
- `text` is localized by `installation.locale` (`pt-BR`/`en`). Internal thread/run/request IDs are not exposed outside the hashed `id`.
- Event `id`s are stable hashes of internal fact ids, so repeats are deduplicated.

Optional format transformations:

- `canonical`: the JSON above, byte-for-byte.
- `muse`: `{"type":"event","text":<text>,"event":"run"|"request","state":"completed"|"failed"|"cancelled"|"alert"|"question"|"approval"|"resolved","title":<title or null>}`. It deliberately carries **no** `ref`/`code`/IDs. A channel using `muse` therefore cannot be answered through `http_inbox` (the recipient does not receive the single-use `ref`/`code`); use `canonical` or `max` for answerable channels.
- `max`: `{"type":<notice type>,"title":<title or null>,"content":<text>,"numbers":[],"tags":[...],"media_url":null,"timestamp":<occurred_at>}`. For `request.opened`, `tags` contains `"ref:<ref>"` and `"code:<code>"` (and nothing else by default).

### Webhook authentication and delivery

- `bearer`: read `<root>/secrets/<id>.output` as one line; allowed characters `[A-Za-z0-9._~+/=-]`, max 16384 bytes. Sends `Authorization: Bearer <token>`. **Success is HTTP 200 exactly.**
- `standard-webhooks`: `<root>/secrets/<id>.output` must be `whsec_<base64 key>` (standard base64). Sends:
  - `webhook-id: evt_<event id>`
  - `webhook-timestamp: <unix seconds>`
  - `webhook-signature: v1,<base64(HMAC-SHA256(key, "<webhook-id>.<webhook-timestamp>.<body>"))>`
  - **Success is HTTP 202 exactly.**
- Any other 2xx is treated as misconfiguration and pauses the channel.
- `408`, `429`, `5xx`, timeouts, curl/network failures and temporary HTTP spawn errors are retried with exponential backoff: 1 s, 2 s, 4 s, 8 s, 16 s, 32 s, 60 s, 60 s… (cap 60 s) per outbox item.
- Other 4xx responses, invalid URL, body too large, bad header, invalid format, or missing/invalid secret pause that channel. Each channel has its own FIFO queue and worker; other channels keep running.
- **Pause is persistent** in `ponte.sqlite` and there is no production CLI command to resume a paused channel (see [Known limitations](#known-limitations)).
- Requests time out at the configured connect/max-time limits (defaults 10 s connect / 30 s total) via curl; proxy and redirects are disabled.
- Outbox and state cleanup runs at startup and every 24 h in the daemon: delivered outbox rows older than 30 days, facts older than 30 days (except `bridge.*` and facts still referenced), closed requests/answers/refs older than 30 days are removed.

### Secrets and permissions

Nothing secret goes into `config.json`. Secrets live in `<root>/secrets/`, and tokens live only in `ponte.sqlite`. Both the folder and files must be private:

- **POSIX**: owned by the current user, mode with no group/other bits (`0600` for files, `0700` for folders; e.g. `chmod 600` / `chmod 700`), no symlinks anywhere in the path, no hardlinks for secret/db files, and no ACL granting access to another user. The daemon also sets `umask 077`.
- **Windows**: owner must be the current user (or Administrators), DACL must be present, not null/defaulted, and only allow entries for the current user, SYSTEM, Administrators or OWNER RIGHTS (deny entries are allowed); no reparse points/junctions/symlinks; no hardlinks for secret files. Installers set the protected DACL on `<root>` and children inherit it; create secret files inside `<root>\secrets` so they inherit that DACL, and check with `icacls` if in doubt. Files with a loose DACL are refused.
- The bridge refuses to read/use a file with wrong owner, loose mode/ACL, link/junction, or hardlink; errors mention the field/condition, not the secret.
- `ponte.sqlite` (and `-wal`, `-shm`, `-journal` when present), `config.json`, `secrets/*` and `.lock` are checked the same way. Tokens in the DB and webhook/input secrets are never printed in logs, stdout or errors; URLs in diagnostics/config display are redacted.

Files in `secrets/`:

| File | Used by | Format |
| --- | --- | --- |
| `<id>.output` | outbox webhook for channel `<id>` | `bearer`: one token line `[A-Za-z0-9._~+/=-]`; `standard-webhooks`: `whsec_<base64>`. Max 16384 bytes; trailing CR/LF trimmed. |
| `<id>.input` | `http_inbox` GET bearer for channel `<id>` | One bearer token line, characters `[A-Za-z0-9._~+/=-]`, max 16384 bytes. |
| `<id>.totp` | TOTP authenticator for channel `<id>` | Base32 RFC 4648 (uppercase; padded or unpadded accepted, canonicalized on load), decoded length 10–128 bytes (20 random bytes / 32 base32 chars recommended). Only whitespace around it is trimmed; a trailing newline is fine. No secret is ever printed. |

Examples for POSIX (inside the installed private root):

```sh
umask 077
mkdir -p "$ROOT/secrets"
chmod 700 "$ROOT" "$ROOT/secrets"

printf '%s\n' '<OUTPUT_TOKEN>' > "$ROOT/secrets/<CHANNEL_ID>.output"
chmod 600 "$ROOT/secrets/<CHANNEL_ID>.output"

printf '%s\n' '<INPUT_TOKEN>' > "$ROOT/secrets/<CHANNEL_ID>.input"
chmod 600 "$ROOT/secrets/<CHANNEL_ID>.input"
```

For `standard-webhooks`, use `whsec_<base64>` in `<id>.output` instead of a bearer token. On Windows create the files inside `%LOCALAPPDATA%\ponte-blood\secrets` (or your `-Root` path) so they inherit the private DACL; do not move files in from a folder with a different ACL.

### TOTP enrollment

There is no production CLI command that enrolls TOTP; enroll by writing `secrets/<id>.totp` and adding the same secret to your authenticator app. The library [`ponte/bridge/lib/totp`](ponte/bridge/lib/totp/totp.blood) exposes `generate_secret()`, `enroll_random(root, id)`, `enroll_with_secret(root, id, raw)`, `load_secret(root, id)`, `enrollment_status(root, id)` and `otpauth_uri(issuer, account, secret)`. The test binaries use these functions, but they are not part of the production CLI.

1. Generate 20 random bytes and Base32-encode them (any tool works; if you have Python 3):

   ```sh
   python3 -c 'import base64,secrets; print(base64.b32encode(secrets.token_bytes(20)).decode())'
   ```

2. Save the value (so only the Base32 secret and a trailing newline are in the file) as `secrets/<CHANNEL_ID>.totp`, mode `0600`/private DACL, owned by the bridge user:

   ```sh
   umask 077
   printf '%s\n' '<TOTP_SECRET>' > "$ROOT/secrets/<CHANNEL_ID>.totp"
   chmod 600 "$ROOT/secrets/<CHANNEL_ID>.totp"
   ```

3. Add an entry to your authenticator app using this URI (the same format produced by `totp.otpauth_uri`):

   ```text
   otpauth://totp/<INSTALLATION_NAME>:<CHANNEL_ID>?secret=<TOTP_SECRET>&issuer=<INSTALLATION_NAME>&algorithm=SHA1&digits=6&period=30
   ```

4. Restart the daemon (stop/start the service). If `authenticator` is `true` and the secret file is missing/invalid, the daemon logs `RUN status=alert kind=totp_not_enrolled count=<n>` and approvals on that channel fail with `TOTP_NOT_ENROLLED`.

TOTP rules (RFC 6238, HMAC-SHA1, 6 digits, 30 s step):

- The accepted window is ±1 step around the current time.
- A code step is single-use per channel; reusing a code returns `TOTP_REUSED`.
- 5 failed codes within 15 minutes lock approvals on that channel for 15 minutes (`TOTP_LOCKED`). Invalid/reused TOTP attempts count as failures; a repeated/missing ref or missing TOTP shape may fail before counting.
- `authenticator: true` requires TOTP only for **approve** (`accept`); **deny** (`decline`) does not require a TOTP code. The request `ref`/`code` is also single-use and tied to the request and channel, expiring with the request (24 h).
- When to turn it off (`"authenticator": false`):
  - for a channel using `mailbox` that needs approvals: the mailbox envelope has no TOTP field, so an `approve` through mailbox always fails with `USAGE` while the authenticator is on (only `deny` works); the supplied example sets `false` for the mailbox channel;
  - for notification-only channels, or `http_inbox` automations that cannot produce TOTP codes.
  With `authenticator: false`, approvals need no TOTP and no `.totp` file; `http_inbox` still requires the request `ref`/`code`.

## Approvals and answers

When T3 reports a pending request (`thread.needs_input` or reconciliation), the bridge stores a request row, generates a per-channel `ref` (short stable `r_<8 hex>`) and `code` (8 random characters from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789`), and enqueues a `request.opened` notice for every enabled channel whose level allows it. `expires_at` is 24 hours after opening in this build. Channels whose webhook output uses `canonical` or `max` receive the `ref`/`code`; `muse` does not carry them.

Answers arrive through an input adapter and go through the arbiter:

- The arbiter validates request id/response, `--user-approved` (mailbox), ref/code (http_inbox), TOTP when required, claims the request atomically, and checks the current T3 projection before writing.
- Only one channel wins. A later/duplicate answer gets `already_decided` (exit 6 for mailbox) with no second action; if T3 already resolved the request externally, the bridge records `already_decided` with origin `external`.
- Approval words `approve`/`deny` map to `accept`/`decline`. A text answer (mailbox only) is sent as a question answer if the request is a question; `request` kind is read from T3 projection; text in an approval is rejected with `INVALID_APPROVAL_RESPONSE`; approvals cannot be free text over `http_inbox` (only `approve`/`deny`).
- When resolved, a `request.resolved` notice is enqueued for eligible channels; resolution is idempotent and emitted once per fact.
- Recovery runs every 30 s in the daemon for requests claimed but not confirmed (crash between claim and send/mark); it retries the same `commandId`/decision or records cancelled/expired/transport outcomes, so a restart does not double-answer or lose an unfinished claim.

### Input 1: local command folder (`mailbox`)

`input: {"adapter":"mailbox","path":"<absolute-folder>"}`. The daemon creates the folder and its subfolders with private permissions and polls `inbox/` every 500 ms. Request and result files are JSON; names are `<id>.json` (id 1–128 chars, `[A-Za-z0-9][A-Za-z0-9._-]*`).

Folder layout:

```text
<mailbox>/
  inbox/<id>.json          request being submitted (you write it atomically)
  outbox/<id>.json         result produced by the bridge (read it)
  done/<id>.request.json   archived copy of the request
  done/<id>.result.json    audit record (hashes/lengths instead of stdout/stderr content)
  done/rejected-*          rejected/duplicate/malformed submissions
```

**Request format** — object with only `argv` (required, non-empty array of strings) and optional `id` (if present must equal the filename stem) and `timeout` (number of seconds, 1–600, default 120; some commands force 600). Unknown keys, NUL, non-string argv items, malformed JSON (after a 5 s partial-write grace) are rejected. The file must be a regular file owned by the bridge user, not a symlink/hardlink, and within `limits.mailbox_request_bytes`. Write to a temporary file and atomically rename it into `inbox/` so the bridge never sees a partial request; only top-level files ending in `.json` are considered. Files from other owners, hardlinks, symlinks, bad names or duplicate ids already present in `done/` are refused/moved aside. A matching `id` is processed at most once.

Example request (an approval over mailbox, channel with `authenticator: false`):

```json
{
  "id": "answer-1",
  "argv": ["python3", "hellt3a.py", "answer", "runtime-request:<REQUEST_ID>", "approve", "--user-approved"],
  "timeout": 60
}
```

**Result format** — written to `outbox/<id>.json` (and audited in `done/`):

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

For a `Ran` result, fields are `ok`, `exit_code` (number or `null`), `stdout`, `stderr`, `truncated`, optional `error`, `id`, `finished_at`. For a `Failed` result (command not on allowlist, internal refusal), fields are `ok:false`, `error`, `id`, `finished_at`, `exit_code:null`. Note that `stdout` is a JSON **string** containing the command's own JSON output; parse it a second time to get the command result object/array. Errors from `hellt3a.py answer` are JSON objects in `stderr` with `error`, `message`, `outcome`, `answered:false`, `winner_channel`/`winner_decision` and exit codes: 0 success; 2 usage/invalid request/approval response; 3 missing/rejected/scope token; 5 issue/renew/T3CLI not found; 6 request not found/not pending/not answerable/choice errors; 7 server/TOTP/ref/channel errors; 4 other/store/transport errors.

The allowlist is fixed in code; `python3` is only an argv convention — the bridge does **not** run Python, it executes the corresponding handler itself:

| argv | What it does |
| --- | --- |
| `["bridge-ping"]` | Returns `{"pong":true}` (fast liveness check). |
| `["python3","hellt3r.py","status"]` / `health` | Calls MCP `t3_thread_list`/`t3_thread_read` with the read token and prints a JSON status/health object. `schema` is removed: returns `{"error":"schema_removed",...}` with exit 2 and does not read any database. |
| `["python3","hellt3a.py","pending"]` | Lists pending T3 requests through the internal WebSocket using the operate token, in the legacy shape: array of `{request_id, thread_id, thread_title, kind:"approval"|"user-input", provider_kind, created_at:null, answerable, summary?, choices?, questions?, unanswerable_reason?}`. |
| `["python3","hellt3a.py","answer","<request-id>","<response>"]` | Sends a free-text answer to a question (or `approve`/`deny` with `--user-approved` for an approval). `approve`/`deny` require `--user-approved`; text must be ≤4000 chars, non-empty after trim, no NUL, not start with `-`. `--user-approved` is only allowed with approve/deny. |
| `["python3","hellt3a.py","issue-token"]` | Issues a new 90-day operate session through `paths.t3_cli` and saves it in the DB. |
| `["python3","hellt3a.py","renew"]` | Replaces the stored operate token (new session, tests it, saves, revokes the old session when provable) through `paths.t3_cli`. |
| `["python3","hellt3w.py", ...]` | Allowlisted T3 CLI write helper (see below). |

`hellt3w.py` subcommands (executed with `paths.t3_cli` as a native program, no shell, minimal environment, timeout = min(request timeout, 560 s), output limited by `limits.mailbox_output_bytes`):

- `start <project> <message> [--title <t>] [--worktree <ref> [--branch <name>]] [--wait]` → `t3 thread start <project> - ... --json`, message on stdin.
- `send <thread> <message> [--wait]` → `t3 thread send <thread> - [--wait] --json`, message on stdin.
- `show <thread>` → `t3 thread show <thread> --json`.
- `list <project>` → `t3 thread list --project <project> --json`.
- `add-project <absolute-path> [--title <t>]` → `t3 project add <absolute-path> [--title <t>]`.

Validation is strict (identifier `[A-Za-z0-9][A-Za-z0-9:%_.-]{0,199}`, message ≤20000 chars, title ≤200/non-empty/not starting with `-`, git ref rules without `..`/`//` etc.; `--branch` requires `--worktree`; `project`/`add-project` paths must start with `/` per the legacy POSIX rule even on Windows). `start`/`send` with `--wait` go to the **Waiting** lane; all other mailbox commands go to the **Quick** lane, each with its own worker, so a long wait does not block quick commands. There is no arbitrary shell or Python execution.

Mailbox housekeeping: completed results are written durably before the `done/` audit; if the daemon crashes mid-job, restart writes an “interrupted by a bridge restart; it may have partly run, check before sending it again” failure for claimed-but-unfinished requests. `done/` entries older than 30 days are cleaned up. The bridge classifies `hellt3a.py issue-token`/`renew` with a forced 600 s timeout; other commands use the request `timeout` (default 120 s, max 600 s).

### Input 2: HTTP inbox (`http_inbox`)

`input: {"adapter":"http_inbox","url":"https://...","max_poll_s":2}`. The poller runs only while there is an open (or claimed) request whose `request.opened` notice has **already been delivered** to that channel's outbox (`outbox.estado='entregue'`), and its ref is still valid. That means a channel using `http_inbox` must also have a working `webhook` output (and the webhook must accept the request notice) before the poller contacts the inbox; without that, it stays idle. See [Known limitations](#known-limitations).

HTTP contract:

- The bridge performs `GET <url>` with `?since=<N>` (or `&since=<N>` if the URL already has a query) and header `Authorization: Bearer <token>` where the token is read from `<root>/secrets/<id>.input` (trim CR/LF; allowed characters `[A-Za-z0-9._~+/=-]`; max 16384 bytes).
- The URL must be HTTPS; curl runs without proxy/redirects, with connect/total time bounded by `max_poll_s` (capped at 10 s if larger), and the body is limited by `limits.webhook_body_bytes`.
- A successful response is HTTP 2xx with JSON `{"count": <non-negative integer>, "messages": [...]}`. `count` is the total number of lines in the inbox, and a normal read starting at `since` returns the suffix lines, so `count == since + len(messages)`. If `since >= count`, `messages` must be `[]`.
- **First read** sends the sentinel `since=9007199254740991` and expects `messages: []` (only `count` is used to initialize the cursor). If messages are returned on the first read, the bridge reports `first_read_not_empty` and retries later. This is how the bridge anchors against a pre-existing history without answering old messages.
- The poller stores `curso` (count), `ultimo_indice` (last processed index) and `ancora` (hash identity of the last line) in `ponte.sqlite`. If `count` shrinks or the anchor line changes, it re-reads from `since=0`. If `count != since + len(messages)` on a normal read, it reports `count_mismatch`, does not advance state, and retries at the next poll. Transient/HTTP 5xx/network/timeout/bad-response errors are retried at the next poll interval; 400/401/403/secret errors are classified as `pause` by the module but the polling loop continues polling at `max_poll_s` (it does not have a channel pause switch).
- Ignored/foreign lines still advance the cursor; they are not errors. A line is a valid message only if it is an object with a string `received_at` and a `payload` field. `payload` must be an object with `type:"t3.answer"`, `decision:"approve"|"deny"`, and printable-ASCII strings `ref` and `code` (1–128 chars); optional `totp` is a string or null. Other fields/types/decisions are ignored.
- Only `approve` and `deny` are accepted through `http_inbox` (no free-text question answers). Both require a currently valid single-use `ref` and `code` for that channel: the request id is looked up by `code`, then `ref` is compared in constant time to the expected `ref` for that channel/request. Unknown, expired, used, or mismatched refs/codes are ignored (no state change). An answer is treated as user-approved.
- When `authenticator: true`, `approve` requires a valid `totp` code in the payload; `deny` does not require TOTP (but still needs valid `ref`/`code`).
- Duplicate delivery of the **same** answer (same line index and payload hash) is idempotent (same outcome, no second send); the same code on a new line is ignored after being used. A new line from another channel also loses cleanly in the arbiter.

Example GET response for `?since=1` (one answer line pending):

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

`received_at` is an opaque string used in the line identity; the bridge does not parse it as a date. `totp` can be omitted or null when `authenticator` is false (or for `deny`).

## CLI reference

Usage:

```text
ponte <create|start|hold|login-mcp|issue-operate|renew-mcp|renew-operate|verify-stored|observe|report|run> <root> [flags]
```

`<root>` is the data directory containing `config.json`, `ponte.sqlite`, `secrets/` (installed defaults: `~/Library/Application Support/ponte-blood` on macOS; `%LOCALAPPDATA%\ponte-blood` on Windows; `PONTE_BLOOD_DATA` overrides macOS). All commands acquire `<root>/.lock` and require `config.json`; except `create`, they require an existing `ponte.sqlite`. Errors print `ERROR kind=<kind> detail=<detail>` and exit 1. Flags are recognized for all commands but only used where meaningful; unknown flags or missing values fail with `kind=usage`. `--since` is required for `report` and accepts exactly `YYYY-MM-DDTHH:MM:SSZ` or `YYYY-MM-DDTHH:MM:SS.mmmZ` (UTC).

Flags:

- `--name <session>` — session/client label (default: `installation.name`).
- `--home <dir>`, `--t3-home <dir>`, `--tmp <dir>` — values passed to the T3 CLI minimal environment / working tmp (default empty strings; pass real paths for `issue-operate`/`renew-operate` and mailbox T3 CLI commands).
- `--prazo-ms <ms>` — T3 CLI timeout for `issue-operate`/`renew-operate` (default 30000).
- `--timeout-ms <ms>` — OAuth callback wait timeout for `login-mcp`/`renew-mcp` (default 300000).
- `--hold-ms <ms>` — wait duration for `hold` (default 60000).
- `--since <ISO UTC>` — required for `report`.

Commands:

| Command | What it does |
| --- | --- |
| `create` | Takes the lock, validates config, creates `ponte.sqlite` and checks its permissions. Fails if the DB already exists. Prints `CREATE_OK`. Does not create `secrets/` or tokens. |
| `start` | Diagnostic short-lived session: takes the lock, loads config/DB, prints `TOKENS mcp=<Valid|ExpiresSoon|Expired|Absent> operate=...`, orphan sessions report (`ORPHANS ...`), `START_OK`, then releases lock and prints `SHUTDOWN_OK`. Does **not** start the daemon. Succeeds even if tokens are absent. |
| `hold` | Like `start` plus `READY`; stays alive until SIGTERM/SIGINT (CTRL_BREAK on Windows) or `--hold-ms`, holding the lock/DB. Used for testing and manual locking. |
| `run` | The daemon. Requires an unexpired `mcp-read` token (otherwise exits with `mcp_token_missing` and no `RUN_OK`). Starts event streams + reconciler, outbox, mailbox tasks, HTTP inbox pollers, recovery, cleanup and signal handling. Prints `RUN_OK channels=<n> mailbox=<n> inbox=<n>`, periodic `RUN facts=... queued=... streams=... uptime_s=...` (60 s default), alerts `RUN status=alert ...`, and `SHUTDOWN_OK` on clean stop. Logs alerts if the operate token is missing/expired. |
| `login-mcp` | Runs the OAuth PKCE login against T3, prints `AUTH_URL <url>` and progress lines, saves `mcp-read` and prints `SAVE_OK kind=mcp`. |
| `issue-operate` | Runs the configured T3 CLI to issue a 90-day `orchestration:read orchestration:operate` session, validates it and saves `t3-operate`; prints orphans list and `SAVE_OK kind=operate`. |
| `renew-mcp` | Runs a new OAuth login, verifies the new token against T3 MCP, saves it, then tries to revoke the old token via `POST /oauth/mcp/revoke`; prints `RENEW_OK kind=mcp revocation=<revoked|none_active|left_active> warning=[...]`. Keeps the old token if any step before saving fails. |
| `renew-operate` | Issues a new operate token through T3 CLI, validates it against the real WebSocket read, saves it, then revokes the old session through the T3 CLI when the saved session id matches the token; prints `RENEW_OK kind=operate revocation=... warning=[...]`. |
| `verify-stored` | Real checks with the stored tokens: MCP `events/poll` for `mcp-read`, WebSocket handshake for `t3-operate`, and a real `orchestration.subscribeShell` read (`operate_ws=ok`); prints `VERIFY mcp=<status> operate=<status> operate_ws=<ok|fail|absent>` and exits non-zero (`verify_failed`) unless all are accepted/ok. |
| `observe` | Passive mode for diagnosis: needs `mcp-read`; runs the same event streams and reconciler into `config.json` channels, writing facts and pending outbox rows, but sends **no** webhooks, runs **no** mailbox/inbox commands and performs no T3 writes. Holds the lock; prints `OBSERVE_OK channels=<n>`, periodic `OBSERVE facts=... queued=... streams=... uptime_s=...`, cleanup; stops cleanly with `SHUTDOWN_OK`. If you later start `run` on the same database, pending notices enqueued by `observe` will be delivered. |
| `report` | Read-only report from `ponte.sqlite` since `--since` (UTC ISO); prints one JSON object per fact line: `{"type","recorded_at","occurred_at","title","channels","silent"}`. `channels` lists channels that still have pending outbox rows for that fact at query time. Silent/internal facts have `silent:true`, empty `channels`, null `occurred_at`/`title`. Holds the lock; prints no `SHUTDOWN_OK`; paginates internally (100 per page). |

All commands except `report` print lifecycle lines as described; `report` prints only JSON lines. A clean `run`/`observe` stops on SIGTERM/SIGINT (and CTRL_BREAK/Signal.Quit on Windows), releases DB/lock/umask, and prints `SHUTDOWN_OK`; forced termination is recovered on the next start (unfinished mailbox jobs get an interrupted result; claimed T3 answers are recovered by retry/compare with T3).

## Verifying, updating and uninstalling

### Verify

While the service is stopped:

```sh
"$ROOT/bin/ponte" verify-stored "$ROOT"
```

Expected: `VERIFY mcp=Accepted operate=Accepted operate_ws=ok` and exit 0. `start` also shows token statuses (`TOKENS mcp=Valid operate=Valid`, or `ExpiresSoon` within 7 days, `Expired`, `Absent`) and lists orphan T3 sessions. When the daemon is running, inspect its log for `RUN_OK`, periodic `RUN facts=...` and `RUN status=alert ...` lines.

### Update

Stop the service first so no process holds the lock or has the old binary open; back up `config.json`, `secrets/`, and optionally `ponte.sqlite`.

1. Pull the new source, rebuild (`blood pkg lock && blood check && blood build --release app.main -o app/ponte` / `app/ponte.exe`).
2. Replace the installed binary:
   - macOS: `cp ponte/bridge/app/ponte "$ROOT/bin/ponte"` (mode `755`), or re-run `instalar-mac.sh` after stopping the agent — it preserves existing `config.json` and copies the new binary, then reloads the agent;
   - Windows: `Copy-Item .\ponte\bridge\app\ponte.exe "$ROOT\bin\ponte.exe" -Force`. Do **not** re-run `instalar-windows.ps1` on an existing installation: its `ponte create` step fails when `ponte.sqlite` already exists.
3. Restart the service: macOS `launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"`; Windows `Start-ScheduledTask -TaskName PonteBlood`.
4. Confirm `RUN_OK` in the log. If the database schema changed, `create` is not the update path; keep the DB and let the bridge validate/migrate on open (the store recognizes schema v2 and rejects future schemas).

Config or secret changes also require stopping and restarting the service. Remember that outbox pause state is persisted in the DB; changing a secret after a channel paused does not automatically resume it (see limitations).

### Uninstall

macOS:

```sh
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
# Optional: remove data, database and secrets after revoking T3 sessions:
# rm -rf "$HOME/Library/Application Support/ponte-blood"
```

Windows (the installer's `-Uninstall` only unregisters the task; data and config remain):

```powershell
powershell -ExecutionPolicy Bypass -File .\ponte\instalacao\instalar-windows.ps1 -Uninstall -Root "$env:LOCALAPPDATA\ponte-blood"
# Then optionally remove the root folder:
# Remove-Item -Recurse -Force "$env:LOCALAPPDATA\ponte-blood"
```

Revoke the T3 sessions created by the bridge with T3 Code's own auth controls (for example the T3 CLI `auth session list` and `auth session revoke <session-id>`; `renew-mcp` also shows how the bridge revokes the MCP OAuth token via `/oauth/mcp/revoke`). Remove `secrets/` and `ponte.sqlite` after revoking so no credentials remain.

## Development and tests

Repository layout (public tree):

- `ponte/bridge/app` — production CLI/daemon (`main.blood`, `commands.blood`, `lifecycle.blood`, `daemon.blood`, `adapter.blood`, `observe.blood`).
- `ponte/bridge/lib` — libraries: `store`, `cfg`, `token`, `mcp`, `events`, `runner`, `mailbox`, `status`, `t3cli`, `http_out`, `outbox`, `ws_t3`, `arbiter`, `totp`, `http_inbox`.
- `ponte/bridge/tests/<module>` — module test programs/scripts/proofs; `ponte/bridge/test.sh` compiles all and runs the full suite sequentially; `ponte/ci/build.sh` is the CI build/test subset that does not need T3 Code installed.
- `ponte/instalacao` — example config, macOS/Windows installers, plist template, installation notes.
- `ponte/env.sh`, `ponte/env-win.sh`, `ponte/preparar-unix.sh`, `ponte/preparar-windows.sh` — pinned Blood toolchain setup.
- `ponte/ci/build.sh` and `.github/workflows/bridge.yml` — CI (Linux on pushes; Windows/macOS on `gate-*` tags).

Build and test:

```sh
cd ponte/bridge
. ../env.sh              # or . ../env-win.sh on Windows
blood pkg lock
blood check
blood build --release app.main -o app/ponte        # app/ponte.exe on Windows

./test.sh                                           # all suites; writes tests/*/saida.txt
./tests/mailbox/provar.sh                           # one suite (PRONTO=1 reuses built binaries)
PRONTO=1 bash tests/status/provar.sh                # fake MCP server + optional isolated T3
```

Notes for tests:

- Tests require Python 3 (`python3`, or `python` on Windows Git Bash). The full `test.sh` also needs T3 Code installed so `token`, `mcp`, `app` and some `status`/`events`/`ws_t3`/`arbiter` parts can start an isolated T3 via `ponte/t3iso-win.py`/`ponte/t3iso.sh` (never touching your real `~/.t3`; it refuses that path). `SEM_T3=1` skips the isolated-T3 portions where supported.
- `tests/token/convivencia.py` optionally reads an external `RELAY_ORIGINAL` path; that external copy is not included in this repository, and the test is skipped with an explicit warning when it is absent.
- `./test.sh` writes `tests/*/saida.txt` and ignored build binaries; `ponte/ci/build.sh <output-dir>` requires `RUNNER_TEMP` to be set (CI sets it), downloads the pinned Blood toolchain into that temp area, builds the 18 targets and runs the 12 suites that do not depend on an installed T3; on Linux with passwordless sudo it may install `acl`/`lsof` and mount a small tmpfs for volume tests.
- The build/test scripts accept `ENV_SH`, `BLOOD`, `T3ISO`, `RELAY_ORIGINAL`, `SEM_T3`, `T3CODE_APP_DIR`. Keep test binaries and temporary `prova-run/` folders out of commits (already ignored).

## Known limitations

1. **Single-instance lock covers every command.** All CLI operations (`create`, `start`, `hold`, `login-mcp`, `issue-operate`, `renew-*`, `verify-stored`, `observe`, `report`, `run`) take `<root>/.lock` before reading config/DB. While the daemon is running, any other command fails with `already_locked`. Installers start/register the service without knowing tokens/DB/secrets: on macOS stop the LaunchAgent before `create`/tokens; on Windows keep the scheduled task stopped until setup is complete. Remove any service auto-start before running token commands.
2. **macOS installer does not create the database and starts the agent immediately.** `instalar-mac.sh` copies the binary/config and bootstraps a `RunAtLoad`+`KeepAlive` LaunchAgent, but never runs `ponte create`. Until `create` runs, the agent fails/retries (`database_missing`); the documented order stops it, creates the DB, creates secrets, issues tokens, verifies, and starts it again.
3. **Windows installer re-run fails on an existing database.** `instalar-windows.ps1` preserves `config.json` but always calls `ponte create`; if `ponte.sqlite` exists, `create` returns `database_exists` and the installer throws before registering the task. Update by replacing `bin\ponte.exe` while the task is stopped, not by re-running the installer.
4. **Windows `.cmd` T3 CLI is refused.** Token and T3CLI code accept only absolute native `.exe`/`.com` programs on Windows. The T3 Code desktop CLI shim is a `t3.cmd` batch file, so pointing `paths.t3_cli` at it means:
   - mailbox `hellt3w.py` commands fail with `T3CLI_REFUSED: batch scripts (.bat/.cmd) are not allowed; configure a native .exe wrapper`;
   - `issue-operate`, `renew-operate`, and mailbox `hellt3a.py issue-token`/`renew` fail before spawning the CLI (`spawn: caminho da CLI invalido ou nao absoluto`); the production CLI reports `ERROR kind=token_error detail=spawn: ...`, while the mailbox commands surface `ISSUE_FAILED`/`RENEW_FAILED`;
   - without an operate token, `verify-stored` reports `operate=Absent`/`operate_ws=absent` and fails; issuing one through the bridge is exactly what fails with `.cmd`;
   - if no `t3-operate` token was stored beforehand (for example issued on another platform or via a native `.exe` wrapper), approvals/answers/`pending` fail with `NO_TOKEN`; notifications and `login-mcp` (OAuth, no CLI) still work. No native wrapper is included in this repository, and there is no CLI to import an externally issued operate token directly into the DB.
5. **Outbox pause is sticky and has no resume command.** Missing/invalid output secrets, non-expected 2xx, 4xx, bad URL/body/header/format pause the channel in `ponte.sqlite`. `store.resume_channel` exists in the library but no production command calls it, and daemon restarts do not clear it (channel sync only updates `ativo`). Advanced recovery requires stopping the service and clearing `pausado` in the SQLite `channels` table (backup first; keep database permissions private), or recreating the DB.
6. **`http_inbox` only polls after the request notice was delivered to that channel.** `should_poll` requires an open request whose `request.opened` outbox row is `entregue` for that channel. A channel with `http_inbox` input but no working `webhook` output (or whose webhook is failing/paused) will never poll its inbox. Also, `http_inbox` cannot answer questions with free text — only `approve`/`deny` with `ref`/`code`.
7. **Mailbox approvals require `authenticator: false`.** The mailbox request envelope has only `argv`/`timeout`; it has no TOTP field. On a channel with `authenticator: true`, an `approve` through mailbox always fails with `USAGE` (exit 2) even after a `.totp` file is enrolled; only `deny` works. Set `"authenticator": false` explicitly for mailbox channels that need approvals.
8. **Installer service command omits `--home`, `--t3-home`, `--tmp`.** The macOS plist and Windows task run `ponte run <root>` with no extra flags, so in daemon mode mailbox `hellt3a.py issue-token`/`renew` and `hellt3w.py` commands receive empty `HOME`/`T3CODE_HOME`/`TMPDIR` values in the T3 CLI minimal environment (and on Windows empty `USERPROFILE`/`APPDATA`/`LOCALAPPDATA`/`TEMP` too). If you need those mailbox commands to invoke the T3 CLI successfully, add `--home`, `--t3-home` and `--tmp` to the service `ProgramArguments`/task action (or launch `run` manually with them); the installers do not do this.
9. **No production TOTP enrollment command.** Creating `secrets/<id>.totp` and adding it to an authenticator app is manual (or via library functions in `lib/totp`); there is no `ponte enroll-totp` command.
10. **T3 internal interfaces may change.** The bridge depends on the T3 MCP events extension/protocol (`2026-07-28`) and on the internal WebSocket endpoint/protocol (`/ws?orchestrationProtocol=2`, `orchestration.dispatchCommand`, `runtime-request.respond`). These are internal T3 interfaces, not a public stability contract; a T3 Code update can break the bridge with `T3_PROTOCOL`/`protocol_incompatible` or transport errors. The MCP read token and OAuth endpoints are also T3-version dependent.
11. **Windows support is Git Bash + native `.exe` CLI limited; Linux has no installer; macOS package is arm64 only.** Webhook/inbox curl path is fixed (`/usr/bin/curl` or `C:/Windows/System32/curl.exe`), proxies/redirects are not supported, and `http_inbox` URLs must be HTTPS.
12. **`report` `channels` is current pending delivery state.** It lists channels with pending outbox rows for the fact at query time, not historical delivered/eligible channels. `observe` still writes facts and pending outbox rows; starting the daemon later on that DB will deliver them.
13. **Muse format strips `ref`/`code`; `hellt3w` project/add-project paths must start with `/`; T3 `unknown` request kinds are handled conservatively.** These are intentional legacy constraints but can surprise new integrations.

## Security

- **No secrets in configuration**: `config.json` is rejected if any key name contains `token`, `secret`, `password` or `bearer` (case-insensitive), and unknown/duplicate keys are rejected. Secrets live in `<root>/secrets/*` and tokens in the private SQLite DB; neither is printed in stdout, logs, errors or JSON displays (URLs are redacted).
- **Private files everywhere**: root `0700`/protected DACL, config `0600`, DB and sidecars `0600`, secrets `0600`, mailbox folders `0700`/protected DACL; owner/mode/ACL/link/hardlink checks are enforced on every read/write (`lib/cfg/secure_fs`), with symlink/junction/hardlink refusal. Installers set the protected root DACL so children inherit it.
- **Least privilege T3 tokens**: MCP read token only gets `orchestration:read` and is only sent to the loopback T3 origin; operate token has `orchestration:read orchestration:operate`, is used only for WebSocket reads/responds, stores session id for revocation, and is rotated with confirmation (`renew-operate` verifies the new token before saving/revoking).
- **T3 endpoint restricted to loopback HTTP**; webhook output restricted to HTTPS (or loopback HTTP for local receivers); `http_inbox` input restricted to HTTPS; no userinfo in URLs.
- **TOTP & single-use refs**: approval requires a single-use `ref`/`code` and (when enabled) a single-use TOTP code, with constant-time comparisons and lockout after repeated failures. TOTP secrets are generated/read from private files only and never logged.
- **Webhook signing**: `standard-webhooks` uses HMAC-SHA256 over `webhook-id.timestamp.body` with `whsec_` key and sends `webhook-signature: v1,...`; `bearer` sends `Authorization: Bearer`. Secrets go to curl via stdin config (not argv) and request bodies via a private temp file deleted after use.
- **No shell / allowlisted commands**: mailbox commands never execute Python/shell; they are matched against a fixed allowlist and executed by native code. T3 CLI calls use absolute paths, minimal environment, no shell, process-group/Job-object containment, timeout, output limit, and T3 CLI stdin receives only the message (`hellt3w`). Children are killed with the bridge tree (Windows Job Object).
- **No T3 DB access**: the bridge never opens the T3 internal database; it only uses the MCP tools with the read token and the single WebSocket write command.
- **Outbox/inbox boundaries**: webhook bodies and inbox responses are size-limited; `http_inbox` only polls while an open request has been delivered; mailbox rejects foreign owners, links, oversized/partial/invalid envelopes and duplicate ids.

If you suspect a secret leaked: stop the bridge, revoke the T3 sessions/tokens in T3 Code, rotate webhook/input secrets and TOTP secrets, delete the old `ponte.sqlite` and `secrets/` files, and restart with new credentials.

## License and credits

This project is released under the **MIT License**; see [`LICENSE`](LICENSE).

It is written in **Blood** 0.0.23 by Anomaly: <https://github.com/anomalyco/blood> (MIT). Blood is **not included** in this repository: the prepare scripts (`ponte/preparar-unix.sh`, `ponte/preparar-windows.sh`) download the pinned release binary and the pinned source tree at build time (with SHA-256/commit verification), and the local toolchain/source folders are ignored by git. Blood's license is in [upstream `LICENSE`](https://github.com/anomalyco/blood/blob/v0.0.23/LICENSE) when downloaded (and `ponte/toolchain-win/LICENSE`/`THIRD-PARTY-NOTICES.md` in the downloaded Windows toolchain).

T3 Code is a separate product and is not included here. This repository is not affiliated with or endorsed by T3 Code or Anomaly; T3 Code names are used only to describe integration.
