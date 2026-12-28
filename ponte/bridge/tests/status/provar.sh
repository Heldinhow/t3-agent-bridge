#!/bin/bash
# Prova unica do modulo status (Blood 0.0.23): servidor MCP falso local e T3 isolado real.
# Saida literal em saida.txt; limpa processos criados, portas e pastas ao final.
set -u

SIS=$(uname -s)
case "$SIS" in
  MINGW*|MSYS*|CYGWIN*) WIN=1; EH_LINUX=0; EH_MAC=0 ;;
  Linux*) WIN=0; EH_LINUX=1; EH_MAC=0 ;;
  Darwin*) WIN=0; EH_LINUX=0; EH_MAC=1 ;;
  *) WIN=0; EH_LINUX=0; EH_MAC=1 ;;
esac
if [ "$WIN" = "1" ]; then
  W=$(cd "$(dirname "$0")" && pwd -W)
else
  W=$(cd "$(dirname "$0")" && pwd)
fi
BRIDGE=$(cd "$W/../.." && pwd)
if [ "$WIN" = "1" ]; then
  ENV_SH="${ENV_SH:-$BRIDGE/../env-win.sh}"
  PY="${PYTHON:-python}"
  EXE="$W/status_prova.exe"
  RUNNER="$W/cli_runner.exe"
  T3APP="${T3CODE_APP_DIR:-$(cygpath -m "$LOCALAPPDATA")/Programs/t3code}"
else
  if [ "$EH_LINUX" = "1" ] && [ -f "$BRIDGE/../env-linux.sh" ]; then
    ENV_SH="${ENV_SH:-$BRIDGE/../env-linux.sh}"
  else
    ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  fi
  PY="${PYTHON:-python3}"
  EXE="$W/status_prova"
  RUNNER=""
  if [ "$EH_MAC" = "1" ]; then
    T3APP="${T3CODE_APP_DIR:-/Applications/T3 Code (Nightly).app/Contents}"
  else
    T3APP="${T3CODE_APP_DIR:-/opt/t3code}"
  fi
fi
T3ISO="${T3ISO:-$BRIDGE/../t3iso-win.py}"
if [ "$WIN" = "1" ]; then
  export MCP_CLI_RUNNER="$RUNNER"
fi

OUT="$W/saida.txt"
WORK="$W/prova-run"
limpar() {
  if [ -d "$WORK" ]; then
    for f in "$WORK"/*.t3pid "$WORK"/*/*.t3pid; do
      [ -f "$f" ] || continue
      pid=$(cat "$f" 2>/dev/null || true)
      if [ -n "${pid:-}" ]; then
        if [ "$WIN" = "1" ]; then
          "$PY" "$W/../token/matar_pid.py" "$pid" 2>/dev/null || true
        else
          kill "$pid" 2>/dev/null || kill -- -"$pid" 2>/dev/null || true
        fi
      fi
    done
  fi
  wait 2>/dev/null || true
  if [ "$WIN" = "1" ]; then sleep 0.3; rm -rf "$WORK" 2>/dev/null || true; else rm -rf "$WORK"; fi
}
trap limpar EXIT

rm -rf "$WORK"
rm -f "$OUT"
mkdir -p "$WORK"
{
  echo "=== PROVA DO MODULO STATUS (Blood 0.0.23, MCP) ==="
  echo "data=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  echo "diretorio=pasta_do_script"
  if [ "$WIN" = "1" ]; then echo "plataforma=Windows (Git Bash)"; elif [ "$EH_LINUX" = "1" ]; then echo "plataforma=Linux"; else echo "plataforma=macOS"; fi
  echo ""
  echo "=== compilacao (--release) ==="
  if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
  BLOOD="${BLOOD:-blood}"
  if [ "${PRONTO:-0}" = "1" ] && [ -x "$EXE" ]; then
    echo "pre-compilado"
  else
    cd "$BRIDGE" || exit 1
    "$BLOOD" pkg lock || { echo "FALHOU pkg lock"; exit 1; }
    "$BLOOD" check status_prova.main || { echo "FALHOU check"; exit 1; }
    "$BLOOD" build --release status_prova.main -o "$EXE" || { echo "FALHOU build"; exit 1; }
    if [ "$WIN" = "1" ]; then
      "$BLOOD" build --release cli_runner.main -o "$RUNNER" || { echo "FALHOU build cli_runner"; exit 1; }
    fi
  fi
  echo "binario=$(ls -l "$EXE" | awk '{print $5}') bytes"
  echo ""
  echo "=== provas ==="
  TMPARG="$WORK"
  if [ "$WIN" = "1" ]; then TMPARG="$(cygpath -m "$WORK")"; fi
  SEM=()
  if [ "${SEM_T3:-0}" = "1" ]; then SEM=(--sem-t3); fi
  "$PY" "$W/testes/provas.py" --bin "$(cygpath -m "$EXE" 2>/dev/null || echo "$EXE")" --work "$TMPARG" \
      --t3iso "$T3ISO" --t3-app "$T3APP" ${SEM[@]+"${SEM[@]}"} 2>&1
  ST=$?
  echo ""
  echo "=== FIM $(date '+%Y-%m-%d %H:%M:%S') status=$ST ==="
  exit "$ST"
} 2>&1 | tee "$OUT"
exit ${PIPESTATUS[0]}
