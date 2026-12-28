# Operações, atualização e limitações

[English](../en/operations.md) | [Português (Brasil)](operations.md)

## Referência da CLI

```text
ponte <create|start|hold|login-mcp|issue-operate|renew-mcp|renew-operate|verify-stored|observe|report|run> <root> [flags]
```

`<root>` é a pasta de dados da ponte contendo `config.json`, `ponte.sqlite` e `secrets/` (padrões instalados: `~/Library/Application Support/ponte-blood` no macOS; `%LOCALAPPDATA%\ponte-blood` no Windows; `PONTE_BLOOD_DATA` sobrepõe a raiz do instalador macOS). Todo comando pega `<root>/.lock` e exige `config.json`; exceto `create`, todos exigem um `ponte.sqlite` existente. Erros imprimem `ERROR kind=<kind> detail=<detail>` e saem 1. Flag desconhecida ou valor ausente falha com `kind=usage`.

Flags: `--name <sessão>` (padrão `installation.name`), `--home <dir>`, `--t3-home <dir>`, `--tmp <dir>`, `--prazo-ms <ms>` (timeout da CLI do T3 para issue/renew, padrão 30000), `--timeout-ms <ms>` (espera do callback OAuth, padrão 300000), `--hold-ms <ms>` (`hold`, padrão 60000), `--since <ISO UTC>` (obrigatório em `report`, `YYYY-MM-DDTHH:MM:SSZ` ou `YYYY-MM-DDTHH:MM:SS.mmmZ`). Em `run`, `issue-operate` e `renew-operate`, `--home`/`--t3-home`/`--tmp` omitidos assumem `HOME`/`USERPROFILE`, `T3CODE_HOME` ou `<home>/.t3`, e `<root>/tmp` (criado privado); flags explícitas sempre vencem.

| Comando | O que faz |
| --- | --- |
| `create` | Pega a trava, valida a config, cria `ponte.sqlite`, confere permissões e imprime `CREATE_OK`. Falha com `database_exists` se o banco existir. Não cria `secrets/` nem tokens. |
| `start` | Sessão curta de diagnóstico: pega a trava, carrega config/banco, imprime `TOKENS mcp=<Valid|ExpiresSoon|Expired|Absent> operate=...`, `ORPHANS ...`, `START_OK`, solta a trava e imprime `SHUTDOWN_OK`. Não inicia o daemon; funciona mesmo sem tokens. |
| `hold` | Como `start` mais `READY`; fica vivo até SIGTERM/SIGINT (CTRL_BREAK no Windows) ou `--hold-ms`, segurando trava/banco. |
| `run` | O daemon. Exige token `mcp-read` não vencido (senão sai `mcp_token_missing` sem `RUN_OK`). Roda streams de eventos + reconciliador, outbox, tarefas de pasta de comandos, pollers de HTTP inbox, servidor HTTP local (só se habilitado), recuperação e limpeza. Imprime `RUN_OK channels=<n> command_folder=<n> inbox=<n> http_api=<0|1>`, `RUN facts=... queued=... streams=... uptime_s=...` periódico, alertas `RUN status=alert ...` e `SHUTDOWN_OK` na parada limpa. Token de operação ausente/vencido gera alerta e não derruba o daemon. |
| `login-mcp` | Login OAuth PKCE contra o T3, imprime `AUTH_URL <url>`, espera o callback local, salva `mcp-read`, imprime `LOGIN_OK ...` e `SAVE_OK kind=mcp`. |
| `issue-operate` | Roda `paths.t3_cli` para emitir sessão de 90 dias `orchestration:read orchestration:operate`, valida e salva `t3-operate`; imprime `ORPHANS ...` e `SAVE_OK kind=operate`. |
| `renew-mcp` | Novo login OAuth, verifica o token no MCP do T3, salva e tenta revogar o antigo via `POST /oauth/mcp/revoke`; imprime `RENEW_OK kind=mcp revocation=<revoked|none_active|left_active> warning=[...]`. Mantém o token antigo se algum passo antes de salvar falhar. |
| `renew-operate` | Emite token de operação novo pela CLI do T3, valida contra a leitura real do WebSocket, salva e revoga a sessão antiga quando é possível provar; imprime `RENEW_OK kind=operate revocation=... warning=[...]`. |
| `verify-stored` | Checagens ao vivo com os tokens salvos: MCP `events/poll` para `mcp-read`, handshake WebSocket e `orchestration.subscribeShell` para `t3-operate`; imprime `VERIFY mcp=<status> operate=<status> operate_ws=<ok|fail|absent>`; sai diferente de zero (`verify_failed`) a menos que tudo esteja aceito/ok. |
| `observe` | Modo passivo: precisa de `mcp-read`; roda os mesmos streams/reconciliador para os canais configurados, gravando fatos e linhas pendentes de outbox, mas **não** envia webhooks, **não** roda entradas e não faz escrita no T3. Imprime `OBSERVE_OK channels=<n>`, `OBSERVE facts=...` periódico e `SHUTDOWN_OK`. Avisos deixados pendentes são entregues se `run` iniciar depois no mesmo banco. |
| `report` | Linhas JSON só leitura de `ponte.sqlite` desde `--since`: `{"type","recorded_at","occurred_at","title","channels","silent"}`. `channels` lista canais que ainda têm linhas pendentes de outbox para o fato na hora da consulta. Fatos silenciosos/internos têm `silent:true`, `channels` vazio e `occurred_at`/`title` nulos. Não imprime `SHUTDOWN_OK`; pagina internamente (100 por página). |

Um `run`/`observe` limpo para em SIGTERM/SIGINT (e CTRL_BREAK/Signal.Quit no Windows), solta banco/trava/umask e imprime `SHUTDOWN_OK`; término forçado é recuperado na próxima partida (jobs legados de pasta inacabados recebem resultado interrompido; comandos JSON novos e respostas do T3 reivindicadas recuperam ou devolvem `interrupted` sem repetir).

## Diagnóstico

Com o serviço parado:

```sh
"$ROOT/bin/ponte" verify-stored "$ROOT"
```

Esperado `VERIFY mcp=Accepted operate=Accepted operate_ws=ok` e saída 0. `start` mostra validade dos tokens (`Valid`, `ExpiresSoon` em até 7 dias, `Expired`, `Absent`) e sessões órfãs do T3. Com o daemon rodando, veja `ponte.log` para `RUN_OK`, `RUN facts=...` periódico e `RUN status=alert ...`:

- `kind=channel_paused reason=...` — canal de outbox pausado (segredo ausente/inseguro/inválido/vazio/grande demais/auth inválida, URL/formato ruim, status HTTP errado); veja as limitações.
- `kind=totp_not_enrolled count=<n>` — canal com `authenticator: true` sem `<id>.totp` válido.
- `kind=operate_token reason=missing|expired` — `t3-operate` ausente/vencido; aprovações, respostas e `t3.pending` falham com `no_token`.
- `kind=recovery_error` / `status=recovery ...` — passada de recuperação de pedidos inacabados.
- Falhas de partida: `ERROR kind=http_api_port detail=...` (porta ocupada/indisponível em 127.0.0.1), `ERROR kind=http_api_secret ...` (`<id>.input` ausente/curto `<32`/inseguro/repetido em canal `http_api` ligado), `ERROR kind=command_folder_error`, `ERROR kind=command_journal_error`, `ERROR kind=mcp_token_missing`, `ERROR kind=already_locked`.
- Relatório opcional de fatos com o serviço parado: `"$ROOT/bin/ponte" report "$ROOT" --since "2026-01-01T00:00:00Z"` — só fatos locais, não prova de entrega de webhook.

## Atualizar

Pare o serviço primeiro para nenhum processo segurar a trava ou o binário antigo; faça backup de `config.json`, `secrets/` e opcionalmente `ponte.sqlite`. Baixe o código novo e recompile (`blood pkg lock && blood check && blood build --release app.main -o app/ponte` ou `app/ponte.exe`). Substitua o binário instalado:

- macOS: `cp ponte/bridge/app/ponte "$ROOT/bin/ponte"` (modo `755`), ou pare o agente e rode `instalar-mac.sh` de novo (preserva `config.json` existente, copia o binário novo e recarrega o agente);
- Windows: `Copy-Item .\ponte\bridge\app\ponte.exe "$ROOT\bin\ponte.exe" -Force` com a tarefa parada. **Não** rode `instalar-windows.ps1` de novo numa instalação existente: o passo `ponte create` falha com `database_exists`.
- Linux: substitua o binário que você inicia no seu supervisor.

Reinicie o serviço (macOS `launchctl bootstrap ...`; Windows `Start-ScheduledTask -TaskName PonteBlood`). Confira `RUN_OK` no log. O schema do banco é v2; mantenha o banco e deixe a ponte validá-lo na abertura (schemas futuros são recusados). Mudanças de config/segredo também exigem parar e reiniciar. O estado persistente de pausa do outbox fica no banco e não é limpo por reinício nem por troca de segredo.

## Desinstalar

macOS:

```sh
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
# Opcional depois de revogar as sessões do T3:
# rm -rf "$HOME/Library/Application Support/ponte-blood"
```

Windows (o `-Uninstall` do instalador só remove a tarefa; dados e config ficam):

```powershell
powershell -ExecutionPolicy Bypass -File .\ponte\instalacao\instalar-windows.ps1 -Uninstall -Root "$env:LOCALAPPDATA\ponte-blood"
# Depois, opcionalmente remova a pasta da raiz:
# Remove-Item -Recurse -Force "$env:LOCALAPPDATA\ponte-blood"
```

Revogue as sessões do T3 criadas pela ponte com os controles de autenticação do próprio T3 Code (por exemplo CLI do T3 `auth session list` e `auth session revoke <session-id>`; `renew-mcp` também mostra como a ponte revoga o token OAuth MCP via `/oauth/mcp/revoke`). Remova `secrets/` e `ponte.sqlite` depois de revogar para não restar credencial.

## Nota de migração

O valor antigo de adaptador `mailbox`, os nomes antigos de limite `mailbox_request_bytes`/`mailbox_output_bytes` e o formato argv antigo continuam aceitos e mantêm o comportamento anterior. Mudar uma configuração existente é opcional; esta documentação usa `command_folder` e os nomes novos de limite. Nome antigo e nome novo para o mesmo limite não podem ser misturados na mesma config.

## Limitações conhecidas

1. **A trava de instância cobre todo comando.** Toda operação de CLI pega `<root>/.lock` antes de ler config/banco. Enquanto o daemon roda, qualquer outro comando falha com `already_locked`. Os instaladores iniciam/registram o serviço antes de tokens/banco/segredos existirem: no macOS pare o LaunchAgent antes de `create`/tokens; no Windows mantenha a tarefa agendada parada até o setup terminar.
2. **O instalador macOS não cria o banco e inicia o agente na hora.** `instalar-mac.sh` copia binário/config e faz bootstrap de um LaunchAgent `RunAtLoad`+`KeepAlive`, mas nunca roda `ponte create`. Até `create` rodar, o agente falha/retenta (`database_missing`); pare com `launchctl bootout`, crie o banco, grave segredos, emita/verifique tokens e faça bootstrap de novo.
3. **Rodar o instalador Windows de novo falha com banco existente.** `instalar-windows.ps1` preserva `config.json` mas sempre chama `ponte create`; se `ponte.sqlite` existir, `create` devolve `database_exists` e o instalador lança erro antes de registrar a tarefa. Atualize substituindo `bin\ponte.exe` com a tarefa parada.
4. **Comandos de token do Windows ainda exigem uma CLI nativa do T3.** No Windows, `t3.start`, `t3.send` e os comandos de thread do formato antigo da pasta de comandos aceitam o lançador padrão `t3.cmd` do T3 Code (a ponte lê o arquivo e inicia o executável do T3 direto; `.bat` e qualquer outro `.cmd` são recusados). Emitir e renovar token ainda exigem um programa nativo absoluto `.exe`/`.com`, então apontar `paths.t3_cli` para `t3.cmd` significa:
   - `issue-operate`, `renew-operate` e `hellt3a.py issue-token`/`renew` legados falham antes de rodar a CLI (`ERROR kind=token_error detail=spawn: ...` / `ISSUE_FAILED`/`RENEW_FAILED`);
   - sem token de operação, `verify-stored` falha com `operate=Absent`/`operate_ws=absent`, e aprovações, respostas e `t3.pending` pela ponte falham com `no_token` (`NO_TOKEN` no argv legado);
   - avisos e `login-mcp` (OAuth, sem CLI) continuam funcionando. Não há wrapper nativo incluído, nem CLI para importar token de operação emitido fora.
5. **Pausa de outbox é pegajosa e não tem comando de retomada.** Segredos de saída ausentes/inválidos, 2xx inesperado, outros 4xx, URL/corpo/cabeçalho/formato ruim pausam o canal em `ponte.sqlite`. `store.resume_channel` existe na biblioteca mas nenhum comando de produção chama; reiniciar o daemon não limpa. Recuperação avançada exige parar o serviço e limpar `pausado` na tabela `channels` do SQLite (faça backup antes; mantenha as permissões do banco privadas), ou recriar o banco.
6. **`http_inbox` só consulta depois que o aviso do pedido foi entregue àquele canal.** `should_poll` exige um pedido aberto cuja linha `request.opened` do outbox esteja entregue para o canal. Canal com entrada `http_inbox` mas sem saída webhook funcionando (ou com webhook falhando/pausado) nunca consulta a inbox. Também não responde pergunta com texto livre, só `approve`/`deny` com `ref`/`code`.
7. **Aprovação pelo argv legado da pasta de comandos precisa de `authenticator: false`.** O envelope argv antigo não tem campo TOTP, então num canal com `authenticator: true` um `approve` pelo argv antigo sempre falha com `USAGE` (`aprovar exige ref/code do pedido`); só `deny` funciona. O envelope JSON de comando aceita `ref` + `totp`; use-o para aprovações autenticadas, ou ponha `authenticator: false` em canais que só usam argv antigo.
8. **Sem comando de produção para cadastrar TOTP.** Criar `secrets/<id>.totp` e cadastrar no aplicativo autenticador é manual (ou pelas funções da biblioteca em `lib/totp`); não existe `ponte enroll-totp`.
9. **As interfaces internas do T3 podem mudar.** A ponte depende da extensão/protocolo MCP de eventos do T3 e do endpoint/protocolo WebSocket interno (`/ws?orchestrationProtocol=2`, `orchestration.dispatchCommand`, `runtime-request.respond`). São interfaces internas do T3, não contrato de estabilidade; uma atualização do T3 Code pode quebrar a ponte com `t3_protocol_error`/`protocol_incompatible` ou erros de transporte.
10. **Suporte de plataforma e escopo de rede.** Testado no Windows x86_64 (Git Bash), com Linux coberto pelo CI; o build/instalador macOS arm64 existe mas ainda não foi verificado neste branch. Linux não tem script de instalação; o pacote macOS é só arm64. A HTTP API escuta só em `127.0.0.1` e recusa qualquer outro `Host` (proxy reverso/túnel que reescreve `Host` recebe 403); acesso remoto não foi validado e não é suportado. O caminho do curl para webhook/inbox é fixo (`/usr/bin/curl` ou `C:/Windows/System32/curl.exe`), proxy/redirecionamento não são suportados, e URLs de `http_inbox` precisam ser HTTPS.
11. **`channels` do `report` é estado atual de entrega pendente.** Lista canais com linhas pendentes de outbox para o fato na hora da consulta, não canais históricos entregues/elegíveis. `observe` ainda grava fatos e linhas pendentes de outbox; iniciar o daemon depois nesse banco vai entregá-las.
12. **`muse` tira `ref`/`code`; caminhos de `project`/`add-project` do `hellt3w` legado precisam começar com `/`; tipos `unknown` de pedido do T3 são tratados com conservadorismo.** Para `muse`, use `t3.pending` para obter o `ref`; `http_inbox` precisa de `canonical` ou `max` porque exige `ref` e `code`. São restrições intencionais, mas podem surpreender integrações novas.
