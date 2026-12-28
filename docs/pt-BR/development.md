# Desenvolvimento e testes

[English](../en/development.md) | [Português (Brasil)](development.md)

A ponte é escrita em **Blood** 0.0.23. A toolchain fixada e o fonte dela são baixados pelos scripts de preparação com verificação de SHA-256/commit e ficam em pastas ignoradas (`ponte/toolchain*`, `ponte/blood-repo`); o Blood não está neste repositório.

## Estrutura do repositório

- `ponte/bridge/app/` — CLI/daemon de produção: `main.blood`, `commands.blood`, `lifecycle.blood`, `daemon.blood`, `adapter.blood`, `observe.blood`, `http_api.blood`, `protocol_answer.blood`, `protocol_t3.blood`, `protocol_backend.blood`.
- `ponte/bridge/lib/` — bibliotecas: `store`, `cfg`, `protocol`, `command_folder`, `http_inbox`, `http_out`, `outbox`, `events`, `ws_t3`, `arbiter`, `totp`, `token`, `mcp`, `runner`, `status`, `launcher`, `t3cli`.
- `ponte/bridge/tests/<módulo>/` — programas de teste, scripts e relatórios; `tests/docs` confere a documentação. Cada suíte escreve `saida.txt` (ignorado).
- `ponte/bridge/test.sh` — compila todos os alvos e roda todas as suítes em sequência.
- `ponte/ci/build.sh` — subconjunto de build/teste do CI que não precisa do T3 Code instalado; exige `RUNNER_TEMP` definido.
- `ponte/instalacao/` — config de exemplo, instaladores macOS/Windows, modelo de plist e notas de instalação.
- `ponte/env.sh`, `ponte/env-win.sh`, `ponte/preparar-unix.sh`, `ponte/preparar-windows.sh` — preparação da toolchain fixada do Blood.
- `docs/en/` e `docs/pt-BR/` — documentação do usuário (esta árvore).
- `.github/workflows/bridge.yml` — CI: Linux, Windows e macOS em pull requests e na `main`.

## Compilar e testar

Windows (Git Bash) / macOS/Linux:

```sh
cd ponte/bridge
. ../env-win.sh              # macOS/Linux: . ../env.sh
blood pkg lock
blood check
blood build --release app.main -o app/ponte.exe   # app/ponte no POSIX

./test.sh                    # todas as suítes; escreve tests/*/saida.txt
PRONTO=1 bash tests/http_api/provar.sh   # uma suíte reaproveitando binários compilados
```

Os testes exigem Python 3 (`python3`, ou `python` no Windows Git Bash). O `test.sh` roda o conjunto completo; as suítes que sobem T3 isolado (`token`, `mcp`, `app`, partes de `status`, `events`, `ws_t3`, `arbiter`) precisam do T3 Code instalado. O T3 isolado usa `ponte/t3iso-win.py`/`ponte/t3iso.sh` e nunca toca o `~/.t3` real (ele recusa esse caminho). `SEM_T3=1` pula as partes com T3 isolado onde há suporte. `tests/token/convivencia.py` lê opcionalmente um caminho externo `RELAY_ORIGINAL`, que não está neste repositório; o teste é pulado com aviso quando ausente.

O `ponte/ci/build.sh <pasta-de-saida>` baixa a toolchain fixada do Blood para `RUNNER_TEMP`, compila todos os alvos (incluindo os ajudantes de teste `cfgprovar`, `protocol_prova`, `http_api_prova` e o `app/ponte` de produção) e roda as suítes que não dependem do T3 instalado, incluindo `tests/docs`. No Linux com sudo sem senha ele pode instalar `acl`/`lsof` e montar um tmpfs pequeno para testes de volume. Variáveis de ambiente aceitas pelos scripts: `ENV_SH`, `BLOOD`, `T3ISO`, `RELAY_ORIGINAL`, `SEM_T3`, `T3CODE_APP_DIR`, `PYTHON`.

## Teste da documentação (`ponte/bridge/tests/docs`)

`tests/docs/provar.sh` roda `provas.py` com os ajudantes de teste compilados. Ele:

- extrai todo bloco de código JSON dos arquivos Markdown, carrega blocos completos de config pelo carregador real (`cfgprovar config-load/config-display`) e valida envelopes de comando pelo parser real do protocolo (`protocol_prova parse-meta`);
- confere links relativos e âncoras em toda a árvore de documentação;
- confere que a estrutura de seções em inglês e português casa (par dos READMEs e cada par `docs/en`/`docs/pt-BR`);
- falha se o nome antigo da pasta aparecer fora dos lugares permitidos (glossário, ADR e a única nota de migração em operations);
- quando os binários da ponte estão disponíveis, sobe uma ponte temporária com T3 falso (reaproveitando os fixtures de `tests/http_api`) e executa todo exemplo curl e PowerShell de `http_api` extraído dos docs, trocando placeholders; exemplos PowerShell são pulados com mensagem explícita só quando não existe executável PowerShell.

Rode sozinho com `PRONTO=1 bash tests/docs/provar.sh` depois de compilar os ajudantes (`cfgprovar.main`, `protocol_prova.main`, `http_api_prova.main`, `app.main`). Nunca faça commit de binários gerados, `saida.txt`, `prova-run/` ou config/segredos locais; eles são ignorados.

## Convenções

- Mantenha comportamento de protocolo em `lib/protocol` e comportamento de transporte em `app/http_api.blood` / `lib/command_folder`; tipo novo de comando ganha um arquivo de handler próprio em `app/` e é ligado no executor do protocolo.
- Nunca registre em log, imprima ou grave em diário segredos, Bearer, códigos TOTP ou corpos crus de comando; o hash do diário de `t3.answer` exclui o campo TOTP.
- Checagens de permissão e dono de arquivo são obrigatórias em toda leitura/escrita dos arquivos da própria ponte (`lib/cfg/secure_fs`); os testes cobrem POSIX e ACL do Windows. O lançador do T3 Code não é um deles: pertence ao T3 Code e só é aceito pelo conteúdo exato (ADR 0002).
- Não acrescente caminhos pessoais, hosts reais, usuários ou segredos em docs nem testes; use `example.invalid` e placeholders.
- Mantenha `docs/en` e `docs/pt-BR` equivalentes em estrutura de seções e exemplos; rode o teste de docs depois de mudar qualquer uma das árvores.
