#!/bin/bash
# Prova unica do modulo protocol em macOS, Linux e Windows (Git Bash).
# Saida literal em saida.txt. Testa protocolo, registro duravel e a pasta real.
set -u
ROOT="$(cd "$(dirname "$0")" && pwd)"
BRIDGE="$(cd "$ROOT/../.." && pwd)"
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) HOST=win ;;
  Darwin) HOST=mac ;;
  *) HOST=linux ;;
esac
if [ "$HOST" = "win" ]; then
  BRIDGE_W=$(cd "$BRIDGE" && pwd -W)
  ENV_SH="${ENV_SH:-$BRIDGE/../env-win.sh}"
  PY="${PYTHON:-python}"
  EXE="$ROOT/protocol_prova.exe"
  APP="$BRIDGE_W/app/ponte.exe"
else
  BRIDGE_W="$BRIDGE"
  ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  PY="${PYTHON:-python3}"
  EXE="$ROOT/protocol_prova"
  APP="$BRIDGE/app/ponte"
fi
if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
BLOOD="${BLOOD:-blood}"
cd "$ROOT"
OUT="$ROOT/saida.txt"
TMP=""
cleanup() {
  if [ -n "$TMP" ] && [ -d "$TMP" ]; then
    for f in $(find "$TMP" -name '*.pid' -type f 2>/dev/null); do
      pid=$(cat "$f" 2>/dev/null || true)
      if [ -n "${pid:-}" ]; then
        if [ "$HOST" = "win" ]; then "$PY" "$BRIDGE/tests/token/matar_pid.py" "$pid" >/dev/null 2>&1 || true; else kill "$pid" 2>/dev/null || true; fi
      fi
    done
    if [ "$HOST" = "win" ]; then sleep 0.3; rm -rf "$TMP" 2>/dev/null || true; else rm -rf "$TMP"; fi
  fi
}
trap cleanup EXIT
{
  echo "=== protocol provar em $(date '+%Y-%m-%d %H:%M:%S') host=$HOST ==="
  if [ "${PRONTO:-0}" = "1" ] && [ -x "$EXE" ] && { [ "$HOST" != "win" ] || [ -x "$APP" ]; }; then
    echo "pre-compilado"
  else
    cd "$BRIDGE" || exit 1
    "$BLOOD" pkg lock || { echo "FALHOU pkg lock"; exit 1; }
    "$BLOOD" check protocol_prova.main || { echo "FALHOU check"; exit 1; }
    "$BLOOD" build --release protocol_prova.main -o "$EXE" || { echo "FALHOU build"; exit 1; }
    if [ "$HOST" = "win" ] && [ ! -x "$APP" ]; then
      "$BLOOD" build --release app.main -o "$APP" || { echo "FALHOU build app"; exit 1; }
    fi
  fi
  cd "$ROOT"
  TMP="$(mktemp -d "${TMPDIR:-/tmp}/ponte-protocol-prova.XXXXXX")" || exit 1
  if [ "$HOST" = "win" ]; then TMPARG="$(cygpath -m "$TMP")"; APPARG="$(cygpath -m "$APP")"; else TMPARG="$TMP"; APPARG="$APP"; fi
  "$PY" "$ROOT/testes/provas.py" --bin "$(cygpath -m "$EXE" 2>/dev/null || echo "$EXE")" --app "$APPARG" --work "$TMPARG" 2>&1
  ST=$?
  echo "=== FIM $(date '+%Y-%m-%d %H:%M:%S') status=$ST ==="
  if [ -n "$TMP" ] && [ -d "$TMP" ]; then rm -rf "$TMP"; TMP=""; fi
  exit "$ST"
} 2>&1 | tee "$OUT"
exit ${PIPESTATUS[0]}
