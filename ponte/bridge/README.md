# Bridge — ponte em Blood 0.0.23 (macOS, Windows, Linux)

Estrutura definitiva sem cópias, hard links nem symlinks dentro desta pasta:

- `workspace.blood` — workspace único (membros, grants do `http`).
- `lib/store`, `lib/cfg`, `lib/protocol`, `lib/command_folder`, `lib/http_inbox`, `lib/http_out`, `lib/outbox`, `lib/events`, `lib/ws_t3`, `lib/arbiter`, `lib/totp`, `lib/token`, `lib/mcp`, `lib/runner`, `lib/status`, `lib/launcher`, `lib/t3cli` — bibliotecas apenas (`store` mantém `gancho_teste.blood`; o build de produção descarta os ganchos não chamados).
- `app/` — programa de produção: `adapter.blood` (armazenamento de tokens), `commands.blood` (handlers legados do `command_folder` e comandos allowlisted), `daemon.blood` (daemon `run`: eventos, outbox, pastas de comandos, inbox HTTP, HTTP API local, árbitro, recuperação), `lifecycle.blood` (trava, config, banco, tokens e comandos), `observe.blood` (observação e relatório), `http_api.blood` (servidor HTTP em `127.0.0.1`), `protocol_answer.blood` / `protocol_t3.blood` / `protocol_backend.blood` (execução dos comandos JSON) e `main.blood` (CLI de produção). `main` aceita `create`, `start`, `hold`, `login-mcp`, `issue-operate`, `renew-mcp`, `renew-operate`, `verify-stored`, `observe`, `report` e `run`; opções desconhecidas falham com erro de uso.
- `tests/<módulo>` — programas de teste, scripts e relatórios. `tests/app` compartilha o ciclo de vida de `app` e acrescenta falhas/pausas por camada. `lib/status` cobre o status pelo MCP (sem SQLite do T3, sem WebSocket próprio); `lib/t3cli` é a allowlist de escrita pela CLI `t3` (argv antigo `hellt3w.py` sem executar Python).
- `tests/docs` — prova da documentação: blocos JSON nos parsers reais, links/âncoras, paridade EN/PT, regra do nome antigo e exemplos curl/PowerShell contra uma ponte temporária com T3 falso.
- `test.sh` — compila tudo e roda as provas; `ponte/ci/build.sh` compila e roda as provas que não dependem de T3 instalado (exige `RUNNER_TEMP` definido). A documentação do usuário fica em `docs/en` e `docs/pt-BR`, com os READMEs na raiz do repositório.

## Compilar

```sh
. ../env.sh                 # ou ENV_SH=/caminho/env.sh
blood pkg lock
blood check
blood build --release app.main -o app/ponte
```

Binários compilados por `test.sh`: `app.main` (`app/ponte`), `appteste.main`, `store.teste.main`, `cfgprovar.main`, `prova.main`, `command_folder_prova.main`, `protocol_prova.main`, `runner_prova.main`, `mcp_prova.main`, `events_prova.main`, `outbox_prova.main`, `fake_curl.main`, `status_prova.main`, `t3cli_prova.main`, `ws_t3_prova.main`, `arbiter_prova.main`, `totp_prova.main`, `http_inbox_prova.main`, `http_api_prova.main` e `cli_runner.main` (usado em mais de uma pasta de teste). No Windows os executáveis recebem `.exe`. O `ponte/ci/build.sh` compila esses alvos e roda as suítes sem T3 instalado.

## Testar

```sh
./test.sh                                # tudo, escreve tests/*/saida.txt
./tests/store/provar.sh                  # uma prova isolada
RELAY_ORIGINAL=/caminho/relay_original.py ./tests/token/provar.sh
./tests/status/provar.sh                 # servidor MCP falso + T3 isolado (SEM_T3=1 pula o T3)
./tests/t3cli/provar.sh                  # 100 vetores + CLI falso nativo
```

`tests/token` não inclui a cópia da ferramenta externa: o teste de convivência lê `RELAY_ORIGINAL` e, se ausente, é pulado com aviso explícito. Variáveis aceitas: `ENV_SH`, `BLOOD`, `T3ISO`, `RELAY_ORIGINAL`, `SEM_T3`, `T3CODE_APP_DIR`. Os testes que sobem T3 isolado precisam do T3 Code instalado; `SEM_T3=1` pula a parte isolada onde há suporte. `test.sh` exige Python 3 e escreve `tests/*/saida.txt` (ignorados pelo git).
