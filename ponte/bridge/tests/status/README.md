# `status` — status das threads pelo MCP do T3

Biblioteca: `lib/status/status.blood` (pacote `status`). Prova: `tests/status`.

Não lê o banco do T3, não abre WebSocket próprio e não grava nada. Usa somente
`mcp.list_threads` e `mcp.read_thread`, com o `mcp.TokenSource` injetado pelo
chamador (o daemon passa o `StoreTokenSource`; as provas passam um arquivo
temporário ou o T3 isolado). O token nunca aparece em JSON, erro ou saída.

## API pública

- `status.status_json(base, opts, stop) -> Result<str, StatusError>`
  (`needs { mcp.TokenSource, std.sys.Net, std.sys.Poll, std.sys.Clock, std.tasks.Tasks }`).
- `status.health_json(base, opts, stop) -> Result<str, StatusError>` (mesmas
  dependências): faz uma listagem real pelo MCP e devolve `ok`, `source:"mcp"`,
  `threads`, `total`, `pages`, `complete`, `elapsed_ms`, `checked_at` (UTC).
- `status.schema_removed_json() -> str` e `status.schema_removed_reason() -> str`:
  o comando antigo `schema` não existe mais porque o banco do T3 deixou de ser
  lido; a API não expõe schema algum.
- `status.StatusError { kind, detail }`, `StatusError.json(e)`, `status.exit_code(e)`:
  `kind` é o nome do erro do `mcp` (`no_token`, `token_refused`,
  `malformed_response`, `unreachable`, `timeout`, ...); `detail` é sempre palavra
  fixa do `mcp`. Código de saída no comando: 3 para token, 4 para MCP/conexão.
- `status.classify_argv(argv) -> command_folder.Classification`: aceita exatamente
  `["python3","hellt3r.py","schema"|"health"|"status"]` (sem executar Python).
- `status.run_command(sub, base, opts, stop) -> command_folder.CommandResult`:
  traduz `schema|health|status` para `Ran`/`Failed`.
  - `schema`: `Ran { ok:false, exit_code:2, stdout:<JSON schema_removed>, error:"schema_removed: ..." }`
    sem tocar o MCP.
  - `status`/`health`: sucesso `Ran { ok:true, exit_code:0, stdout:<JSON> }`;
    falha `Ran { ok:false, exit_code:3|4, stdout:<JSON de erro>, error:"<kind>: <detail>" }`.
- `status.run_argv(argv, base, opts, stop) -> command_folder.CommandResult`: classifica
  o argv antigo completo e executa; classificação inválida vira `Failed`.

## JSON de `status`

```json
{"source":"mcp","complete":true,"total":39,"pages":6,
 "counts":{"visible_threads":33,"threads_waiting_approval":null,"threads_waiting_input":3},
 "threads":[{"thread_id":"t01","title":"Alpha thread 1","status":"idle",
   "session_status":"idle","latest_run_id":"run-1","waiting_for_input":false,
   "is_subagent":false,"updated_at":"2026-12-27T12:00:00Z",
   "project_title":null,"branch":null,"pending_approval_count":null,
   "pending_user_input_count":null,"latest_user_message_at":null,
   "provider":null,"last_error":null}]}
```

- `complete` reflete `mcp.list_threads().complete`: paginação é seguida até o fim
  ou até `max_total`/`max_pages`.
- `counts.visible_threads`: threads não arquivadas e não subagente.
- `counts.threads_waiting_input`: threads não arquivadas com `waitingForInput`
  verdadeiro (inclui subagentes).
- `counts.threads_waiting_approval`: `null`. O MCP só expõe `waitingForInput`;
  não separa aprovação de pergunta, e o código não inventa.
- `threads`: até 30 threads não arquivadas, ocultando subagente sem pendência;
  thread com `waiting_for_input` entra mesmo além de 30 e mesmo sendo subagente
  (mesmo critério do status antigo). Ordem preservada da listagem do MCP.
- Campos por thread vindos do MCP: `thread_id`, `title`, `status`,
  `session_status` (igual a `status`), `latest_run_id`, `waiting_for_input`,
  `is_subagent`, `updated_at`.
- `last_error`: vem de `mcp.read_thread` para cada thread listada; sai `null`
  quando a leitura disse que não há erro e é omitido quando a leitura falha.
- `project_title`, `branch`, `pending_approval_count`,
  `pending_user_input_count`, `latest_user_message_at`, `provider`: `null`
  (o módulo `mcp` não os expõe nestes tipos; nada é inventado).
- Arquivadas são reconhecidas pelo `archivedAt` que o MCP envia na listagem
  (`ThreadSummary.archived_at`, campo acrescentado ao `mcp.blood`).

## Prova

```sh
cd ponte/bridge
. ../env.sh                      # ou ENV_SH=/caminho/env.sh
PRONTO=0 bash tests/status/provar.sh
```

Variáveis: `ENV_SH`, `BLOOD`, `T3ISO`, `T3CODE_APP_DIR`, `SEM_T3=1` (pula a
parte do T3 isolado). A prova compila `status_prova.main` e, no Windows,
`cli_runner.main` em `--release`; roda um servidor MCP falso local (paginação,
filtros, `last_error`, 401, malformada, fora do ar, mudo) e, havendo T3
instalado, sobe um T3 isolado com agente ACP falso e roda `status` e `health`
contra ele. Saída literal em `saida.txt`; nada em `~/.t3` nem no T3 real.
