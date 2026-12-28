#!/bin/bash
# Prova unica do modulo runner (Blood 0.0.23) no Windows (Git Bash), macOS e Linux.
# Uso: bash tests/runner/provar.sh   (ENV_SH=... PRONTO=1 PYTHON=... BLOOD=...)
# Saida literal em saida.txt.
set -u
set -o pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
BRIDGE="$(cd "$ROOT/../.." && pwd)"
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    WIN=1
    ENV_SH="${ENV_SH:-$BRIDGE/../env-win.sh}"
    PYTHON="${PYTHON:-python}"
    EXE="$ROOT/runner_prova.exe"
    ;;
  *)
    WIN=0
    ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
    PYTHON="${PYTHON:-python3}"
    if ! command -v "$PYTHON" >/dev/null 2>&1; then PYTHON=python; fi
    EXE="$ROOT/runner_prova"
    ;;
esac
if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
BLOOD="${BLOOD:-blood}"
cd "$ROOT" || exit 1
OUT="$ROOT/saida.txt"
TMP=""
cleanup() {
  if [ -n "$TMP" ] && [ -d "$TMP" ]; then rm -rf "$TMP"; fi
}
trap cleanup EXIT
{
  echo "=== runner provar (Windows/macOS/Linux) em $(date '+%Y-%m-%d %H:%M:%S') ==="
  if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "FALHOU: $PYTHON nao encontrado no PATH"
    exit 1
  fi
  if [ "${PRONTO:-0}" = "1" ] && [ -f "$EXE" ]; then
    echo "=== blood check/build ==="
    echo "pre-compilado"
  else
    echo "=== blood pkg lock ==="
    (cd "$BRIDGE" && "$BLOOD" pkg lock 2>&1) || { echo "FALHOU pkg lock"; exit 1; }
    echo "=== blood check (lib/runner tests/runner) ==="
    (cd "$BRIDGE" && "$BLOOD" check lib/runner tests/runner 2>&1) || { echo "FALHOU check"; exit 1; }
    echo "=== blood build --release ==="
    (cd "$BRIDGE" && "$BLOOD" build --release runner_prova.main -o "$EXE" 2>&1) || { echo "FALHOU build"; exit 1; }
  fi
  TMP="$(mktemp -d "${TMPDIR:-/tmp}/ponte-runner-prova.XXXXXX")" || exit 1
  chmod 700 "$TMP" 2>/dev/null || true
  if [ "$WIN" = "1" ]; then
    BIN_ARG="$(cygpath -w "$EXE")"
    TMP_ARG="$(cygpath -w "$TMP")"
  else
    BIN_ARG="$EXE"
    TMP_ARG="$TMP"
  fi
  "$PYTHON" "$ROOT/provas.py" "$BIN_ARG" "$TMP_ARG" 2>&1
  ST=$?
  echo "=== FIM $(date '+%Y-%m-%d %H:%M:%S') status=$ST ==="
  if [ -n "$TMP" ] && [ -d "$TMP" ]; then rm -rf "$TMP"; TMP=""; fi
  exit "$ST"
} 2>&1 | tee "$OUT"
exit ${PIPESTATUS[0]}
