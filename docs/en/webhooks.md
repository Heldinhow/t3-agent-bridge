# Webhooks, notices and HTTP inbox

[English](webhooks.md) | [Português (Brasil)](../pt-BR/webhooks.md)

A **webhook** is only the outgoing path: the bridge delivers **notices** to a channel's receiver. It never carries commands back. Commands arrive through `http_api`, `command_folder` or `http_inbox` (see [commands](commands.md)) or, for the HTTP inbox, as `t3.answer` lines described below.

## Notice types and levels

| Notice | Meaning |
| --- | --- |
| `run.completed` | A thread run completed. |
| `run.failed` | A thread run failed. |
| `run.cancelled` | A thread run was cancelled. |
| `request.opened` | T3 is waiting for an approval or a question answer. |
| `request.resolved` | A request was resolved (by a channel or externally in T3). |
| `bridge.alert` | Bridge/T3 connectivity, token refusal, insufficient scope, protocol incompatibility, recovery alerts. |

`level` filters notices before they are queued. `bridge.alert` is delivered at every level.

| Notice | `all` | `important` (default) | `requests` |
| --- | --- | --- | --- |
| `request.opened` | yes | yes | yes |
| `request.resolved` | yes | yes | yes |
| `run.failed` | yes | yes | no |
| `run.completed` | yes | no | no |
| `run.cancelled` | yes | no | no |
| `bridge.alert` | yes | yes | yes |

## Canonical payload

The canonical payload (`format: "canonical"`) is sent byte-for-byte:

```json
{
  "v": 2,
  "id": "<64 lowercase hex chars: sha256 of the internal fact id>",
  "type": "request.opened",
  "occurred_at": "2026-01-02T03:04:05.000Z",
  "thread": {"title": "Example thread"},
  "text": "\"Example thread\" is waiting for your approval.",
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
- `text` is localized by `installation.locale` (`pt-BR`/`en`).
- `request` is present only for `request.opened` and `request.resolved`; for `request.resolved` it has only `kind`.
- For `request.opened` each channel gets its own `ref` (short stable `r_<8 hex>`) and `code` (8 random characters from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789`), plus `choices` (`["approve","deny"]`) and `expires_at` (24 h request TTL in this build). Requests without generated refs may carry only `kind`.
- Internal thread/run/request ids are not exposed outside the hashed `id`. Event ids are stable hashes of internal fact ids, so repeats are deduplicated.

## Formats

- `canonical` — the JSON above, verbatim.
- `muse` — `{"type":"event","text":<text>,"event":"run"|"request","state":"completed"|"failed"|"cancelled"|"alert"|"question"|"approval"|"resolved","title":<title or null>}`. It carries **no** `ref`, `code` or ids. A channel using `muse` cannot answer through `http_inbox` (the notice lacks `ref`/`code`); for HTTP API or command folder, call `t3.pending` to obtain the channel's `ref`.
- `max` — `{"type":<notice type>,"title":<title or null>,"content":<text>,"numbers":[],"tags":[...],"media_url":null,"timestamp":<occurred_at>}`. For `request.opened`, `tags` carries `"ref:<ref>"` and `"code:<code>"`. Use `canonical` or `max` when the responder needs `ref`/`code` (for example `http_inbox`).

## Webhook authentication and delivery

Secrets are read from `<ROOT>/secrets/<id>.output` (private; see [configuration](configuration.md#secrets-and-private-files)).

- `auth: "bearer"` — one token line `[A-Za-z0-9._~+/=-]` (max 16384 bytes, trailing CR/LF trimmed). Sends `Authorization: Bearer <token>`. **Success is HTTP 200 exactly.**
- `auth: "standard-webhooks"` — `whsec_<base64 key>` (base64 must decode to a non-empty key). Sends:
  - `webhook-id: evt_<event id>`
  - `webhook-timestamp: <unix seconds>`
  - `webhook-signature: v1,<base64(HMAC-SHA256(key, "<webhook-id>.<webhook-timestamp>.<body>"))>`
  - **Success is HTTP 202 exactly.**

Delivery rules:

- Requests run without a shell, with curl `--noproxy *`, no redirects, minimal environment, headers passed through curl stdin `--config -`, and the body in a private temporary file removed after use. Default connect/max-time limits are 10 s / 30 s. URL rules: HTTPS with a valid host, or HTTP only for loopback (`127.0.0.1` or `[::1]`); no userinfo.
- Retry with exponential backoff per item (1 s, 2 s, 4 s, 8 s, 16 s, 32 s, 60 s, cap 60 s) on `408`, `429`, `5xx`, timeouts, network/curl failures and temporary HTTP spawn errors.
- Pause the channel on any other `2xx` (wrong status for the auth mode), other `4xx`, invalid URL/body/header/format, or missing/invalid secret. Each channel has its own FIFO queue and worker; other channels keep running.
- **Pause is persistent** in `ponte.sqlite`. Restarts and changing the secret do not resume a paused channel, and there is no production CLI command to resume it (see [operations](operations.md#known-limitations)).
- Cleanup runs at startup and every 24 h in the daemon: delivered outbox rows older than 30 days, facts older than 30 days (except `bridge.*` and still-referenced facts), and closed requests/answers/refs older than 30 days are removed.

## HTTP inbox

`input: {"adapter":"http_inbox","url":"https://...","max_poll_s":2}`. The poller contacts the inbox only while there is an open (or claimed) request whose `request.opened` notice has **already been delivered** to that channel's outbox and whose ref is still valid. A channel using `http_inbox` therefore needs a working `webhook` output that accepts the request notice; without it the poller stays idle. `http_inbox` accepts only `approve` and `deny`, never free-text question answers.

HTTP contract:

- `GET <url>?since=<N>` (or `&since=<N>` when the URL already has a query) with `Authorization: Bearer <token>` from `<ROOT>/secrets/<id>.input` (same token character set, max 16384 bytes). The URL must be HTTPS; curl runs without proxy/redirects, time bounded by `max_poll_s` (capped at 10 s), body limited by `limits.webhook_body_bytes`.
- A successful response is HTTP 2xx with JSON `{"count": <non-negative integer>, "messages": [...]}`. `count` is the total number of lines and a normal read returns the suffix from `since`, so `count == since + len(messages)`; when `since >= count`, `messages` must be `[]`.
- **First read** sends `since=9007199254740991` and expects `messages: []` (only `count` initializes the cursor). Messages on the first read produce `first_read_not_empty` and are retried later.
- The bridge stores `count`, the last processed index and an anchor hash of the last line in `ponte.sqlite`. If `count` shrinks or the anchor line changes, it re-reads from `since=0`. A divergent count (`count != since + len(messages)`) reports `count_mismatch` without advancing state. Errors classified as `pause` (400/401/403/secret/bad URL) do not pause the channel here; the loop keeps polling at `max_poll_s` after retryable errors too.
- Ignored/foreign lines still advance the cursor. A line is a valid message only if it is an object with a string `received_at` and a `payload` field. Payload must be an object with `type: "t3.answer"`, `decision: "approve"|"deny"`, and printable-ASCII strings `ref` and `code` (1–128 chars); optional `totp` is a string or `null`. Other fields/types/decisions are ignored.
- Both `approve` and `deny` require a currently valid single-use `ref` and `code` for that channel. The request is looked up by `code`, then `ref` is compared in constant time with the expected ref of that channel; unknown, expired, used or mismatched values are ignored with no state change. Each accepted answer counts as `user_approved: true`.
- When `authenticator: true`, `approve` requires a valid `totp`; `deny` does not require TOTP but still needs valid `ref`/`code`. Duplicate delivery of the same line (same index and payload hash) is idempotent; the same code on a new line is ignored after being used; races between channels have a single winner in the arbiter.

Example GET response for `?since=1` with one answer line:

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

`received_at` is an opaque string used in the line identity; the bridge does not parse it as a date. `totp` can be omitted or `null` when `authenticator` is false or for `deny`.
