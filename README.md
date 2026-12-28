# T3 Agent Bridge

**English** | [Português (Brasil)](README.pt-BR.md)

**Get told when T3 Code needs you, and answer from anywhere your agent lives.**

When a T3 Code thread asks for approval, asks a question, finishes or fails, the bridge sends a **webhook** to your agent or bot. Your agent asks you, then sends your answer back with one HTTP call, and the thread continues.

It runs on your own computer next to T3 Code, as a separate program written in [Blood](https://github.com/anomalyco/blood). Agents on the same machine use the local **HTTP API**; there are alternatives for agents that can [only write files](docs/en/commands.md) or [run on another machine](docs/en/webhooks.md).

> Setting things up with a coding agent? Point it at [`AGENT_SETUP_PROMPT.md`](AGENT_SETUP_PROMPT.md).

## What it is and who it is for

T3 Agent Bridge is for people who run T3 Code locally and want to:

- get notified outside T3 when a thread finishes, fails, is cancelled, waits for approval or waits for an answer;
- approve or deny tool calls, or answer questions, from a bot, phone automation, script or local control process;
- keep a durable local record of notices, pending requests and answers;
- drive a small allowlisted set of T3 CLI actions (`t3.start`, `t3.send`, tokens) from the same channels.

It is **not** a T3 Code plugin and never opens T3 Code's internal database or state files. It is a separate process with its own SQLite state (`ponte.sqlite`), its own instance lock and its own private files.

Terminology used in this project: a **channel** is one agent or destination; a **notice** is a message the bridge sends out; a **webhook** is only the outgoing path. The incoming paths are **HTTP API**, **command folder** and **HTTP inbox**. See [`GLOSSARY.md`](GLOSSARY.md) and [`docs/adr/0001-one-json-command-protocol-over-http-api-or-command-folder.md`](docs/adr/0001-one-json-command-protocol-over-http-api-or-command-folder.md).

## End-to-end example

1. A thread in T3 Code asks for approval to run a command.
2. The bridge sends a **webhook** notice to the channel's receiver. With the `canonical` or `max` format the notice carries a one-use reference (`ref`) and code; `muse` does not, so the agent can fetch the reference with `t3.pending`.
3. The person decides approve or deny. The agent sends one JSON command to the local HTTP API and receives the result in the same HTTP response:

```sh
curl -sS -X POST "http://127.0.0.1:8173/v1/commands" \
  -H "Authorization: Bearer <API_SECRET>" \
  -H "Content-Type: application/json" \
  -d '{"id":"approve-1","type":"t3.answer","ref":"<REF>","decision":"approve","user_approved":true,"totp":"<TOTP_CODE>"}'
```

Response (HTTP 200, `ok` true when T3 confirmed):

```json
{"id":"approve-1","ok":true,"result":{"outcome":"confirmed","decision":"accept","ref":"<REF>"}}
```

`user_approved: true` is the agent's declaration that the person decided; it is not proof. When the channel has `authenticator: true`, the TOTP code is the proof. An agent must never approve without an explicit human decision.

## Features

- **Events from T3 via MCP**: three MCP event streams plus periodic reconciliation with MCP thread list/read calls; read-only token with scope `orchestration:read`.
- **Six notice types**: `run.completed`, `run.failed`, `run.cancelled`, `request.opened`, `request.resolved`, `bridge.alert`.
- **Per-channel levels**: `all`, `important` (default), `requests`; `bridge.alert` is always delivered.
- **Webhook output** (outgoing only): formats `canonical`, `muse`, `max`; auth `bearer` (expects HTTP 200) or `standard-webhooks` (HMAC-SHA256, expects HTTP 202); per-channel FIFO queue with exponential retry and persistent pause on permanent failures.
- **Three input paths** (incoming JSON commands):
  - `http_api` — loopback HTTP server on `127.0.0.1`, default for agents on the same machine that can make HTTP calls;
  - `command_folder` — private folder for agents that can only write files;
  - `http_inbox` — HTTPS inbox the bridge polls for agents on another machine.
- **Five command types**: `t3.status`, `t3.pending`, `t3.answer`, `t3.start`, `t3.send`.
- **TOTP authenticator per channel** (optional, on by default): RFC 6238 HMAC-SHA1, 6 digits, 30 s step, ±1 step window, single-use codes, lockout after failures.
- **Arbiter**: exactly one channel wins a request; duplicate and late answers are handled deterministically; durable journal makes retries safe.
- **Local state only** in `ponte.sqlite` plus private files; no T3 database access.
- **CLI**: token login/issuance/renewal/verification, diagnostics (`start`, `hold`), passive `observe`, JSON `report` and the `run` daemon.

## Architecture

```mermaid
flowchart LR
  T3["T3 Code<br/>MCP and internal WebSocket"] -->|"events"| B["Bridge<br/>ponte run"]
  B -->|"webhook notice"| W["Webhook receiver"]
  A["Agent on same machine"] -->|"HTTP API JSON command"| B
  B -->|"JSON result"| A
  F["Agent that writes files"] -->|"command folder JSON"| B
  B -->|"polls HTTPS inbox"| I["HTTP inbox service"]
  B --- DB["ponte.sqlite<br/>journal and secrets"]
```

`ponte run` runs the event streams, reconciler, outbox workers, command-folder tasks, HTTP inbox pollers, the loopback HTTP API server (only when an enabled channel uses it), recovery and cleanup in one process.

## Installation in short

Requirements: T3 Code running locally, the T3 CLI (on Windows the default `t3.cmd` launcher works for `t3.start`/`t3.send`; token issuance still requires a native executable), `curl`, `git`, `bash`, and Python 3 only for running the test suites. Blood 0.0.23 is downloaded and verified by the prepare scripts; it is not in this repository.

Clone and build (see [installation](docs/en/installation.md) for full steps):

```sh
git clone https://github.com/Heldinhow/t3-agent-bridge.git
cd t3-agent-bridge
bash ponte/preparar-windows.sh   # Windows (Git Bash); macOS/Linux: bash ponte/preparar-unix.sh
cd ponte/bridge
. ../env-win.sh                  # macOS/Linux: . ../env.sh
blood pkg lock && blood check && blood build --release app.main -o app/ponte.exe
```

**Windows** (PowerShell, from the repository root):

```powershell
powershell -ExecutionPolicy Bypass -File .\ponte\instalacao\instalar-windows.ps1 `
  -PonteExe .\ponte\bridge\app\ponte.exe -Config .\ponte\instalacao\config.json
```

The installer creates the private root (`%LOCALAPPDATA%\ponte-blood`), copies binary and config, runs `ponte create` and registers the logon task `PonteBlood` **without starting it**. Keep it stopped; create secrets, run `login-mcp`, `issue-operate` and `verify-stored`, then start the task.

**macOS** (bash, from `ponte/instalacao`):

```sh
./instalar-mac.sh ../bridge/app/ponte ./config.json
```

The macOS installer bootstraps the LaunchAgent immediately and does **not** run `ponte create`. Stop it first, create the database, write secrets, issue and verify tokens, then bootstrap it again:

```sh
ROOT="$HOME/Library/Application Support/ponte-blood"
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true
"$ROOT/bin/ponte" create "$ROOT"
# write secrets into "$ROOT/secrets" (see installation docs)
"$ROOT/bin/ponte" login-mcp "$ROOT"
"$ROOT/bin/ponte" issue-operate "$ROOT"
"$ROOT/bin/ponte" verify-stored "$ROOT"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
```

Every bridge command takes the instance lock `<ROOT>/.lock`, so stop the service before `create`, token issuance/renewal, `verify-stored` or any other command; otherwise you get `ERROR kind=already_locked`. `--home`, `--t3-home` and `--tmp` default to `HOME`/`USERPROFILE`, `T3CODE_HOME` or `<home>/.t3`, and `<ROOT>/tmp` (created private).

## Minimal configuration with `http_api`

Copy [`ponte/instalacao/config.example.json`](ponte/instalacao/config.example.json) to `<ROOT>/config.json` (mode `0600` / private DACL) and edit paths, addresses, ports and channel data. Minimal valid example:

```json
{
  "version": 2,
  "installation": { "name": "ponte-blood", "locale": "en" },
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

The `http_api` block is top-level, optional, and accepts only `port` (1024–65535). It opens a port only if an enabled channel has `input.adapter: "http_api"`; without that, the block does nothing. The server binds `127.0.0.1` only, accepts only `POST /v1/commands`, requires `Host` equal to `127.0.0.1:<port>` or `localhost:<port>`, refuses any `Origin`, and requires `Authorization: Bearer <secret>` from `<ROOT>/secrets/<id>.input` (at least 32 characters, unique per channel). Proxies that rewrite `Host` get 403. Full reference: [configuration](docs/en/configuration.md).

## How to approve

1. A request opens. The notice carries `request.kind` (`approval` or `question`) and, for `request.opened` in `canonical`/`max` format, `ref` and `code`. In `muse`, or when the notice is unavailable, call `t3.pending` to get the `ref` for that channel.
2. Ask the person. Never decide on their behalf.
3. Send `t3.answer` by the channel's input path:
   - approval: `ref`, `decision` (`approve` or `deny`), `user_approved: true`, and `totp` when the channel has `authenticator: true` and the decision is `approve`;
   - question: `ref` and `text` (up to 4000 characters, non-empty, not starting with `-`).
   - `t3.answer` uses only `ref`; `code` is not part of this protocol. `http_inbox` still requires both `ref` and `code`.
4. Use a new `id` for each new attempt. Repeating the same `id` with the same content returns the stored result (including a stored TOTP failure); different content with the same id is `id_conflict`. The same `id` is intended for retrying after a lost connection. `interrupted` means the command may have run: check before trying again. `t3.status` and `t3.pending` are read-only and always run again.

Full command reference, curl/PowerShell examples, HTTP statuses and every `error.code`: [commands](docs/en/commands.md).

## Security in short

- No secrets in `config.json`: keys that look like tokens/passwords/bearer are rejected, as are unknown or duplicate keys.
- Secrets live in private files under `<ROOT>/secrets/`: `<id>.output` (webhook), `<id>.input` (HTTP API/HTTP inbox bearer) and `<id>.totp`; tokens live only in `ponte.sqlite`. Nothing secret is printed in logs, errors or output; URLs are redacted.
- Files and folders must be private: POSIX owner + `0600`/`0700` without symlinks/hardlinks; Windows protected DACL without reparse points or loose entries.
- `http_api` is loopback only and has no CORS; Host, Origin, Bearer, Content-Type, body size, time and concurrency are checked before executing anything.
- TOTP is single-use with lockout; `user_approved` alone is never proof.

## Main limitations

- **Windows `t3.cmd` launcher**: `t3.start`, `t3.send` and the legacy command-folder thread commands read the default `t3.cmd` launcher and start the T3 executable directly; `.bat` and any other `.cmd` are refused. `issue-operate` and `renew-operate` still require a native `.exe`/`.com` T3 CLI, so without one and without an operation token bridge-side approvals, answers and `t3.pending` fail (`no_token`). Webhook notices and `login-mcp` still work.
- **HTTP API is local only**: `127.0.0.1`/`localhost` with exact Host check. Reverse proxies or tunnels that change Host receive 403; remote access was not validated and is not supported.
- **Persistent channel pause**: permanent webhook/secret/format failures pause the channel in `ponte.sqlite`; there is no CLI command to resume it, and restarts do not clear it.
- **HTTP inbox only polls after a delivered notice** for an open request, so the channel needs a working webhook output; it accepts only `approve`/`deny`, never free-text answers.
- **No production CLI for TOTP enrollment**: write `secrets/<id>.totp` manually.
- **Platforms**: tested on Windows; Linux is covered by CI; macOS is implemented but not yet tested in this branch. Linux has no installer script.
- T3 internal MCP/WebSocket interfaces may change in a T3 update.

Complete list: [operations](docs/en/operations.md#known-limitations).

## Documentation

- [Installation](docs/en/installation.md)
- [Configuration](docs/en/configuration.md)
- [Commands: HTTP API, command folder, all types, errors](docs/en/commands.md)
- [Webhooks, notice formats and HTTP inbox](docs/en/webhooks.md)
- [Operations: CLI, update, uninstall, diagnosis, limitations](docs/en/operations.md)
- [Development and tests](docs/en/development.md)

## License and credits

This project is released under the **MIT License**; see [`LICENSE`](LICENSE).

It is written in **Blood** 0.0.23 by Anomaly: <https://github.com/anomalyco/blood> (MIT). Blood is not included in this repository; the prepare scripts download the pinned release and source with verification. T3 Code is a separate product; this repository is not affiliated with or endorsed by T3 Code or Anomaly.
