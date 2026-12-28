# Configuration

[English](configuration.md) | [Português (Brasil)](../pt-BR/configuration.md)

`config.json` lives in the bridge root (`<ROOT>/config.json`), is UTF-8 JSON, at most **65536 bytes**, and must be private (`0600` on POSIX or a private DACL on Windows, see [installation](installation.md#files-and-permissions)). Unknown keys, duplicate keys, wrong types and any key whose name contains `token`, `secret`, `password` or `bearer` (case-insensitive) are rejected. `version` must be the integer `2`. Old top-level formats without `version: 2` are not supported.

## Top-level fields

| Field | Required | Default | Rules |
| --- | --- | --- | --- |
| `version` | yes | — | Integer `2` only. |
| `installation` | no | `{"name":"ponte-blood","locale":"pt-BR"}` | Only `name` and `locale`. `name`: 1–48 chars `[a-z0-9][a-z0-9-]*`. `locale`: `pt-BR` or `en` (notice text language). |
| `http_api` | no | — | Only `port` (required integer 1024–65535). Required when any enabled channel has `input.adapter: "http_api"`. One port per bridge; opens only if an enabled channel uses `http_api`. |
| `t3` | yes | — | Only `address`, which must be `http://127.0.0.1:<port>` or `http://localhost:<port>` (plain HTTP, explicit port, no userinfo, no path/query/fragment except an optional `/`). |
| `channels` | yes | — | Array of up to **16** channels; ids must be unique. May be empty. |
| `paths` | yes | — | Only `t3_cli`, required absolute path (POSIX starts with `/`; Windows drive-absolute `X:\...` or `X:/...` with no other `:`), no control/NUL, max 4096 chars. On Windows use the default T3 Code `t3.cmd` launcher (native `.exe`/`.com` files also work); other `.cmd` files and any `.bat` are refused, and if T3 Code changes the launcher format the bridge shows a clear error until it is updated. |
| `intervals` | no | `{"reconcile_s":60}` | Only `reconcile_s`, integer 5–3600: MCP reconciliation interval. |
| `limits` | no | see below | Only the four limit fields below. |

### Limits

| Field | Default | Range | Used for |
| --- | --- | --- | --- |
| `command_request_bytes` | 524288 | 1024–16777216 | Maximum request file/body size for `command_folder` and `http_api`. |
| `command_output_bytes` | 200000 | 1024–16777216 | Maximum captured output from T3 CLI commands. |
| `webhook_body_bytes` | 1048576 | 1024–16777216 | Maximum outbound webhook body and maximum `http_inbox` HTTP response body. |
| `request_timeout_s` | 600 | 1–3600 | Ceiling for T3 CLI operations (capped at 60 s for token issue/renew and 560 s for `t3.start`/`t3.send`). |

The previous limit names are still accepted as aliases; new and old names for the same limit cannot appear together. See the migration note in [operations](operations.md#migration-note).

## Channel fields

| Field | Required | Default | Rules |
| --- | --- | --- | --- |
| `id` | yes | — | 1–32 chars `[a-z0-9][a-z0-9_-]*`; reserved value `external` rejected; unique. Also used in secret file names. |
| `enabled` | no | `true` | Disabled channels get no notices, no outbox worker and no input task. |
| `level` | no | `important` | `all`, `important` or `requests` (see [levels](#levels)). |
| `authenticator` | no | `true` | When `true`, approving on this channel requires a valid TOTP code in addition to the request `ref`; denying does not require TOTP. Needs a private `<id>.totp` file; missing/invalid logs `totp_not_enrolled` and approvals fail. |
| `output` | no | — | Only `adapter: "webhook"`. Omitted means nothing is delivered for this channel. |
| `input` | no | — | `http_api`, `command_folder` or `http_inbox`. Omitted means the bridge reads no commands/answers for this channel. |

### Webhook output

`output` present accepts only `adapter`, `url`, `auth`, `format`:

| Field | Required | Default | Rules |
| --- | --- | --- | --- |
| `adapter` | yes | — | Must be `webhook`. |
| `url` | yes | — | HTTPS URL with valid host (no userinfo, no spaces/controls, max 4096) or HTTP only for loopback (`127.0.0.1` or `[::1]`, optional port; no fragment). |
| `auth` | no | `bearer` | `bearer` or `standard-webhooks`. |
| `format` | no | `canonical` | `canonical`, `muse` or `max`. |

### Input adapters

| Field | Required | Default | Rules |
| --- | --- | --- | --- |
| `adapter` | yes | — | `http_api`, `command_folder` or `http_inbox`. |
| `path` (`command_folder`) | yes | — | Absolute path for the target OS (POSIX `/...`; Windows drive-absolute without extra `:`), no control/NUL, max 4096. Prepared privately by the daemon (`inbox/`, `outbox/`, `done/`). |
| `url` (`http_inbox`) | yes | — | HTTPS URL with valid host (no `http://`, no userinfo, max 4096). |
| `max_poll_s` (`http_inbox`) | no | `2` | Integer 1–60; also bounds each poll's connect/total time (capped at 10 s). |

`http_api` accepts no extra fields. An enabled channel with `input.adapter: "http_api"` requires the top-level `http_api` block; a disabled channel may have it without the block. If no enabled channel uses `http_api`, the block opens no port.

The previous adapter value is still accepted and normalized to `command_folder`; existing configurations do not need to change. See the migration note in [operations](operations.md#migration-note).

## Levels

The level filter runs before a notice is queued. `bridge.alert` is delivered on every level.

| Notice type | `all` | `important` (default) | `requests` |
| --- | --- | --- | --- |
| `request.opened` | yes | yes | yes |
| `request.resolved` | yes | yes | yes |
| `run.failed` | yes | yes | no |
| `run.completed` | yes | no | no |
| `run.cancelled` | yes | no | no |
| `bridge.alert` | yes | yes | yes |

## Secrets and private files

Nothing secret goes into `config.json`. Secrets live in `<ROOT>/secrets/`; tokens live only in `ponte.sqlite`. Files must be private (POSIX `0600`; Windows inherited protected DACL) and are refused if ownership, mode/ACL, symlink or hardlink checks fail.

| File | Used by | Format |
| --- | --- | --- |
| `<id>.output` | webhook output | `bearer`: one line `[A-Za-z0-9._~+/=-]`; `standard-webhooks`: `whsec_<base64 key>`. Max 16384 bytes; trailing CR/LF trimmed. |
| `<id>.input` | `http_api` / `http_inbox` Bearer | one line `[A-Za-z0-9._~+/=-]`, max 16384 bytes. For `http_api` at least **32 characters** and unique per channel; equal secrets across enabled `http_api` channels prevent startup. |
| `<id>.totp` | TOTP authenticator | Base32 RFC 4648, decoded length 10–128 bytes (20 random bytes = 32 Base32 chars recommended); padding/newline optional. |

See [installation](installation.md#secrets) for generation commands and TOTP enrollment.

## Examples

Minimal `http_api` channel with a canonical webhook output and TOTP:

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

`http_inbox` channel (use `canonical` or `max` so the notice carries `ref`/`code`):

```json
{
  "version": 2,
  "installation": { "name": "ponte-blood", "locale": "en" },
  "t3": { "address": "http://127.0.0.1:4891" },
  "channels": [
    {
      "id": "inbox",
      "enabled": true,
      "level": "important",
      "authenticator": true,
      "output": {
        "adapter": "webhook",
        "url": "https://automation.example.invalid/webhook",
        "auth": "standard-webhooks",
        "format": "max"
      },
      "input": {
        "adapter": "http_inbox",
        "url": "https://inbox.example.invalid/inbox",
        "max_poll_s": 2
      }
    }
  ],
  "paths": { "t3_cli": "/usr/local/bin/t3" }
}
```

`command_folder` channel for an agent that only writes files:

```json
{
  "version": 2,
  "installation": { "name": "ponte-blood", "locale": "en" },
  "t3": { "address": "http://127.0.0.1:4891" },
  "channels": [
    {
      "id": "folder",
      "enabled": true,
      "level": "requests",
      "authenticator": true,
      "output": {
        "adapter": "webhook",
        "url": "https://webhook.example.invalid/folder",
        "auth": "bearer",
        "format": "canonical"
      },
      "input": {
        "adapter": "command_folder",
        "path": "/var/lib/ponte-blood/commands/folder"
      }
    }
  ],
  "paths": { "t3_cli": "/usr/local/bin/t3" },
  "limits": {
    "command_request_bytes": 524288,
    "command_output_bytes": 200000,
    "webhook_body_bytes": 1048576,
    "request_timeout_s": 600
  }
}
```

Keep the example paths (`/var/lib/...`, `/usr/local/bin/t3`) only as templates: on Windows use drive-absolute paths such as `C:/ponte/commands/folder` and `C:/Users/<YOU>/.t3/bin/t3.cmd`, and on macOS use an absolute path under your user or `/usr/local`.
