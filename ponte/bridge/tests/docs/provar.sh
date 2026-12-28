#!/bin/bash
# Prova da documentacao: blocos JSON no parser real, links/ancoras, paridade EN/PT,
# regra do nome antigo e exemplos curl/PowerShell contra ponte temporaria com T3 falso.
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
  PY="${PYTHON:-python}"
  EXT=".exe"
else
  BRIDGE_W="$BRIDGE"
  PY="${PYTHON:-python3}"
  EXT=""
fi
OUT="$ROOT/saida.txt"
WORK="$ROOT/prova-run"
cleanup() {
  if [ -d "$WORK" ]; then
    for f in $(find "$WORK" -name 'daemon.pid' -type f 2>/dev/null); do
      pid=$(cat "$f" 2>/dev/null || true)
      if [ -n "${pid:-}" ]; then
        if [ "$HOST" = "win" ]; then "$PY" "$BRIDGE/tests/token/matar_pid.py" "$pid" >/dev/null 2>&1 || true; else kill "$pid" 2>/dev/null || true; fi
      fi
    done
    if [ "$HOST" = "win" ]; then sleep 0.2; rm -rf "$WORK" 2>/dev/null || true; else rm -rf "$WORK"; fi
  fi
}
trap cleanup EXIT
rm -rf "$WORK"
rm -f "$OUT"
mkdir -p "$WORK"
exec >"$OUT" 2>&1
echo "=== PROVA DA DOCUMENTACAO ==="
echo "data=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
CFG="$BRIDGE/tests/cfg/cfgprovar$EXT"
PROTO="$BRIDGE/tests/protocol/protocol_prova$EXT"
API="$BRIDGE/tests/http_api/http_api_prova$EXT"
APP="$BRIDGE/app/ponte$EXT"
if [ ! -x "$CFG" ] || [ ! -x "$PROTO" ] || [ ! -x "$API" ] || [ ! -x "$APP" ]; then
  echo "ABORTADO: binarios de prova ausentes (rode test.sh ou ci/build.sh)"
  echo "RESULTADO GERAL: HA FALHAS"
  exit 1
fi
if [ "$HOST" = "win" ]; then
  CFG_A="$(cygpath -m "$CFG")"; PROTO_A="$(cygpath -m "$PROTO")"
  API_A="$(cygpath -m "$API")"; APP_A="$(cygpath -m "$APP")"
  WORK_A="$(cygpath -m "$WORK")"
else
  CFG_A="$CFG"; PROTO_A="$PROTO"; API_A="$API"; APP_A="$APP"; WORK_A="$WORK"
fi
"$PY" "$ROOT/provas.py" --cfg "$CFG_A" --proto "$PROTO_A" --api "$API_A" --app "$APP_A" --work "$WORK_A"
RC=$?
echo "=== FIM status=$RC ==="
exit "$RC"
