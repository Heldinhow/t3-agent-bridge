# Comandos

[English](../en/commands.md) | [Português (Brasil)](commands.md)

A ponte envia **avisos por webhook** para fora. Os comandos entram por um de três adaptadores:

- **`http_api`** — mesma máquina, agente faz chamadas HTTP (padrão). Servidor HTTP em loopback com resposta JSON imediata.
- **`command_folder`** — mesma máquina, agente só grava arquivos. Pasta local privada; os mesmos envelopes JSON, resultado gravado em `outbox/`.
- **`http_inbox`** — outra máquina. A ponte consulta uma inbox HTTPS por linhas `t3.answer`; só `approve`/`deny` com `ref` e `code`. Veja [webhooks e HTTP inbox](webhooks.md#http-inbox).

Um agente em outra máquina deve usar `http_inbox`; a HTTP API nunca é exposta em interface de rede e proxy reverso/túnel não são suportados (Host diferente recebe 403).

## HTTP API

Ativada por um bloco de topo `http_api` e pelo menos um canal ligado com `input.adapter: "http_api"`. Escuta só em `127.0.0.1:<porta>`. Nenhuma opção muda o endereço, e não há TLS nem CORS.

Endpoint: `POST /v1/commands`.

Requisitos do pedido, conferidos antes de executar qualquer coisa:

- `Host` precisa ser exatamente `127.0.0.1:<porta>` ou `localhost:<porta>`; ausente ou outro host → `403 forbidden_host`; Host repetido → `400 invalid_request`.
- Qualquer cabeçalho `Origin` (inclusive `null`) → `403 forbidden_origin`.
- Caminho desconhecido → `404 not_found`; método diferente de `POST` (inclusive `OPTIONS`/`HEAD`) → `405 method_not_allowed`.
- Exatamente um cabeçalho `Authorization: Bearer <segredo>`; ausente/inválido → `401 unauthorized`. O Bearer é conferido antes de ler o corpo, em tempo constante entre os canais, e identifica o canal. Authorization/Content-Length repetidos → `400 invalid_request`.
- Exatamente um `Content-Type: application/json` (opcional `; charset=utf-8`, com ou sem aspas) → senão `415 unsupported_media_type`.
- Sem transferência chunked → `400 invalid_request`. Corpo maior que `limits.command_request_bytes` → `413 payload_too_large`.
- Limites: 16 conexões simultâneas, 4 comandos simultâneos (`429 too_many_commands` além disso), 5 s de leitura ociosa/escrita, 503 durante encerramento.

Sucesso é HTTP 200 com `"ok": true`. Envelope válido que não pôde ser executado também devolve HTTP 200 com `"ok": false`; JSON/envelope malformado devolve HTTP 400. `id_conflict` e `in_progress` devolvem HTTP 409.

Formato da resposta:

```json
{"id":"doc-status-1","ok":true,"result":{"source":"mcp"}}
```

```json
{"id":"doc-status-1","ok":false,"error":{"code":"ref_not_found","message":"ref does not match an open request"}}
```

Erros de gateway (Host/Origin/Auth/Content-Type/tamanho/concorrência/encerramento/rota/método) não têm `id`:

```json
{"ok":false,"error":{"code":"forbidden_host","message":"host not allowed"}}
```

### Status HTTP

| Status | Significado |
| --- | --- |
| 200 | Comando processado; confira `ok` e `result`/`error`. |
| 400 | JSON/envelope/campo/tipo/id inválido (`invalid_json`, `invalid_request`) ou cabeçalhos malformados (Host/Authorization/Content-Length repetidos, corpo chunked). |
| 401 | Bearer ausente ou inválido (`unauthorized`). |
| 403 | Host não permitido (`forbidden_host`) ou qualquer Origin (`forbidden_origin`). |
| 404 | Caminho desconhecido (`not_found`). |
| 405 | Método diferente de POST (`method_not_allowed`). |
| 409 | Mesmo id com conteúdo diferente (`id_conflict`) ou mesmo id ainda em execução (`in_progress`). |
| 413 | Corpo maior que `limits.command_request_bytes` (`payload_too_large`). |
| 415 | Content-Type não é `application/json` (`unsupported_media_type`). |
| 429 | Mais de 4 comandos rodando ao mesmo tempo (`too_many_commands`). |
| 503 | A ponte está encerrando (`shutting_down`). |

### Envelope e a regra do id

Todo comando é um objeto JSON com `id` e `type`. Campo desconhecido é recusado. `id` tem 1–128 caracteres casando `[A-Za-z0-9][A-Za-z0-9._-]*`.

- O escopo do `id` é o canal. Mesmo `id` + mesmo conteúdo devolve o resultado gravado sem executar de novo, inclusive um erro gravado (por exemplo um TOTP inválido). Conteúdo diferente com o mesmo `id` devolve `id_conflict`.
- **Cada tentativa nova precisa de um `id` novo.** Se o código TOTP estiver errado e você repetir com o mesmo `id`, a ponte devolve a mesma falha; use um id novo para a tentativa corrigida.
- Repetir o mesmo `id` e conteúdo após queda de conexão devolve o desfecho já gravado. Se o comando ainda estiver rodando você recebe `in_progress`.
- Se o daemon morrer depois de aceitar um efeito (answer/start/send), a próxima chamada daquele `id` devolve `interrupted` quando a ponte não consegue recuperar o desfecho real. `interrupted` significa que o comando **pode ter executado**: confira no T3/na thread antes de mandar um comando novo com id novo.
- `t3.status` e `t3.pending` são só leitura: sempre executam de novo e não entram no diário.
- Comandos com efeito são gravados em arquivos privados em `<ROOT>/journal/<canal>/<id>.json` com `<id>.lock`. O diário guarda o hash do envelope e o resultado, nunca o pedido cru, Bearer, TOTP ou code. Registros e locks com mais de 30 dias são limpos. O schema SQLite não muda.

### Tipos de comando

| type | Campos | Resultado |
| --- | --- | --- |
| `t3.status` | nenhum | Saúde/status das threads pelo MCP. |
| `t3.pending` | nenhum | Pedidos pendentes ao vivo, cada um com o `ref` deste canal. |
| `t3.answer` | `ref`, e ou `decision` + `user_approved` + `totp` opcional, ou `text` | `{outcome, decision, ref}`. |
| `t3.start` | `project`, `message`, `title`, `worktree`, `branch` opcionais | `{thread_id}`. |
| `t3.send` | `thread`, `message` | `{thread_id, sent: true}`. |

#### `t3.status`

Status MCP só leitura. Campos do resultado: `source: "mcp"`, `complete`, `total`, `pages`, `counts {visible_threads, threads_waiting_approval: null, threads_waiting_input}` e `threads[]` com `thread_id`, `title`, `status`, `session_status`, `latest_run_id`, `waiting_for_input`, `is_subagent`, `updated_at`, campos indisponíveis no MCP como `null` (`project_title`, `branch`, `pending_approval_count`, `pending_user_input_count`, `latest_user_message_at`, `provider`) e `last_error` quando o T3 devolve.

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

Lista ao vivo de pendentes pelo WebSocket do T3, só leitura. Cada item tem `request_id`, `thread_id`, `thread_title`, `kind` (`"approval"` ou `"user-input"`), `provider_kind`, `created_at: null`, `answerable`, `summary`, `choices`, `questions`, `unanswerable_reason` opcionais, e `ref` para pedidos respondíveis deste canal. Não há `code`. Use para pegar o `ref` quando o formato do aviso é `muse` (que tira `ref` e `code`) ou quando você perdeu o aviso.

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

Campos:

- `ref` — obrigatório. Precisa identificar exatamente um pedido aberto deste canal; senão `ref_not_found` ou `ref_ambiguous`. `t3.answer` **não** leva `code` neste protocolo: o canal já está autenticado pelo Bearer ou pela pasta privada, e a ponte guarda só o hash do code depois de entregar o aviso. O `http_inbox` continua exigindo `ref` e `code`.
- **Aprovação:** `decision` é `"approve"` ou `"deny"`, e `user_approved` precisa ser `true`. `totp` opcional é string. Quando o canal tem `authenticator: true`, aprovar exige um código TOTP válido (`totp_required`, `totp_invalid`, `totp_reused`, `totp_locked`, `totp_not_enrolled`); negar nunca exige TOTP.
- **Pergunta:** `text` é obrigatório em vez de `decision`. Precisa ser não vazio após trim, no máximo 4000 caracteres, sem NUL e sem começar com `-` depois de espaço. Pergunta não aceita decisão e aprovação não aceita texto (`invalid_request`).
- `user_approved: true` é a declaração do agente de que a pessoa decidiu explicitamente; não é prova. O TOTP é a prova. Nunca aprove em nome de uma pessoa sem a decisão explícita dela.

Resultado: `{"outcome":"confirmed","decision":"accept"|"decline"|"answer","ref":"..."}`. Um `ref` só resolve enquanto o pedido está aberto para este canal: pedido desconhecido, expirado, cancelado ou já decidido devolve `ref_not_found` (e um ref que casa com mais de um pedido aberto devolve `ref_ambiguous`). `already_decided` é devolvido quando esta resposta perde a disputa concorrente por um pedido ainda aberto para outra resposta.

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

Campos: `project` (id, nome ou caminho absoluto; sem começar com `-`; sem UNC ou caminho relativo com separador), `message` (não vazio, máx. 20000 chars), `title` opcional (não vazio, máx. 200, sem começar com `-`), `worktree` opcional (git ref), `branch` opcional (git ref; exige `worktree`). `wait` não é aceito. A ponte roda a CLI do T3 configurada (`thread start <project> - ... --json`) sem shell, mensagem no stdin, ambiente mínimo, timeout limitado por `limits.request_timeout_s` e 560 s. Retorna na hora com `{"thread_id":"..."}`; não espera a thread terminar. No Windows uma CLI `.cmd`/`.bat` é recusada (`t3cli_refused`). Erros: `invalid_request`, `home_missing`, `t3cli_not_found`, `t3cli_timeout`, `t3cli_cancelled`, `t3cli_refused`, `t3cli_failed`, `t3cli_bad_output`.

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

Campos: `thread` (id de thread `[A-Za-z0-9][A-Za-z0-9:%_.-]{0,199}`) e `message` (mesmas regras de `t3.start`). A ponte roda `t3 thread send <thread> - --json` sem `--wait` e retorna `{"thread_id":"...","sent":true}`.

Nota sobre o T3: a CLI do T3 verifica se a thread está esperando uma pergunta pendente (`answerPendingQuestion` na CLI do servidor do T3, `thread.ts`). Se a thread espera exatamente uma pergunta e a mensagem a responde, a CLI usa a mensagem como **resposta à pergunta** em vez de enfileirar um turno novo; se houver várias perguntas pendentes, várias perguntas num pedido, ou a mensagem não casar com uma escolha, a CLI recusa (`t3cli_refused`).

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

### Códigos de erro

Erros de gateway (sem `id`): `unauthorized`, `forbidden_host`, `forbidden_origin`, `not_found`, `method_not_allowed`, `unsupported_media_type`, `payload_too_large`, `too_many_commands`, `shutting_down`.

Protocolo/envelope: `invalid_json`, `invalid_request`, `unsupported_command`, `id_conflict`, `in_progress`, `interrupted`, `journal_error`.

Token e conectividade com o T3: `no_token`, `token_rejected`, `token_scope`, `transport_error`, `t3_protocol_error`, `invalid_t3_address`, `server_rejected`, `command_failed`, `t3_unreachable`, `t3_timeout`, `t3_cancelled`, `t3_server_starting`, `t3_protocol_incompatible`, `t3_response_too_large`, `t3_malformed_response`, `t3_not_found`, `t3_tool_error`, `t3_invalid_base`, `t3_invalid_argument`.

Resposta e estado do pedido: `ref_not_found`, `ref_ambiguous`, `ref_used`, `ref_expired`, `request_not_found`, `request_not_pending`, `already_decided`, `request_failed`, `not_answerable`, `details_unavailable`, `multi_question`, `answer_not_a_choice`, `decision_not_offered`, `invalid_answer`, `invalid_approval_response`, `invalid_request_id`, `usage`, `user_approval_required`, `channel_inactive`, `unknown_channel`.

TOTP: `totp_required`, `totp_invalid`, `totp_reused`, `totp_locked`, `totp_not_enrolled`.

CLI do T3 / home: `home_missing`, `t3cli_refused`, `t3cli_not_found`, `t3cli_timeout`, `t3cli_cancelled`, `t3cli_failed`, `t3cli_bad_output`.

Banco: `store_error`, `store_missing`, `store_corrupt`, `store_schema`, `store_exists`, `store_invalid`, `store_busy`, `store_full`, `store_io`.

## Pasta de comandos

`input: {"adapter":"command_folder","path":"<caminho-privado-absoluto>"}`. O daemon cria e confere `root/`, `inbox/`, `outbox/` e `done/` privados e consulta `inbox/` a cada 500 ms. Só são considerados arquivos de topo terminados em `.json`; cada arquivo precisa ser regular, do usuário atual (POSIX) ou dentro da pasta privada (Windows, sem hardlinks), não symlink, dentro de `limits.command_request_bytes`. Escreva num arquivo temporário e renomeie atomicamente para `inbox/` para nunca ser visto parcial; JSON malformado tem carência de 5 s para escrita parcial.

Layout da pasta:

```text
<command_folder>/
  inbox/<id>.json           pedido sendo enviado
  outbox/<id>.json          resultado escrito pela ponte
  done/<id>.request.json    pedido arquivado (cru legado ou metadados novos)
  done/<id>.result.json     registro de auditoria
  done/rejected-*           arquivos recusados/duplicados movidos à parte
```

Dois formatos de pedido convivem na mesma pasta:

1. **Envelope JSON de comando (preferido).** Um objeto com campo de topo `"type"` usa o mesmo protocolo da HTTP API. O `id` dentro do JSON precisa ser igual ao nome do arquivo (`<id>.json`) ou a ponte grava `{"id":"<stem>","ok":false,"error":{"code":"invalid_request","message":"id must match the file name"}}` em `outbox/<stem>.json`. O resultado é o envelope do protocolo escrito direto em `outbox/<id>.json`; as regras de id, idempotência, diário e erros são as da HTTP API (o diário fica em `<ROOT>/journal/<canal>/`). `done/<id>.request.json` guarda metadados (`id`, `type`, `hash`, `accepted_at`) em vez do comando cru; `done/<id>.result.json` guarda os campos de auditoria.

```json
{"id":"folder-status-1","type":"t3.status"}
```

2. **Formato argv legado.** Um objeto com só `argv` (lista de strings obrigatória e não vazia) e `id` opcional (precisa casar com o nome do arquivo) e `timeout` (segundos, 1–600, padrão 120). Este formato é mantido para instalações existentes e o formato de resposta é o mesmo. Resultado em `outbox/<id>.json`:

```json
{"ok":true,"exit_code":0,"stdout":"{\"pong\":true}","stderr":"","truncated":false,"id":"folder-ping-1","finished_at":"2026-01-02T03:04:06+0000"}
```

Resultados `Ran` têm `ok`, `exit_code` (número ou `null`), `stdout`, `stderr`, `truncated`, `error` opcional, `id`, `finished_at`; `stdout` e `stderr` são strings JSON (leia `stdout` de novo para obter o JSON do comando). Resultados `Failed` têm `ok:false`, `error`, `id`, `finished_at`, `exit_code:null`. `done/<id>.result.json` guarda hashes/tamanhos em vez de stdout/stderr. Se o daemon cair no meio de um job, o reinício grava um resultado de falha interrompida para um pedido legado reivindicado e inacabado; comandos JSON novos recuperam o desfecho real ou devolvem `interrupted` sem repetir a ação. Entradas em `done/` com mais de 30 dias são limpas.

Allowlist fixa do argv legado (`python3` é só convenção de argv; a ponte não executa Python nem shell):

| argv | O que faz |
| --- | --- |
| `["bridge-ping"]` | Checagem rápida de vida, retorna `{"pong":true}`. |
| `["python3","hellt3r.py","status"]` ou `health` | JSON de status/health das threads pelo MCP. `schema` foi removido e retorna `{"error":"schema_removed",...}`. |
| `["python3","hellt3a.py","pending"]` | Lista pedidos pendentes com o token de operação; itens com campos de pedido/thread e `kind` `"approval"`/`"user-input"`. |
| `["python3","hellt3a.py","answer","<request-id>","<resposta>"]` | Resposta livre a pergunta, ou `approve`/`deny` com `--user-approved`. `--user-approved` só vale com approve/deny. Aprovações legadas não carregam `ref`/`code`/TOTP, então aprovar com `authenticator: true` falha com `USAGE`; use envelope JSON para TOTP ou `authenticator: false`. |
| `["python3","hellt3a.py","issue-token"]` | Emite uma sessão de operação de 90 dias pela `paths.t3_cli` e salva. |
| `["python3","hellt3a.py","renew"]` | Substitui o token de operação salvo e tenta revogar a sessão antiga. |
| `["python3","hellt3w.py", ...]` | Escritas allowlisted na CLI do T3: `start`, `send`, `show`, `list`, `add-project` (sem shell, mensagem no stdin, timeout limitado a 560 s, saída limitada por `limits.command_output_bytes`). |

Subcomandos legados `hellt3w.py`: `start <project> <message> [--title <t>] [--worktree <ref> [--branch <name>]] [--wait]`, `send <thread> <message> [--wait]`, `show <thread>`, `list <project>`, `add-project <caminho-absoluto> [--title <t>]`. A validação é estrita (padrão de identificador, mensagem ≤20000 chars, título ≤200 e sem começar com `-`, git refs sem `..`/`//`, `--branch` exige `--worktree`; caminhos legados de `project`/`add-project` precisam começar com `/`). `start`/`send` com `--wait` vão para a fila Waiting; os demais comandos vão para a fila Quick, para uma espera longa não bloquear comandos rápidos. Comandos com timeout forçado de 600 s (`hellt3a.py issue-token`/`renew`) sobrepõem o timeout do pedido. Erros do `hellt3a.py answer` legado são objetos JSON em `stderr` com códigos de saída: 0 sucesso; 2 uso/inválido; 3 token ausente/recusado/escopo; 5 issue/renew/T3CLI; 6 erros de pedido/escolha; 7 erros de servidor/TOTP/ref/canal; 4 outros/banco/transporte.

## Como escolher a entrada

- Mesma máquina e o agente faz HTTP → `http_api`.
- Mesma máquina e o agente só grava arquivos → `command_folder` (envelope JSON preferido).
- Outra máquina → `http_inbox` (HTTPS, `ref` + `code`, só approve/deny).
