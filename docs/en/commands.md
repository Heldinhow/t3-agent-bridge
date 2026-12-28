# Commands

[English](commands.md) | [Português (Brasil)](../pt-BR/commands.md)

The bridge sends **webhook notices** outward. Commands come inward through one of three adapters:

- **`http_api`** — same machine, agent can make HTTP calls (default). Loopback HTTP server with an immediate JSON response.
- **`command_folder`** — same machine, agent can only write files. Private local folder; same JSON envelopes, result written to an `outbox/` folder.
- **`http_inbox`** — another machine. The bridge polls an HTTPS inbox for `t3.answer` lines; only `approve`/`deny` with `ref` and `code`. See [webhooks and HTTP inbox](webhooks.md#http-inbox).

An agent on another machine should use `http_inbox`; the HTTP API is never exposed on a network interface and reverse proxies/tunnels are not supported (a mismatched `Host` receives 403).

## HTTP API

Enabled by a top-level `http_api` block and at least one enabled channel with `input.adapter: "http_api"`. It listens on `127.0.0.1:<port>` only. No option changes the address, and there is no TLS or CORS support.

Endpoint: `POST /v1/commands`.

Request requirements, checked before executing anything:

- `Host` must be exactly `127.0.0.1:<port>` or `localhost:<port>`; missing or other host → `403 forbidden_host`; duplicate Host → `400 invalid_request`.
- Any `Origin` header (including `null`) → `403 forbidden_origin`.
- Unknown path → `404 not_found`; any method other than `POST` (including `OPTIONS`/`HEAD`) → `405 method_not_allowed`.
- Exactly one `Authorization: Bearer <secret>` header; missing/invalid → `401 unauthorized`. The Bearer is checked before reading the body, in constant time across channels, and identifies the channel. Duplicate Authorization/Content-Length → `400 invalid_request`.
- Exactly one `Content-Type: application/json` (optional `; charset=utf-8`, quoted or not) → otherwise `415 unsupported_media_type`.
- No chunked transfer encoding → `400 invalid_request`. Body larger than `limits.command_request_bytes` → `413 payload_too_large`.
- Limits: 16 simultaneous connections, 4 simultaneous commands (`429 too_many_commands` beyond that), 5 s read idle/write timeouts, 503 while shutting down.

Success is HTTP 200 with `"ok": true`. A valid envelope that cannot be executed also returns HTTP 200 with `"ok": false`; malformed JSON/envelope returns HTTP 400. `id_conflict` and `in_progress` return HTTP 409.

Response shape:

```json
{"id":"doc-status-1","ok":true,"result":{"source":"mcp"}}
```

```json
{"id":"doc-status-1","ok":false,"error":{"code":"ref_not_found","message":"ref does not match an open request"}}
```

Gateway errors (Host/Origin/Auth/Content-Type/size/concurrency/shutdown/not found/method) have no `id`:

```json
{"ok":false,"error":{"code":"forbidden_host","message":"host not allowed"}}
```

### HTTP statuses

| Status | Meaning |
| --- | --- |
| 200 | Command processed; inspect `ok` and `result`/`error`. |
| 400 | Invalid JSON/envelope/field/type/id (`invalid_json`, `invalid_request`) or malformed request headers (duplicate Host/Authorization/Content-Length, chunked body). |
| 401 | Missing or invalid Bearer (`unauthorized`). |
| 403 | Host not allowed (`forbidden_host`) or any Origin (`forbidden_origin`). |
| 404 | Unknown path (`not_found`). |
| 405 | Method other than POST (`method_not_allowed`). |
| 409 | Same id with different content (`id_conflict`) or same id still running (`in_progress`). |
| 413 | Request body exceeds `limits.command_request_bytes` (`payload_too_large`). |
| 415 | Content-Type is not `application/json` (`unsupported_media_type`). |
| 429 | More than 4 commands running at once (`too_many_commands`). |
| 503 | Bridge is shutting down (`shutting_down`). |

### Envelope and the id rule

Every command is a JSON object with `id` and `type`. Unknown fields are refused. `id` is 1–128 characters matching `[A-Za-z0-9][A-Za-z0-9._-]*`.

- The `id` scope is the channel. Same `id` + same content returns the stored result without executing again, including a stored error (for example an invalid TOTP). Different content with the same `id` returns `id_conflict`.
- **Each new attempt needs a new `id`.** If a TOTP code is wrong and you retry with the same `id`, the bridge replays the same failure; use a new id for the corrected attempt.
- Repeating the same `id` and content after a lost connection returns the outcome already stored. If the command is still running you get `in_progress`.
- If the daemon dies after accepting an effect (answer/start/send), the next call for that `id` returns `interrupted` when the bridge cannot recover the real outcome. `interrupted` means the command **may have executed**: check T3/the thread before sending a new command with a new id.
- `t3.status` and `t3.pending` are read-only: they always execute again and are not journaled.
- Effect commands are journaled in private files under `<ROOT>/journal/<channel>/<id>.json` with `<id>.lock`. The journal stores the envelope hash and result, never the raw request, Bearer token, TOTP or code. Records and locks older than 30 days are cleaned up. The SQLite schema does not change.

### Command types

| type | Fields | Result |
| --- | --- | --- |
| `t3.status` | none | Thread health/status from MCP. |
| `t3.pending` | none | Live pending requests, each with the `ref` for this channel. |
| `t3.answer` | `ref`, and either `decision` + `user_approved` + optional `totp`, or `text` | `{outcome, decision, ref}`. |
| `t3.start` | `project`, `message`, optional `title`, `worktree`, `branch` | `{thread_id}`. |
| `t3.send` | `thread`, `message` | `{thread_id, sent: true}`. |

#### `t3.status`

Read-only MCP status. Result fields: `source: "mcp"`, `complete`, `total`, `pages`, `counts {visible_threads, threads_waiting_approval: null, threads_waiting_input}`, and `threads[]` with `thread_id`, `title`, `status`, `session_status`, `latest_run_id`, `waiting_for_input`, `is_subagent`, `updated_at`, MCP-unavailable fields as `null` (`project_title`, `branch`, `pending_approval_count`, `pending_user_input_count`, `latest_user_message_at`, `provider`), and `last_error` when T3 returns it.

```json
{"id":"doc-status-1","type":"t3.status"}
```

```sh
curl -sS -X POST "http://127.0.0.1:8173/v1/commands" \
  -H "Authorization: Bearer <API_SECRET>" \
  -H "Content-Type: application/json" \
  -d '{"id":"doc-status-curl-1","type":"t3.status"}'
```

```powershell
$headers = @{ Authorization = "Bearer <API_SECRET>" }
$body = '{"id":"doc-status-ps-1","type":"t3.status"}'
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8173/v1/commands" -Headers $headers -ContentType "application/json" -Body $body | ConvertTo-Json -Depth 8
```

#### `t3.pending`

Read-only live pending list through the T3 WebSocket. Each item has `request_id`, `thread_id`, `thread_title`, `kind` (`"approval"` or `"user-input"`), `provider_kind`, `created_at: null`, `answerable`, optional `summary`, `choices`, `questions`, `unanswerable_reason`, and `ref` for answerable requests on this channel. There is no `code`. Use this to get the `ref` when the notice format is `muse` (which strips `ref` and `code`) or when you lost the notice.

```json
{"id":"doc-pending-1","type":"t3.pending"}
```

```sh
curl -sS -X POST "http://127.0.0.1:8173/v1/commands" \
  -H "Authorization: Bearer <API_SECRET>" \
  -H "Content-Type: application/json" \
  -d '{"id":"doc-pending-curl-1","type":"t3.pending"}'
```

```powershell
$headers = @{ Authorization = "Bearer <API_SECRET>" }
$body = '{"id":"doc-pending-ps-1","type":"t3.pending"}'
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8173/v1/commands" -Headers $headers -ContentType "application/json" -Body $body | ConvertTo-Json -Depth 8
```

#### `t3.answer`

Fields:

- `ref` — required. It must identify exactly one open request of this channel; otherwise `ref_not_found` or `ref_ambiguous`. `t3.answer` does **not** take `code` in this protocol: the channel is already authenticated by Bearer or private folder, and the bridge keeps only a hash of the code once a notice is delivered. `http_inbox` still requires `ref` and `code`.
- **Approval:** `decision` is `"approve"` or `"deny"`, and `user_approved` must be `true`. Optional `totp` is a string. When the channel has `authenticator: true`, approving requires a valid TOTP code (`totp_required`, `totp_invalid`, `totp_reused`, `totp_locked`, `totp_not_enrolled`); denying never requires TOTP.
- **Question:** `text` is required instead of `decision`. It must be non-empty after trim, at most 4000 characters, contain no NUL, and not start with `-` after whitespace. A question cannot accept a decision and an approval cannot accept text (`invalid_request`).
- `user_approved: true` is the agent's declaration that the person explicitly decided; it is not proof. TOTP is the proof. Never approve on behalf of a person without their explicit decision.

Result: `{"outcome":"confirmed","decision":"accept"|"decline"|"answer","ref":"..."}`. A `ref` resolves only while its request is open for this channel: an unknown, expired, cancelled, or already-decided request returns `ref_not_found` (a ref matching more than one open request returns `ref_ambiguous`). `already_decided` is returned when this answer loses a concurrent dispute for a still-open request to another answer.

```json
{"id":"doc-approve-1","type":"t3.answer","ref":"<REF>","decision":"approve","user_approved":true,"totp":"<TOTP_CODE>"}
```

```json
{"id":"doc-answer-1","type":"t3.answer","ref":"<REF>","text":"<ANSWER_TEXT>"}
```

```sh
curl -sS -X POST "http://127.0.0.1:8173/v1/commands" \
  -H "Authorization: Bearer <API_SECRET>" \
  -H "Content-Type: application/json" \
  -d '{"id":"doc-approve-curl-1","type":"t3.answer","ref":"<REF>","decision":"approve","user_approved":true,"totp":"<TOTP_CODE>"}'
```

```powershell
$headers = @{ Authorization = "Bearer <API_SECRET>" }
$body = '{"id":"doc-approve-ps-1","type":"t3.answer","ref":"<REF>","decision":"approve","user_approved":true,"totp":"<TOTP_CODE>"}'
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8173/v1/commands" -Headers $headers -ContentType "application/json" -Body $body | ConvertTo-Json -Depth 8
```

```sh
curl -sS -X POST "http://127.0.0.1:8173/v1/commands" \
  -H "Authorization: Bearer <API_SECRET>" \
  -H "Content-Type: application/json" \
  -d '{"id":"doc-answer-curl-1","type":"t3.answer","ref":"<REF>","text":"<ANSWER_TEXT>"}'
```

```powershell
$headers = @{ Authorization = "Bearer <API_SECRET>" }
$body = '{"id":"doc-answer-ps-1","type":"t3.answer","ref":"<REF>","text":"<ANSWER_TEXT>"}'
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8173/v1/commands" -Headers $headers -ContentType "application/json" -Body $body | ConvertTo-Json -Depth 8
```

#### `t3.start`

Fields: `project` (id, name or absolute path; not starting with `-`; no UNC or relative path with separators), `message` (non-empty, max 20000 chars), optional `title` (non-empty, max 200, not starting with `-`), optional `worktree` (git ref), optional `branch` (git ref; requires `worktree`). `wait` is not accepted. The bridge runs the configured T3 CLI (`thread start <project> - ... --json`) without a shell, message on stdin, minimal environment, timeout capped by `limits.request_timeout_s` and 560 s. It returns immediately with `{"thread_id":"..."}`; it does not wait for the thread to finish. On Windows a `.cmd`/`.bat` T3 CLI is refused (`t3cli_refused`). Errors: `invalid_request`, `home_missing`, `t3cli_not_found`, `t3cli_timeout`, `t3cli_cancelled`, `t3cli_refused`, `t3cli_failed`, `t3cli_bad_output`.

```json
{"id":"doc-start-1","type":"t3.start","project":"project-1","message":"Investigate the login bug"}
```

```sh
curl -sS -X POST "http://127.0.0.1:8173/v1/commands" \
  -H "Authorization: Bearer <API_SECRET>" \
  -H "Content-Type: application/json" \
  -d '{"id":"doc-start-curl-1","type":"t3.start","project":"project-1","message":"Investigate the login bug"}'
```

```powershell
$headers = @{ Authorization = "Bearer <API_SECRET>" }
$body = '{"id":"doc-start-ps-1","type":"t3.start","project":"project-1","message":"Investigate the login bug"}'
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8173/v1/commands" -Headers $headers -ContentType "application/json" -Body $body | ConvertTo-Json -Depth 8
```

#### `t3.send`

Fields: `thread` (thread id `[A-Za-z0-9][A-Za-z0-9:%_.-]{0,199}`) and `message` (same rules as `t3.start`). The bridge runs `t3 thread send <thread> - --json` without `--wait` and returns `{"thread_id":"...","sent":true}`.

Note on T3 behavior: the T3 CLI checks whether the thread is waiting on a pending question (`answerPendingQuestion` in T3's server CLI `thread.ts`). If the thread is waiting on exactly one question and the message answers it, the CLI uses the message as the **answer to that question** instead of queuing a new turn; if there are several pending questions, several questions in one request, or the message does not match a choice, the CLI refuses it (`t3cli_refused`).

```json
{"id":"doc-send-1","type":"t3.send","thread":"thread-doc-1","message":"Any update?"}
```

```sh
curl -sS -X POST "http://127.0.0.1:8173/v1/commands" \
  -H "Authorization: Bearer <API_SECRET>" \
  -H "Content-Type: application/json" \
  -d '{"id":"doc-send-curl-1","type":"t3.send","thread":"thread-doc-1","message":"Any update?"}'
```

```powershell
$headers = @{ Authorization = "Bearer <API_SECRET>" }
$body = '{"id":"doc-send-ps-1","type":"t3.send","thread":"thread-doc-1","message":"Any update?"}'
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8173/v1/commands" -Headers $headers -ContentType "application/json" -Body $body | ConvertTo-Json -Depth 8
```

### Error codes

Gateway errors (no `id`): `unauthorized`, `forbidden_host`, `forbidden_origin`, `not_found`, `method_not_allowed`, `unsupported_media_type`, `payload_too_large`, `too_many_commands`, `shutting_down`.

Protocol/envelope: `invalid_json`, `invalid_request`, `unsupported_command`, `id_conflict`, `in_progress`, `interrupted`, `journal_error`.

Token and T3 connectivity: `no_token`, `token_rejected`, `token_scope`, `transport_error`, `t3_protocol_error`, `invalid_t3_address`, `server_rejected`, `command_failed`, `t3_unreachable`, `t3_timeout`, `t3_cancelled`, `t3_server_starting`, `t3_protocol_incompatible`, `t3_response_too_large`, `t3_malformed_response`, `t3_not_found`, `t3_tool_error`, `t3_invalid_base`, `t3_invalid_argument`.

Answer and request state: `ref_not_found`, `ref_ambiguous`, `ref_used`, `ref_expired`, `request_not_found`, `request_not_pending`, `already_decided`, `request_failed`, `not_answerable`, `details_unavailable`, `multi_question`, `answer_not_a_choice`, `decision_not_offered`, `invalid_answer`, `invalid_approval_response`, `invalid_request_id`, `usage`, `user_approval_required`, `channel_inactive`, `unknown_channel`.

TOTP: `totp_required`, `totp_invalid`, `totp_reused`, `totp_locked`, `totp_not_enrolled`.

T3 CLI / home: `home_missing`, `t3cli_refused`, `t3cli_not_found`, `t3cli_timeout`, `t3cli_cancelled`, `t3cli_failed`, `t3cli_bad_output`.

Store: `store_error`, `store_missing`, `store_corrupt`, `store_schema`, `store_exists`, `store_invalid`, `store_busy`, `store_full`, `store_io`.

## Command folder

`input: {"adapter":"command_folder","path":"<absolute-private-path>"}`. The daemon creates and checks `root/`, `inbox/`, `outbox/` and `done/` privately and polls `inbox/` every 500 ms. Only top-level files ending in `.json` are considered; each file must be a regular file owned by the current user (POSIX) or inside the private folder (Windows, no hardlinks), not a symlink, within `limits.command_request_bytes`. Write to a temporary file and atomically rename it into `inbox/` so a partial file is never seen; malformed JSON is given a 5 s partial-write grace.

Folder layout:

```text
<command_folder>/
  inbox/<id>.json           request being submitted
  outbox/<id>.json          result written by the bridge
  done/<id>.request.json    archived request (legacy raw or new metadata)
  done/<id>.result.json     audit record
  done/rejected-*           refused/duplicate files moved aside
```

Two request formats coexist in the same folder:

1. **JSON command envelope (preferred).** An object with a top-level `"type"` field uses the same protocol as the HTTP API. `id` inside the JSON must equal the file stem (`<id>.json`) or the bridge writes `{"id":"<stem>","ok":false,"error":{"code":"invalid_request","message":"id must match the file name"}}` to `outbox/<stem>.json`. The result is the protocol envelope written directly to `outbox/<id>.json`; the id, idempotency, journal and error rules are the same as the HTTP API (journal lives in `<ROOT>/journal/<channel>/`). `done/<id>.request.json` stores metadata (`id`, `type`, `hash`, `accepted_at`) rather than the raw command; `done/<id>.result.json` stores the audit fields.

```json
{"id":"folder-status-1","type":"t3.status"}
```

2. **Legacy argv format.** An object with only `argv` (required non-empty string array) and optional `id` (must match the file name) and `timeout` (seconds, 1–600, default 120). This format is kept for existing installations and its response format is unchanged. Result in `outbox/<id>.json`:

```json
{"ok":true,"exit_code":0,"stdout":"{\"pong\":true}","stderr":"","truncated":false,"id":"folder-ping-1","finished_at":"2026-01-02T03:04:06+0000"}
```

For `Ran` results fields are `ok`, `exit_code` (number or `null`), `stdout`, `stderr`, `truncated`, optional `error`, `id`, `finished_at`; `stdout` and `stderr` are JSON strings (parse `stdout` a second time to get the command's JSON). For `Failed` results fields are `ok:false`, `error`, `id`, `finished_at`, `exit_code:null`. `done/<id>.result.json` keeps hashes/lengths instead of stdout/stderr. If the daemon crashes mid-job, restart writes an interrupted failure result for a claimed-but-unfinished legacy request; new JSON commands recover their real outcome or return `interrupted` without repeating the action. `done/` entries older than 30 days are cleaned up.

Fixed allowlist for legacy argv (`python3` is only an argv convention; the bridge does not run Python or a shell):

| argv | What it does |
| --- | --- |
| `["bridge-ping"]` | Fast liveness check, returns `{"pong":true}`. |
| `["python3","hellt3r.py","status"]` or `health` | MCP thread status/health JSON. `schema` is removed and returns `{"error":"schema_removed",...}`. |
| `["python3","hellt3a.py","pending"]` | Lists pending requests with the operate token; array items with request/thread fields and `kind` `"approval"`/`"user-input"`. |
| `["python3","hellt3a.py","answer","<request-id>","<response>"]` | Free-text question answer, or `approve`/`deny` with `--user-approved`. `--user-approved` is only valid with approve/deny. Legacy approvals cannot carry `ref`/`code`/TOTP, so approving with `authenticator: true` fails with `USAGE`; use a JSON envelope for TOTP or `authenticator: false`. |
| `["python3","hellt3a.py","issue-token"]` | Issues a 90-day operate session through `paths.t3_cli` and saves it. |
| `["python3","hellt3a.py","renew"]` | Replaces the stored operate token and tries to revoke the old session. |
| `["python3","hellt3w.py", ...]` | Allowlisted T3 CLI writes: `start`, `send`, `show`, `list`, `add-project` (no shell, message on stdin, timeout capped at 560 s, output limited by `limits.command_output_bytes`). |

Legacy `hellt3w.py` subcommands: `start <project> <message> [--title <t>] [--worktree <ref> [--branch <name>]] [--wait]`, `send <thread> <message> [--wait]`, `show <thread>`, `list <project>`, `add-project <absolute-path> [--title <t>]`. Validation is strict (identifier pattern, message ≤20000 chars, title ≤200 and not starting with `-`, git refs without `..`/`//`, `--branch` requires `--worktree`; legacy `project`/`add-project` paths must start with `/`). `start`/`send` with `--wait` run in the Waiting lane; other commands run in the Quick lane so a long wait does not block quick commands. Commands that force a 600 s timeout (`hellt3a.py issue-token`/`renew`) override the request timeout. Legacy `hellt3a.py answer` errors are JSON objects in `stderr` with exit codes: 0 success; 2 usage/invalid; 3 token missing/rejected/scope; 5 issue/renew/T3CLI; 6 request/choice errors; 7 server/TOTP/ref/channel errors; 4 other/store/transport.

## Choosing an input

- Same machine and the agent can call HTTP → `http_api`.
- Same machine and the agent can only write files → `command_folder` (JSON envelope preferred).
- Another machine → `http_inbox` (HTTPS, `ref` + `code`, approve/deny only).
