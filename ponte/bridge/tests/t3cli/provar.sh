#!/bin/bash
# Prova unica do modulo t3cli (Blood 0.0.23): vetores de allowlist + CLI falso nativo.
# Saida literal em saida.txt; limpa a pasta temporaria ao final.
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
  EXE="$W/t3cli_prova.exe"
else
  if [ "$EH_LINUX" = "1" ] && [ -f "$BRIDGE/../env-linux.sh" ]; then
    ENV_SH="${ENV_SH:-$BRIDGE/../env-linux.sh}"
  else
    ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  fi
  PY="${PYTHON:-python3}"
  EXE="$W/t3cli_prova"
fi
OUT="$W/saida.txt"
WORK="$W/prova-run"
limpar() {
  if [ "$WIN" = "1" ]; then sleep 0.2; fi
  rm -rf "$WORK" 2>/dev/null || true
}
trap limpar EXIT

rm -rf "$WORK"
rm -f "$OUT"
mkdir -p "$WORK"
{
  echo "=== PROVA DO MODULO T3CLI (Blood 0.0.23) ==="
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
    "$BLOOD" check t3cli_prova.main || { echo "FALHOU check"; exit 1; }
    "$BLOOD" build --release t3cli_prova.main -o "$EXE" || { echo "FALHOU build"; exit 1; }
  fi
  echo "binario=$(ls -l "$EXE" | awk '{print $5}') bytes"
  echo ""
  echo "=== provas ==="
  TMPARG="$WORK"
  if [ "$WIN" = "1" ]; then TMPARG="$(cygpath -m "$WORK")"; fi
  "$PY" "$W/testes/provas.py" "$(cygpath -m "$EXE" 2>/dev/null || echo "$EXE")" "$TMPARG" 2>&1
  ST=$?
  echo ""
  echo "=== FIM $(date '+%Y-%m-%d %H:%M:%S') status=$ST ==="
  exit "$ST"
} 2>&1 | tee "$OUT"
exit ${PIPESTATUS[0]}
