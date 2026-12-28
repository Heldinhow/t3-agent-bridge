#!/bin/bash
# Prova unica do modulo command_folder em macOS, Linux e Windows (Git Bash). Saida literal em saida.txt.
set -u
set -o pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
BRIDGE="$(cd "$ROOT/../.." && pwd)"
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) HOST=win ;;
  Darwin) HOST=mac ;;
  *) HOST=linux ;;
esac
if [ "$HOST" = "win" ]; then
  ENV_SH="${ENV_SH:-$BRIDGE/../env-win.sh}"
  PY="${PYTHON:-python}"
  EXE="$ROOT/command_folder_prova.exe"
else
  ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  PY="${PYTHON:-python3}"
  EXE="$ROOT/command_folder_prova"
fi
if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
BLOOD="${BLOOD:-blood}"
cd "$ROOT"
OUT="$ROOT/saida.txt"
TMP=""
cleanup() {
  if [ -n "$TMP" ] && [ -d "$TMP" ]; then rm -rf "$TMP"; fi
}
trap cleanup EXIT
{
  echo "=== command_folder provar em $(date '+%Y-%m-%d %H:%M:%S') host=$HOST ==="
  echo "semente registrada: fuzz=${SEED_FUZZ:-20261227} crash=${SEED_CRASH:-20261227}"
  if [ "${PRONTO:-0}" = "1" ] && [ -x "$EXE" ]; then
    echo "=== blood pkg lock/check/build ==="
    echo "pre-compilado"
  else
    echo "=== blood pkg lock ==="
    (cd "$BRIDGE" && "$BLOOD" pkg lock 2>&1) || { echo "FALHOU pkg lock"; exit 1; }
    echo "=== blood check ==="
    (cd "$BRIDGE" && "$BLOOD" check command_folder_prova.main 2>&1) || { echo "FALHOU check"; exit 1; }
    echo "=== blood build --release ==="
    (cd "$BRIDGE" && "$BLOOD" build --release command_folder_prova.main -o "$EXE" 2>&1) || { echo "FALHOU build"; exit 1; }
  fi
  TMP="$(mktemp -d "${TMPDIR:-/tmp}/ponte-command_folder-prova.XXXXXX")" || exit 1
  chmod 700 "$TMP"
  if [ "$HOST" = "win" ]; then TMPARG="$(cygpath -m "$TMP")"; else TMPARG="$TMP"; fi
  "$PY" "$ROOT/provas.py" "$EXE" "$TMPARG" 2>&1
  ST=$?
  echo "=== FIM $(date '+%Y-%m-%d %H:%M:%S') status=$ST ==="
  if [ -n "$TMP" ] && [ -d "$TMP" ]; then rm -rf "$TMP"; TMP=""; fi
  exit "$ST"
} 2>&1 | tee "$OUT"
exit ${PIPESTATUS[0]}
