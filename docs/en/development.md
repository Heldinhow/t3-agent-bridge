# Development and tests

[English](development.md) | [Português (Brasil)](../pt-BR/development.md)

The bridge is written in **Blood** 0.0.23. The pinned toolchain and its source are downloaded by the prepare scripts with SHA-256/commit verification and kept in ignored folders (`ponte/toolchain*`, `ponte/blood-repo`); Blood is not included in this repository.

## Repository layout

- `ponte/bridge/app/` — production CLI/daemon: `main.blood`, `commands.blood`, `lifecycle.blood`, `daemon.blood`, `adapter.blood`, `observe.blood`, `http_api.blood`, `protocol_answer.blood`, `protocol_t3.blood`, `protocol_backend.blood`.
- `ponte/bridge/lib/` — libraries: `store`, `cfg`, `protocol`, `command_folder`, `http_inbox`, `http_out`, `outbox`, `events`, `ws_t3`, `arbiter`, `totp`, `token`, `mcp`, `runner`, `status`, `launcher`, `t3cli`.
- `ponte/bridge/tests/<module>/` — test programs, scripts and reports; `tests/docs` checks documentation. Each suite writes `saida.txt` (ignored).
- `ponte/bridge/test.sh` — compiles all targets and runs all suites sequentially.
- `ponte/ci/build.sh` — CI build/test subset that does not need T3 Code installed; requires `RUNNER_TEMP` defined.
- `ponte/instalacao/` — example config, macOS/Windows installers, plist template and installation notes.
- `ponte/env.sh`, `ponte/env-win.sh`, `ponte/preparar-unix.sh`, `ponte/preparar-windows.sh` — pinned Blood toolchain setup.
- `docs/en/` and `docs/pt-BR/` — user documentation (this tree).
- `.github/workflows/bridge.yml` — CI: Linux, Windows and macOS on pull requests and on `main`.

## Build and test

Windows (Git Bash) / macOS/Linux:

```sh
cd ponte/bridge
. ../env-win.sh              # macOS/Linux: . ../env.sh
blood pkg lock
blood check
blood build --release app.main -o app/ponte.exe   # app/ponte on POSIX

./test.sh                    # all suites; writes tests/*/saida.txt
PRONTO=1 bash tests/http_api/provar.sh   # one suite reusing built binaries
```

Tests require Python 3 (`python3`, or `python` on Windows Git Bash). `test.sh` exercises the full set; suites that start an isolated T3 (`token`, `mcp`, `app`, parts of `status`, `events`, `ws_t3`, `arbiter`) need T3 Code installed. Isolated T3 uses `ponte/t3iso-win.py`/`ponte/t3iso.sh` and never touches the real `~/.t3` (it refuses that path). `SEM_T3=1` skips isolated-T3 portions where supported. `tests/token/convivencia.py` optionally reads an external `RELAY_ORIGINAL` path, which is not included in this repository; the test is skipped with a warning when absent.

`ponte/ci/build.sh <output-dir>` downloads the pinned Blood toolchain into `RUNNER_TEMP`, builds every target (including the test helpers `cfgprovar`, `protocol_prova`, `http_api_prova` and the production `app/ponte`), and runs the suites that do not depend on an installed T3, including `tests/docs`. On Linux with passwordless sudo it may install `acl`/`lsof` and mount a small tmpfs for volume tests. Environment variables honored by scripts: `ENV_SH`, `BLOOD`, `T3ISO`, `RELAY_ORIGINAL`, `SEM_T3`, `T3CODE_APP_DIR`, `PYTHON`.

## Documentation test (`ponte/bridge/tests/docs`)

`tests/docs/provar.sh` runs `provas.py` with the compiled test helpers. It:

- extracts every JSON code block from the Markdown documentation, loads complete config blocks through the real config loader (`cfgprovar config-load/config-display`) and validates command envelopes with the real protocol parser (`protocol_prova parse-meta`);
- checks relative links and anchors across the documentation tree;
- checks that English and Portuguese section structures match (README pair and each `docs/en`/`docs/pt-BR` pair);
- fails if the legacy folder name appears outside the allowed places (glossary, ADR and the single migration note in operations);
- when the bridge binaries are available, starts a temporary bridge with a fake T3 (reusing the `tests/http_api` fixtures) and executes every curl and PowerShell `http_api` example extracted from the docs, substituting placeholders; PowerShell examples are skipped with an explicit message only when no PowerShell executable exists.

Run it alone with `PRONTO=1 bash tests/docs/provar.sh` after building the helpers (`cfgprovar.main`, `protocol_prova.main`, `http_api_prova.main`, `app.main`). Never commit generated binaries, `saida.txt`, `prova-run/` or local config/secrets; they are ignored.

## Conventions

- Keep protocol behavior in `lib/protocol` and transport behavior in `app/http_api.blood` / `lib/command_folder`; new command types get their own handler file under `app/` and are wired in the protocol executor.
- Never log, print or journal secrets, Bearer tokens, TOTP codes or raw command bodies; `t3.answer` journal hashes exclude the TOTP field.
- File permissions and ownership checks are mandatory on every read/write of the bridge's own files (`lib/cfg/secure_fs`); tests cover POSIX and Windows ACL behavior. The T3 Code launcher is not one of them: it belongs to T3 Code and is trusted by its exact content (ADR 0002).
- Do not add personal paths, real hosts, users or secrets to docs or tests; use `example.invalid` and placeholders.
- Keep `docs/en` and `docs/pt-BR` equivalent in section structure and examples; run the docs test after changing either tree.
