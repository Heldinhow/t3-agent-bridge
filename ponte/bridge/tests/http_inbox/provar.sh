#!/bin/bash
# Prova unica do modulo http_inbox (Blood 0.0.23). Saida literal em saida.txt.
set -u
SIS=$(uname -s)
case "$SIS" in
  MINGW*|MSYS*|CYGWIN*) WIN=1 ;;
  *) WIN=0 ;;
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
  BIN="$W/http_inbox_prova.exe"
  KILL_PY="$BRIDGE/tests/token/matar_pid.py"
else
  if [ -f "$BRIDGE/../env-linux.sh" ] && [ "$SIS" = "Linux" ]; then
    ENV_SH="${ENV_SH:-$BRIDGE/../env-linux.sh}"
  else
    ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  fi
  PY="${PYTHON:-python3}"
  BIN="$W/http_inbox_prova"
  KILL_PY="$BRIDGE/tests/token/matar_pid.py"
fi
if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
BLOOD="${BLOOD:-blood}"
OUT="$W/saida.txt"
WORK="$W/prova-run"
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
cleanup() {
  if [ -d "$WORK" ]; then
    for f in $(find "$WORK" -name '*.pid' -type f 2>/dev/null); do
      pid=$(cat "$f" 2>/dev/null || true)
      if [ -n "${pid:-}" ]; then
        if [ "$WIN" = "1" ]; then "$PY" "$KILL_PY" "$pid" >/dev/null 2>&1 || true; else kill "$pid" 2>/dev/null || true; fi
      fi
    done
  fi
  if [ "$WIN" = "1" ]; then sleep 0.2; rm -rf "$WORK" 2>/dev/null || true; else rm -rf "$WORK"; fi
}
trap cleanup EXIT
rm -rf "$WORK"
rm -f "$OUT"
mkdir -p "$WORK/secrets" "$WORK/logs"
chmod 700 "$WORK" "$WORK/secrets" 2>/dev/null || true
exec >"$OUT" 2>&1
echo "=== PROVA DO MODULO HTTP_INBOX (Blood 0.0.23) ==="
echo "data=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
echo "diretorio=pasta_do_script"
if [ "$WIN" = "1" ]; then echo "plataforma=Windows (Git Bash; receiver simulado local em 127.0.0.1; T3 falso WebSocket local)"; else echo "plataforma=Unix (receiver simulado local em 127.0.0.1; T3 falso WebSocket local)"; fi
echo ""
echo "=== compilacao (--release) ==="
if [ "${PRONTO:-0}" = "1" ] && [ -x "$BIN" ]; then
  echo "pre-compilado"
else
  cd "$BRIDGE" || exit 1
  { "$BLOOD" pkg lock && "$BLOOD" check lib/http_inbox tests/http_inbox && "$BLOOD" build --release http_inbox_prova.main -o "$BIN"; } > "$WORK/logs/build.txt" 2>&1 || { cat "$WORK/logs/build.txt"; echo "ABORTADO: falha de compilacao"; exit 1; }
fi
echo "binario=$(ls -l "$BIN" | awk '{print $5}') bytes"
echo ""
echo "=== provas ==="
"$PY" "$W/http_inbox_prova.py" --bin "$BIN" --work "$WORK" --kill-py "$KILL_PY"
RC=$?
echo ""
echo "=== varredura ==="
"$PY" "$W/testes/scan.py" --work "$WORK" --saida "$OUT" --source-root "$W" --lib-root "$BRIDGE/lib/http_inbox" --source-root2 "$BRIDGE/lib/http_out"
SCAN_RC=$?
echo "SCAN_RC=$SCAN_RC"
echo ""
echo "=== encerramento ==="
cleanup
if [ -d "$WORK" ]; then echo "pasta_trabalho_removida=nao"; REMOVIDA=0; else echo "pasta_trabalho_removida=sim"; REMOVIDA=1; fi
OKS=$(grep -a -c '^CHECK OK' "$OUT" 2>/dev/null || true)
FALHAS=$(grep -a -c 'CHECK FALHOU' "$OUT" 2>/dev/null || true)
OKS=${OKS:-0}; FALHAS=${FALHAS:-0}
echo "resumo: checks_ok=$OKS falhas=$FALHAS provas_rc=$RC scan_rc=$SCAN_RC"
if [ "$RC" = "0" ] && [ "$SCAN_RC" = "0" ] && [ "$REMOVIDA" = "1" ] && [ "$FALHAS" = "0" ]; then
  echo "RESULTADO GERAL: TODOS OS CHECKS PASSARAM"
  exit 0
else
  echo "RESULTADO GERAL: HA FALHAS"
  exit 1
fi
