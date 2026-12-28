# `t3cli` — allowlist e regras de `hellt3w.py`

Biblioteca: `lib/t3cli/t3cli.blood` (pacote `t3cli`). Prova: `tests/t3cli`.

Porte fiel da allowlist e das validações de `hellt3w.py` (spec §3.4 e §6.4),
executando a CLI configurada em `paths.t3_cli`. Nenhuma escrita no banco do T3,
nenhum shell, nenhum Python executado: `python3 hellt3w.py ...` é apenas o padrão
de argv antigo aceito pelo command_folder.

## API pública

- `t3cli.Call { command, argv: Vec<str>, stdin: Option<str>, wait: bool }`.
- `t3cli.build_call(args) -> Result<Call, str>` (puro): `args` são os argumentos
  depois de `hellt3w.py`.
  - `start <project> <message> [--title <t>] [--worktree <ref> [--branch <name>]] [--wait]`
    -> `["thread","start",<project>,"-", ...opções..., "--json"]`, mensagem no `stdin`.
  - `send <thread> <message> [--wait]` -> `["thread","send",<thread>,"-",("--wait")?,"--json"]`.
  - `show <thread>` -> `["thread","show",<thread>,"--json"]`.
  - `list <project>` -> `["thread","list","--project",<project>,"--json"]`.
  - `add-project <abs> [--title <t>]` -> `["project","add",<abs>,("--title",<t>)?]`,
    sem `--json`.
  - Opções são emitidas na ordem recebida; `--json` sempre por último; flags
    repetidas, desconhecidas ou sem valor são recusadas; `--branch` exige
    `--worktree`. Validações: `IDENTIFIER` (`[A-Za-z0-9][A-Za-z0-9:%_.-]{0,199}`),
    caminho absoluto de projeto/add-project (`/...`, imprimível, ≤500 chars,
    regra do spec), mensagem não vazia/sem NUL/≤20000 chars, título não
    vazio/imprimível/≤200/não começa com `-`, ref `[A-Za-z0-9][A-Za-z0-9._/-]{0,99}`
    sem `..`/`//`/fim `/`, `.` ou `.lock`.
- `t3cli.classify_argv(argv) -> command_folder.Classification` (puro): aceita
  `["python3","hellt3w.py", ...]`; `start/send --wait` vão para a fila
  `Waiting`, o resto para `Quick`; inválidos viram `Refused { reason }`.
- `t3cli.Config { cli_path, home, t3_home, tmp, cwd, timeout_ms = 560000,
  max_output_bytes = 200000 }`.
- `t3cli.validate_program(path) -> Result<(), str>` (puro, conforme o sistema):
  Windows exige caminho absoluto com unidade e `.exe`/`.com`; `.cmd`/`.bat` são
  recusados com mensagem explícita ("batch scripts (.bat/.cmd) are never run"). POSIX
  exige caminho absoluto começando em `/`.
- `t3cli.environment(cfg) -> Vec<str>`: mesmo ambiente mínimo de
  `token.env_minimo` (Windows: `HOME/USERPROFILE/APPDATA/LOCALAPPDATA/TEMP/TMP/
  T3CODE_HOME/SystemRoot/windir/SystemDrive/OS/ComSpec/PATHEXT/PATH/
  XDG_CACHE_HOME`; POSIX: `HOME/T3CODE_HOME/PATH=/usr/bin:/bin/TMPDIR/LANG=C`).
  Nada do ambiente do usuário é herdado.
- `t3cli.run_call(call, timeout_ms, cfg, stop) -> command_folder.CommandResult`
  (`needs { std.sys.Process, std.sys.Clock, std.sys.ProcSys, std.tasks.Tasks, std.sys.Fs }`):
  resolve o caminho por `lib/launcher` (no Windows o `t3.cmd` padrão do T3 Code é
  lido e o executável nativo indicado é iniciado direto, com o script de entrada
  primeiro e `T3CODE_CLI_PATH`, `ELECTRON_RUN_AS_NODE=1` e
  `T3CODE_DESKTOP_CLI_LAUNCHER=1` no ambiente; `.bat` e outros `.cmd` são
  recusados; nativos e POSIX passam como estão), executa por caminho absoluto,
  sem shell, via `runner.run`; `stdin` recebe só a mensagem de `start/send`
  (devnull nos demais); `cwd` é `cfg.cwd` ou `cfg.tmp`; prazo efetivo é
  `min(timeout_ms, cfg.timeout_ms)` (0 usa `cfg.timeout_ms`, padrão 560 s); saída
  limitada por `max_output_bytes` (drena o excesso e marca `truncated`); exit
  code da CLI repassado. Sucesso/violação de exit -> `Ran`; timeout ->
  `Ran { ok:false, error:"T3CLI_TIMEOUT: timeout after ...s" }`; launcher ausente
  ou executável ausente -> `Failed { error:"T3CLI_NOT_FOUND: ..." }`; caminho
  inválido, `.bat` ou launcher adulterado -> `Failed { error:"T3CLI_REFUSED: ..." }`.
- `t3cli.run_argv(argv, timeout_ms, cfg, stop) -> command_folder.CommandResult`: aceita o
  argv antigo completo `["python3","hellt3w.py", ...]` e chama `run_call`.

## Limites e decisões

- O limite de saída vem de `limits.command_output_bytes` (recebido em `Config.max_output_bytes`); aqui só é capturado pelo
  `runner` com o limite configurado, sem truncar em argv/stdin.
- O prazo padrão é 560 s (constante `t3cli.TIMEOUT_MS`). O chamador pode passar o
  timeout do pedido da command_folder; vale o menor entre os dois, reproduzindo o prazo
  interno antigo (560 s) e o prazo externo da command_folder.
- A regra de caminho absoluto de `project`/`add-project` é a do spec (começa em
  `/`), a mesma da ponte original no macOS; caminhos Windows com unidade não são
  aceitos nesses dois campos. O caminho `paths.t3_cli`, ao contrário, segue o
  formato absoluto de cada sistema; no Windows pode ser o `t3.cmd` do T3 Code.

## Prova

```sh
cd ponte/bridge
. ../env.sh
PRONTO=0 bash tests/t3cli/provar.sh
```

A prova roda 100 vetores puros de `build_call`/`classify` (26 válidos, 74
recusados) e executa um CLI falso nativo (o próprio binário de prova copiado com
`.cfg`) para conferir argv, stdin, ambiente mínimo, cwd, saída limitada, timeout,
repasse de exit code/stdout/stderr, executável ausente/relativo. No Windows, também
confere quais `t3.cmd` são aceitos e a recusa de adulterados, de outros `.cmd` e de
todo `.bat`. Saída literal em `saida.txt`.
