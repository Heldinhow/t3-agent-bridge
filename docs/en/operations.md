# Operations, update and limitations

[English](operations.md) | [Português (Brasil)](../pt-BR/operations.md)

## CLI reference

```text
ponte <create|start|hold|login-mcp|issue-operate|renew-mcp|renew-operate|verify-stored|observe|report|run> <root> [flags]
```

`<root>` is the bridge data directory containing `config.json`, `ponte.sqlite` and `secrets/` (installed defaults: `~/Library/Application Support/ponte-blood` on macOS; `%LOCALAPPDATA%\ponte-blood` on Windows; `PONTE_BLOOD_DATA` overrides the macOS installer root). Every command acquires `<root>/.lock` and requires `config.json`; except `create`, all require an existing `ponte.sqlite`. Errors print `ERROR kind=<kind> detail=<detail>` and exit 1. Unknown flags or missing values fail with `kind=usage`.

Flags: `--name <session>` (default `installation.name`), `--home <dir>`, `--t3-home <dir>`, `--tmp <dir>`, `--prazo-ms <ms>` (T3 CLI timeout for token issue/renew, default 30000), `--timeout-ms <ms>` (OAuth callback wait, default 300000), `--hold-ms <ms>` (`hold`, default 60000), `--since <ISO UTC>` (required for `report`, `YYYY-MM-DDTHH:MM:SSZ` or `YYYY-MM-DDTHH:MM:SS.mmmZ`). For `run`, `issue-operate` and `renew-operate`, omitted `--home`/`--t3-home`/`--tmp` default to `HOME`/`USERPROFILE`, `T3CODE_HOME` or `<home>/.t3`, and `<root>/tmp` (created private); explicit flags always win.

| Command | What it does |
| --- | --- |
| `create` | Takes the lock, validates config, creates `ponte.sqlite`, checks its permissions, prints `CREATE_OK`. Fails with `database_exists` if the DB exists. Does not create `secrets/` or tokens. |
| `start` | Diagnostic short session: takes the lock, loads config/DB, prints `TOKENS mcp=<Valid|ExpiresSoon|Expired|Absent> operate=...`, `ORPHANS ...`, `START_OK`, releases the lock and prints `SHUTDOWN_OK`. Does not start the daemon; succeeds with missing tokens. |
| `hold` | Like `start` plus `READY`; stays alive until SIGTERM/SIGINT (CTRL_BREAK on Windows) or `--hold-ms`, holding the lock/DB. |
| `run` | The daemon. Requires an unexpired `mcp-read` token (otherwise exits `mcp_token_missing` without `RUN_OK`). Runs event streams + reconciler, outbox, command-folder tasks, HTTP inbox pollers, the loopback HTTP API server (only if enabled), recovery and cleanup. Prints `RUN_OK channels=<n> command_folder=<n> inbox=<n> http_api=<0|1>`, periodic `RUN facts=... queued=... streams=... uptime_s=...`, alerts `RUN status=alert ...`, and `SHUTDOWN_OK` on clean stop. A missing/expired operate token logs an alert and does not stop the daemon. |
| `login-mcp` | OAuth PKCE login against T3, prints `AUTH_URL <url>`, waits for the loopback callback, saves `mcp-read`, prints `LOGIN_OK ...` and `SAVE_OK kind=mcp`. |
| `issue-operate` | Runs `paths.t3_cli` to issue a 90-day `orchestration:read orchestration:operate` session, validates and saves `t3-operate`; prints `ORPHANS ...` and `SAVE_OK kind=operate`. |
| `renew-mcp` | New OAuth login, verifies the token against T3 MCP, saves it, then tries to revoke the old token via `POST /oauth/mcp/revoke`; prints `RENEW_OK kind=mcp revocation=<revoked|none_active|left_active> warning=[...]`. Keeps the old token if a step before saving fails. |
| `renew-operate` | Issues a new operate token through the T3 CLI, validates it against the real WebSocket read, saves it, then revokes the old session when provable; prints `RENEW_OK kind=operate revocation=... warning=[...]`. |
| `verify-stored` | Live checks with stored tokens: MCP `events/poll` for `mcp-read`, WebSocket handshake and `orchestration.subscribeShell` for `t3-operate`; prints `VERIFY mcp=<status> operate=<status> operate_ws=<ok|fail|absent>`; exits non-zero (`verify_failed`) unless all are accepted/ok. |
| `observe` | Passive mode: needs `mcp-read`; runs the same event streams/reconciler into configured channels, writing facts and pending outbox rows, but sends **no** webhooks, runs **no** input tasks and performs no T3 writes. Prints `OBSERVE_OK channels=<n>`, periodic `OBSERVE facts=...`, and `SHUTDOWN_OK`. Notices left pending are delivered if `run` later starts on the same DB. |
| `report` | Read-only JSON lines from `ponte.sqlite` since `--since`: `{"type","recorded_at","occurred_at","title","channels","silent"}`. `channels` lists channels that still have pending outbox rows for that fact at query time. Silent/internal facts have `silent:true`, empty `channels` and null `occurred_at`/`title`. Prints no `SHUTDOWN_OK`; paginates internally (100 per page). |

A clean `run`/`observe` stops on SIGTERM/SIGINT (and CTRL_BREAK/Signal.Quit on Windows), releases DB/lock/umask and prints `SHUTDOWN_OK`; forced termination is recovered on the next start (unfinished legacy folder jobs get an interrupted result; new JSON commands and claimed T3 answers recover or return `interrupted` without repeating).

## Diagnosis

While the service is stopped:

```sh
"$ROOT/bin/ponte" verify-stored "$ROOT"
```

Expected `VERIFY mcp=Accepted operate=Accepted operate_ws=ok` and exit 0. `start` shows token validity (`Valid`, `ExpiresSoon` within 7 days, `Expired`, `Absent`) and orphan T3 sessions. While the daemon runs, inspect `ponte.log` for `RUN_OK`, periodic `RUN facts=...` and `RUN status=alert ...`:

- `kind=channel_paused reason=...` — outbox channel paused (secret missing/unsafe/invalid/empty/too large/auth invalid, bad URL/format, wrong HTTP status); see the limitations.
- `kind=totp_not_enrolled count=<n>` — channel has `authenticator: true` without a valid `<id>.totp`.
- `kind=operate_token reason=missing|expired` — `t3-operate` absent/expired; approvals, answers and `t3.pending` will fail with `no_token`.
- `kind=recovery_error` / `status=recovery ...` — unfinished request recovery pass.
- Startup failures: `ERROR kind=http_api_port detail=...` (port busy/unavailable on 127.0.0.1), `ERROR kind=http_api_secret ...` (missing/short `<32`/unsafe/duplicate `<id>.input` for an enabled `http_api` channel), `ERROR kind=command_folder_error`, `ERROR kind=command_journal_error`, `ERROR kind=mcp_token_missing`, `ERROR kind=already_locked`.
- Optional fact report when stopped: `"$ROOT/bin/ponte" report "$ROOT" --since "2026-01-01T00:00:00Z"` — local facts only, not proof of webhook delivery.

## Update

Stop the service first so no process holds the lock or the old binary; back up `config.json`, `secrets/` and optionally `ponte.sqlite`. Pull the new source and rebuild (`blood pkg lock && blood check && blood build --release app.main -o app/ponte` or `app/ponte.exe`). Replace the installed binary:

- macOS: `cp ponte/bridge/app/ponte "$ROOT/bin/ponte"` (mode `755`), or stop the agent and re-run `instalar-mac.sh` (it preserves existing `config.json` and copies the new binary, then reloads the agent);
- Windows: `Copy-Item .\ponte\bridge\app\ponte.exe "$ROOT\bin\ponte.exe" -Force` with the task stopped. Do **not** re-run `instalar-windows.ps1` on an existing installation: its `ponte create` step fails with `database_exists`.
- Linux: replace the binary you started under your supervisor.

Restart the service (macOS `launchctl bootstrap ...`; Windows `Start-ScheduledTask -TaskName PonteBlood`). Confirm `RUN_OK` in the log. The database schema is v2; keep the DB and let the bridge validate it on open (future schemas are rejected). Config/secret changes also require stopping and restarting. Persistent outbox pause state is stored in the database and is not cleared by a restart or a secret change.

## Uninstall

macOS:

```sh
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
# Optional after revoking T3 sessions:
# rm -rf "$HOME/Library/Application Support/ponte-blood"
```

Windows (the installer's `-Uninstall` only unregisters the task; data and config remain):

```powershell
powershell -ExecutionPolicy Bypass -File .\ponte\instalacao\instalar-windows.ps1 -Uninstall -Root "$env:LOCALAPPDATA\ponte-blood"
# Then optionally remove the root folder:
# Remove-Item -Recurse -Force "$env:LOCALAPPDATA\ponte-blood"
```

Revoke the T3 sessions created by the bridge with T3 Code's own auth controls (for example the T3 CLI `auth session list` and `auth session revoke <session-id>`; `renew-mcp` also shows how the bridge revokes the MCP OAuth token via `/oauth/mcp/revoke`). Remove `secrets/` and `ponte.sqlite` after revoking so no credentials remain.

## Migration note

The old adapter value `mailbox`, the old limit names `mailbox_request_bytes`/`mailbox_output_bytes`, and the old argv request format are still accepted and keep their previous behavior. Changing an existing configuration is optional; this documentation uses `command_folder` and the new limit names. Old and new limit names for the same limit cannot be mixed in one config.

## Known limitations

1. **Single-instance lock covers every command.** All CLI operations take `<root>/.lock` before reading config/DB. While the daemon runs, any other command fails with `already_locked`. Installers start/register the service before tokens/DB/secrets exist: on macOS stop the LaunchAgent before `create`/tokens; on Windows keep the scheduled task stopped until setup is complete.
2. **macOS installer does not create the database and starts the agent immediately.** `instalar-mac.sh` copies binary/config and bootstraps a `RunAtLoad`+`KeepAlive` LaunchAgent, but never runs `ponte create`. Until `create` runs, the agent fails/retries (`database_missing`); stop it with `launchctl bootout`, create the DB, write secrets, issue/verify tokens, then bootstrap again.
3. **Windows installer re-run fails on an existing database.** `instalar-windows.ps1` preserves `config.json` but always calls `ponte create`; if `ponte.sqlite` exists, `create` returns `database_exists` and the installer throws before registering the task. Update by replacing `bin\ponte.exe` while the task is stopped.
4. **Windows token commands still require a native T3 CLI.** On Windows, `t3.start`, `t3.send` and the legacy command-folder thread commands accept the default T3 Code `t3.cmd` launcher (the bridge reads it and starts the T3 executable directly; `.bat` and any other `.cmd` are refused). Token issuance and renewal still require an absolute native `.exe`/`.com` program, so pointing `paths.t3_cli` at `t3.cmd` means:
   - `issue-operate`, `renew-operate`, and legacy `hellt3a.py issue-token`/`renew` fail before spawning the CLI (`ERROR kind=token_error detail=spawn: ...` / `ISSUE_FAILED`/`RENEW_FAILED`);
   - without an operate token, `verify-stored` fails with `operate=Absent`/`operate_ws=absent`, and bridge-side approvals, answers and `t3.pending` fail with `no_token` (`NO_TOKEN` in legacy argv);
   - notifications and `login-mcp` (OAuth, no CLI) still work. No native wrapper is included, and there is no CLI to import an externally issued operate token.
5. **Outbox pause is sticky and has no resume command.** Missing/invalid output secrets, unexpected 2xx, other 4xx, bad URL/body/header/format pause the channel in `ponte.sqlite`. `store.resume_channel` exists in the library but no production command calls it, and daemon restarts do not clear it. Advanced recovery requires stopping the service and clearing `pausado` in the SQLite `channels` table (backup first; keep database permissions private), or recreating the DB.
6. **`http_inbox` only polls after the request notice was delivered to that channel.** `should_poll` requires an open request whose `request.opened` outbox row is delivered for that channel. A channel with `http_inbox` input but no working webhook output (or whose webhook is failing/paused) never polls its inbox. It also cannot answer questions with free text, only `approve`/`deny` with `ref`/`code`.
7. **Legacy command-folder argv approvals need `authenticator: false`.** The legacy argv envelope has no TOTP field, so on a channel with `authenticator: true` an `approve` through legacy argv always fails with `USAGE` (`aprovar exige ref/code do pedido`); only `deny` works. The JSON command envelope supports `ref` + `totp`; use it for authenticated approvals, or set `authenticator: false` for channels that only use legacy argv approvals.
8. **No production TOTP enrollment command.** Creating `secrets/<id>.totp` and adding it to an authenticator app is manual (or via library functions in `lib/totp`); there is no `ponte enroll-totp` command.
9. **T3 internal interfaces may change.** The bridge depends on the T3 MCP events extension/protocol and on the internal WebSocket endpoint/protocol (`/ws?orchestrationProtocol=2`, `orchestration.dispatchCommand`, `runtime-request.respond`). These are internal T3 interfaces, not a stability contract; a T3 Code update can break the bridge with `t3_protocol_error`/`protocol_incompatible` or transport errors.
10. **Platform support and network scope.** Tested on Windows x86_64 (Git Bash) with Linux covered by CI; macOS arm64 build/installer exists but is not yet verified in this branch. Linux has no installer script; macOS package is arm64 only. The HTTP API listens only on `127.0.0.1` and rejects any other `Host` (a reverse proxy/tunnel that rewrites `Host` gets 403); remote access was not validated and is not supported. Webhook/inbox curl path is fixed (`/usr/bin/curl` or `C:/Windows/System32/curl.exe`), proxies/redirects are not supported, and `http_inbox` URLs must be HTTPS.
11. **`report` `channels` is current pending delivery state.** It lists channels with pending outbox rows for the fact at query time, not historical delivered/eligible channels. `observe` still writes facts and pending outbox rows; starting the daemon later on that DB will deliver them.
12. **`muse` strips `ref`/`code`; legacy `hellt3w` project/add-project paths must start with `/`; T3 `unknown` request kinds are handled conservatively.** For `muse`, use `t3.pending` to obtain the `ref`; `http_inbox` needs `canonical` or `max` because it requires both `ref` and `code`. These are intentional constraints but can surprise new integrations.
