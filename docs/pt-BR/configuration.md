# Configuração

[English](../en/configuration.md) | [Português (Brasil)](configuration.md)

O `config.json` fica na raiz da ponte (`<ROOT>/config.json`), é JSON UTF-8, tem no máximo **65536 bytes** e precisa ser privado (`0600` no POSIX ou DACL privada no Windows, veja [instalação](installation.md#arquivos-e-permissões)). Chaves desconhecidas, chaves repetidas, tipos errados e qualquer chave cujo nome contenha `token`, `secret`, `password` ou `bearer` (sem diferenciar maiúsculas) são recusados. `version` precisa ser o inteiro `2`. Formatos antigos sem `version: 2` não são suportados.

## Campos de topo

| Campo | Obrigatório | Padrão | Regras |
| --- | --- | --- | --- |
| `version` | sim | — | Somente inteiro `2`. |
| `installation` | não | `{"name":"ponte-blood","locale":"pt-BR"}` | Só `name` e `locale`. `name`: 1–48 chars `[a-z0-9][a-z0-9-]*`. `locale`: `pt-BR` ou `en` (idioma dos avisos). |
| `http_api` | não | — | Só `port` (inteiro obrigatório 1024–65535). Obrigatório quando algum canal ligado tem `input.adapter: "http_api"`. Uma porta por ponte; só abre se um canal ligado usar `http_api`. |
| `t3` | sim | — | Só `address`, que deve ser `http://127.0.0.1:<porta>` ou `http://localhost:<porta>` (HTTP puro, porta explícita, sem usuário/senha, sem caminho/consulta/fragmento exceto uma `/` final opcional). |
| `channels` | sim | — | Lista de até **16** canais; ids únicos. Pode estar vazia. |
| `paths` | sim | — | Só `t3_cli`, caminho absoluto obrigatório (POSIX começa com `/`; Windows com unidade `X:\...` ou `X:/...` sem outro `:`), sem controle/NUL, máx. 4096 chars. No Windows use o lançador padrão `t3.cmd` do T3 Code (arquivos nativos `.exe`/`.com` também funcionam); outros `.cmd` e todo `.bat` são recusados, e se o T3 Code mudar o formato do lançador a ponte mostra um erro claro até ser atualizada. |
| `intervals` | não | `{"reconcile_s":60}` | Só `reconcile_s`, inteiro 5–3600: intervalo da reconciliação MCP. |
| `limits` | não | veja abaixo | Só os quatro limites abaixo. |

### Limites

| Campo | Padrão | Faixa | Usado para |
| --- | --- | --- | --- |
| `command_request_bytes` | 524288 | 1024–16777216 | Tamanho máximo do arquivo/corpo de pedido para `command_folder` e `http_api`. |
| `command_output_bytes` | 200000 | 1024–16777216 | Saída máxima capturada de comandos da CLI do T3. |
| `webhook_body_bytes` | 1048576 | 1024–16777216 | Corpo máximo de webhook de saída e da resposta HTTP do `http_inbox`. |
| `request_timeout_s` | 600 | 1–3600 | Teto para operações de CLI do T3 (limitado a 60 s em emissão/renovação de token e 560 s em `t3.start`/`t3.send`). |

Os nomes antigos de limite continuam aceitos como aliases; nome novo e nome antigo para o mesmo limite não podem aparecer juntos. Veja a nota de migração em [operações](operations.md#nota-de-migração).

## Campos do canal

| Campo | Obrigatório | Padrão | Regras |
| --- | --- | --- | --- |
| `id` | sim | — | 1–32 chars `[a-z0-9][a-z0-9_-]*`; valor reservado `external` recusado; único. Também entra nos nomes dos arquivos de segredo. |
| `enabled` | não | `true` | Canal desligado não recebe avisos, não tem worker de outbox nem tarefa de entrada. |
| `level` | não | `important` | `all`, `important` ou `requests` (veja [níveis](#níveis)). |
| `authenticator` | não | `true` | Quando `true`, aprovar no canal exige um código TOTP válido além do `ref` do pedido; negar não exige TOTP. Precisa de `<id>.totp` privado; ausente/inválido registra `totp_not_enrolled` e aprovações falham. |
| `output` | não | — | Só `adapter: "webhook"`. Omitido significa que nada é entregue nesse canal. |
| `input` | não | — | `http_api`, `command_folder` ou `http_inbox`. Omitido significa que a ponte não lê comandos/respostas nesse canal. |

### Saída webhook

`output` presente aceita só `adapter`, `url`, `auth`, `format`:

| Campo | Obrigatório | Padrão | Regras |
| --- | --- | --- | --- |
| `adapter` | sim | — | Precisa ser `webhook`. |
| `url` | sim | — | URL HTTPS com host válido (sem usuário/senha, sem espaços/controle, máx. 4096) ou HTTP só em loopback (`127.0.0.1` ou `[::1]`, porta opcional; sem fragmento). |
| `auth` | não | `bearer` | `bearer` ou `standard-webhooks`. |
| `format` | não | `canonical` | `canonical`, `muse` ou `max`. |

### Adaptadores de entrada

| Campo | Obrigatório | Padrão | Regras |
| --- | --- | --- | --- |
| `adapter` | sim | — | `http_api`, `command_folder` ou `http_inbox`. |
| `path` (`command_folder`) | sim | — | Caminho absoluto do sistema alvo (POSIX `/...`; Windows com unidade sem `:` extra), sem controle/NUL, máx. 4096. Preparado privado pelo daemon (`inbox/`, `outbox/`, `done/`). |
| `url` (`http_inbox`) | sim | — | URL HTTPS com host válido (sem `http://`, sem usuário/senha, máx. 4096). |
| `max_poll_s` (`http_inbox`) | não | `2` | Inteiro 1–60; também limita o tempo de conexão/total de cada consulta (teto de 10 s). |

`http_api` não aceita campo extra. Canal ligado com `input.adapter: "http_api"` exige o bloco de topo `http_api`; canal desligado pode tê-lo sem o bloco. Se nenhum canal ligado usa `http_api`, o bloco não abre porta.

O valor de adaptador anterior continua aceito e é normalizado para `command_folder`; configurações existentes não precisam mudar. Veja a nota de migração em [operações](operations.md#nota-de-migração).

## Níveis

O filtro de nível roda antes de o aviso ir para a fila. `bridge.alert` sai em todos os níveis.

| Tipo de aviso | `all` | `important` (padrão) | `requests` |
| --- | --- | --- | --- |
| `request.opened` | sim | sim | sim |
| `request.resolved` | sim | sim | sim |
| `run.failed` | sim | sim | não |
| `run.completed` | sim | não | não |
| `run.cancelled` | sim | não | não |
| `bridge.alert` | sim | sim | sim |

## Segredos e arquivos privados

Nada secreto vai no `config.json`. Segredos ficam em `<ROOT>/secrets/`; tokens ficam só em `ponte.sqlite`. Os arquivos precisam ser privados (`0600` no POSIX; DACL protegida herdada no Windows) e são recusados se as checagens de dono, modo/ACL, symlink ou hardlink falharem.

| Arquivo | Usado por | Formato |
| --- | --- | --- |
| `<id>.output` | saída webhook | `bearer`: uma linha `[A-Za-z0-9._~+/=-]`; `standard-webhooks`: `whsec_<chave base64>`. Máx. 16384 bytes; CR/LF finais removidos. |
| `<id>.input` | Bearer do `http_api` / `http_inbox` | uma linha `[A-Za-z0-9._~+/=-]`, máx. 16384 bytes. Para `http_api`, **no mínimo 32 caracteres** e único por canal; segredos iguais em canais `http_api` ligados impedem a partida. |
| `<id>.totp` | autenticador TOTP | Base32 RFC 4648, comprimento decodificado 10–128 bytes (recomenda-se 20 bytes aleatórios = 32 chars Base32); padding/quebra de linha opcionais. |

Veja [instalação](installation.md#segredos) para comandos de geração e cadastro TOTP.

## Exemplos

Canal mínimo `http_api` com saída webhook `canonical` e TOTP:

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

Canal `http_inbox` (use `canonical` ou `max` para o aviso carregar `ref`/`code`):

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

Canal `command_folder` para agente que só grava arquivos:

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

Mantenha os caminhos de exemplo (`/var/lib/...`, `/usr/local/bin/t3`) só como modelo: no Windows use caminhos com unidade como `C:/ponte/commands/folder` e `C:/Users/<YOU>/.t3/bin/t3.cmd`, e no macOS use um caminho absoluto sob o seu usuário ou `/usr/local`.
