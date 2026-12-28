#!/bin/bash
# Reproduz todas as provas de cfg (secure_fs + config) em macOS, Linux e Windows (Git Bash).
# Saida literal em saida.txt. Uso: ./provar.sh   (PRONTO=1 reaproveita o binario ja compilado)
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
  EXE="$ROOT/cfgprovar.exe"
else
  ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  PY="${PYTHON:-python3}"
  EXE="$ROOT/cfgprovar"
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
# Mensagem do compilador traz caminho pessoal: so aparece quando a compilacao falha.
compilar() {
  local saida rc
  if saida="$("$BLOOD" build --release "$@" 2>&1)"; then
    echo "ok: compilado $1"
  else
    rc=$?; echo "$saida"; return $rc
  fi
}

{
  echo "=== cfg provar em $(date '+%Y-%m-%d %H:%M:%S') host=$HOST ==="
  if [ "${PRONTO:-0}" = "1" ] && [ -x "$EXE" ]; then
    echo "=== blood check ==="
    echo "pre-compilado"
    echo "=== blood build --release ==="
    echo "pre-compilado"
  else
    echo "=== blood check ==="
    (cd "$BRIDGE" && "$BLOOD" check cfgprovar.main 2>&1) || { echo "FALHOU blood check"; exit 1; }
    echo "=== blood build --release ==="
    (cd "$BRIDGE" && compilar cfgprovar.main -o "$EXE") || { echo "FALHOU build"; exit 1; }
  fi
  TMP="$(mktemp -d "${TMPDIR:-/tmp}/ponte-cfg-prova.XXXXXX")" || exit 1
  chmod 700 "$TMP"
  if [ "$HOST" = "win" ]; then TMPARG="$(cygpath -m "$TMP")"; else TMPARG="$TMP"; fi
  status=0
  run_wave() {
    pids=""
    for p in "$@"; do
      "$PY" provas.py "$p" "$TMPARG" > "$TMP/parte$p.out" 2>&1 &
      pids="$pids $!"
    done
    for pid in $pids; do
      wait "$pid" || status=1
    done
  }
  # duas ondas moderadas: primeiro as provas mais pesadas (kills, corridas, fuzz), depois o resto
  run_wave 3 4 5
  run_wave 1 2 6 7
  for p in 1 2 3 4 5 6 7; do
    echo "=== PARTE $p ==="
    cat "$TMP/parte$p.out"
    grep -q "PARTE $p OK" "$TMP/parte$p.out" || status=1
  done
  if [ "$status" -eq 0 ]; then
    echo "=== TODAS AS PARTES OK ==="
  else
    echo "=== ALGUMA PARTE FALHOU ==="
  fi
  echo "=== FIM $(date '+%Y-%m-%d %H:%M:%S') status=$status ==="
  if [ -n "$TMP" ] && [ -d "$TMP" ]; then rm -rf "$TMP"; TMP=""; fi
  exit "$status"
} 2>&1 | tee "$OUT"
