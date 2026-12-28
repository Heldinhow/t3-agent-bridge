#!/bin/bash
# Prova unica do modulo outbox/http_out (Blood 0.0.23). Saida literal em saida.txt.
# Servidores HTTP locais em 127.0.0.1; limpa trabalho e processos ao final.
# Uso: ./provar.sh   (PRONTO=1 reaproveita outbox_prova/fake_curl ja compilados)
set -u
SIS=$(uname -s)
case "$SIS" in
  MINGW*|MSYS*|CYGWIN*) WIN=1 ;;
  *) WIN=0 ;;
esac
if [ "$WIN" = "1" ]; then
  W=$(cd "$(dirname "$0")" && pwd -W)
  BRIDGE=$(cd "$W/../.." && pwd)
  ENV_SH="${ENV_SH:-$BRIDGE/../env-win.sh}"
  PY="${PYTHON:-python}"
  EXT=".exe"
else
  W=$(cd "$(dirname "$0")" && pwd)
  BRIDGE=$(cd "$W/../.." && pwd)
  if [ -f "$BRIDGE/../env-linux.sh" ] && [ "$SIS" = "Linux" ]; then
    ENV_SH="${ENV_SH:-$BRIDGE/../env-linux.sh}"
  else
    ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  fi
  PY="${PYTHON:-python3}"
  EXT=""
fi
if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
BLOOD="${BLOOD:-blood}"
OUT="$W/saida.txt"
WORK="$W/prova-run"
BIN="$W/outbox_prova$EXT"
FAKE="$W/fake_curl$EXT"
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8

compilar() {
  local saida rc
  if saida="$("$BLOOD" build --release "$@" 2>&1)"; then
    echo "ok: compilado $1"
  else
    rc=$?; echo "$saida"; return $rc
  fi
}

cleanup() {
  if [ -d "$WORK" ]; then
    chmod -R u+rwx "$WORK" 2>/dev/null || true
    rm -rf "$WORK" 2>/dev/null || true
  fi
}
trap cleanup EXIT

rm -rf "$WORK"
rm -f "$OUT"
mkdir -p "$WORK/secrets"
chmod 700 "$WORK" "$WORK/secrets" 2>/dev/null || true

exec >"$OUT" 2>&1

echo "=== PROVA DO MODULO OUTBOX + HTTP_OUT (Blood 0.0.23) ==="
echo "data=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
echo "diretorio=pasta_do_script"
if [ "$WIN" = "1" ]; then
  echo "plataforma=Windows (Git Bash; servidores locais em 127.0.0.1)"
else
  echo "plataforma=Unix (servidores locais em 127.0.0.1)"
fi

echo ""
echo "=== compilacao (--release) ==="
if [ "${PRONTO:-0}" = "1" ] && [ -x "$BIN" ] && [ -x "$FAKE" ]; then
  echo "pre-compilado"
else
  cd "$BRIDGE" || exit 1
  "$BLOOD" pkg lock > "$WORK/pkg.log" 2>&1 || { cat "$WORK/pkg.log"; echo "ABORTADO: pkg lock"; exit 1; }
  echo "ok: pkg lock"
  compilar outbox_prova.main -o "$BIN" || { echo "ABORTADO: build outbox_prova"; exit 1; }
  compilar fake_curl.main -o "$FAKE" || { echo "ABORTADO: build fake_curl"; exit 1; }
fi
echo "binario=$(ls -l "$BIN" | awk '{print $5}') bytes"

echo ""
echo "=== provas ==="
"$PY" "$W/provas.py" --work "$WORK"
RC=$?

echo ""
echo "=== varredura ==="
"$PY" "$W/scan.py" --work "$WORK" --saida "$OUT" --source-root "$W" --lib1 "$W/../../lib/outbox" --lib2 "$W/../../lib/http_out"
SCAN_RC=$?
echo "SCAN_RC=$SCAN_RC"

echo ""
echo "=== encerramento ==="
cleanup
if [ -d "$WORK" ]; then
  echo "pasta_trabalho_removida=nao"
  REMOVIDA=0
else
  echo "pasta_trabalho_removida=sim"
  REMOVIDA=1
fi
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
