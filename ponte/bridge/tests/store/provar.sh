#!/bin/bash
# Reproduz todas as provas do modulo store em macOS, Linux e Windows (Git Bash).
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
  EXE="$ROOT/teste.exe"
else
  ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  PY="${PYTHON:-python3}"
  EXE="$ROOT/teste"
fi
if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
BLOOD="${BLOOD:-blood}"
cd "$ROOT"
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
  echo "=== store provar em $(date '+%Y-%m-%d %H:%M:%S') host=$HOST ==="
  if [ "${PRONTO:-0}" = "1" ] && [ -x "$EXE" ]; then
    echo "=== PKG LOCK ==="
    echo "pre-compilado"
    echo "=== CHECK blood check ==="
    echo "pre-compilado"
    echo "=== BUILD blood --release ==="
    echo "pre-compilado"
  else
    echo "=== PKG LOCK ==="
    (cd "$BRIDGE" && "$BLOOD" pkg lock 2>&1) || { echo "PKG_LOCK_FALHOU"; exit 1; }
    echo "=== CHECK blood check ==="
    (cd "$BRIDGE" && "$BLOOD" check store.teste.main 2>&1) || { echo "CHECK_FALHOU"; exit 1; }
    echo "=== BUILD blood --release ==="
    (cd "$BRIDGE" && compilar store.teste.main -o "$EXE") || { echo "BUILD_FALHOU"; exit 1; }
  fi
  echo "=== INICIO $(date '+%Y-%m-%d %H:%M:%S') ==="
  "$PY" provas.py 2>&1
  ST=$?
  echo "=== FIM $(date '+%Y-%m-%d %H:%M:%S') exit=$ST ==="
  exit $ST
} 2>&1 | tee "$ROOT/saida.txt"
exit ${PIPESTATUS[0]}
