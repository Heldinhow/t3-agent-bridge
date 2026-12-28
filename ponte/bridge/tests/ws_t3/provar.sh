#!/bin/bash
# Prova unica do modulo ws_t3 (Blood 0.0.23). Saida literal em saida.txt.
# Windows (Git Bash): T3 isolado por t3iso-win.py + agente ACP falso (mock_agent.py) via cli_runner.exe.
# macOS/Linux: mesmo contrato, nao executado nesta maquina.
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
  BIN="$W/ws_t3_prova.exe"
  T3ISO="${T3ISO:-$BRIDGE/../t3iso-win.py}"
else
  if [ "$EH_LINUX" = "1" ] && [ -f "$BRIDGE/../env-linux.sh" ]; then
    ENV_SH="${ENV_SH:-$BRIDGE/../env-linux.sh}"
  else
    ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  fi
  PY="${PYTHON:-python3}"
  BIN="$W/ws_t3_prova"
  T3ISO="${T3ISO:-$BRIDGE/../t3iso-win.py}"
fi
if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
BLOOD="${BLOOD:-blood}"
OUT="$W/saida.txt"
WORK="$W/prova-run"
SEM_T3="${SEM_T3:-0}"
CLI_RUNNER="$W/cli_runner.exe"
export T3ISO ENV_SH

cleanup() {
  if [ -d "$WORK" ]; then
    for f in $(find "$WORK" -name '*.pid' -type f 2>/dev/null); do
      pid=$(cat "$f" 2>/dev/null || true)
      if [ -n "${pid:-}" ]; then
        if [ "$WIN" = "1" ]; then
          "$PY" "$BRIDGE/tests/token/matar_pid.py" "$pid" >/dev/null 2>&1 || true
        else
          kill "$pid" 2>/dev/null || true
        fi
      fi
    done
  fi
  wait 2>/dev/null || true
  if [ "$WIN" = "1" ]; then sleep 0.3; rm -rf "$WORK" 2>/dev/null || true; else rm -rf "$WORK"; fi
}
trap cleanup EXIT

rm -rf "$WORK"
rm -f "$OUT"
mkdir -p "$WORK/logs"
exec >"$OUT" 2>&1

echo "=== PROVA DO MODULO WS_T3 (Blood 0.0.23) ==="
echo "data=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
echo "diretorio=pasta_do_script"
if [ "$WIN" = "1" ]; then echo "plataforma=Windows (Git Bash; t3iso-win.py; Job Objects)"; elif [ "$EH_LINUX" = "1" ]; then echo "plataforma=Linux (ramo POSIX; nao executado nesta maquina)"; else echo "plataforma=macOS (ramo POSIX; nao executado nesta maquina)"; fi

echo ""
echo "=== compilacao (--release) ==="
if [ "${PRONTO:-0}" = "1" ] && [ -x "$BIN" ] && { [ "$SEM_T3" = "1" ] || [ "$WIN" != "1" ] || [ -x "$CLI_RUNNER" ]; }; then
  echo "pre-compilado"
else
  cd "$BRIDGE" || exit 1
  {
    "$BLOOD" pkg lock &&
    "$BLOOD" check lib/ws_t3 tests/ws_t3 &&
    "$BLOOD" build --release ws_t3_prova.main -o "$BIN" &&
    { [ "$SEM_T3" = "1" ] || [ -x "$CLI_RUNNER" ] || "$BLOOD" build --release cli_runner.main -o "$CLI_RUNNER"; }
  } > "$WORK/logs/build.txt" 2>&1 || { cat "$WORK/logs/build.txt"; echo "ABORTADO: falha de compilacao"; exit 1; }
fi
echo "binario=$(ls -l "$BIN" | awk '{print $5}') bytes"

echo ""
echo "=== execucao ==="
if [ "$SEM_T3" = "1" ]; then
  "$PY" "$W/testes/prova_ws.py" --bin "$BIN" --work "$WORK" --sem-t3
else
  "$PY" "$W/testes/prova_ws.py" --bin "$BIN" --work "$WORK"
fi
PROVA_RC=$?
CHECKS=$(grep -c '^CHECK OK' "$OUT" 2>/dev/null || true)
FALHAS=$(grep -c 'CHECK FALHOU' "$OUT" 2>/dev/null || true)
echo "prova_rc=$PROVA_RC checks_ok=${CHECKS:-0} checks_falhou=${FALHAS:-0}"

echo ""
echo "=== varredura ==="
"$PY" "$W/testes/scan.py" --work "$WORK" --saida "$OUT" --source-root "$W" --source-root "$BRIDGE/lib/ws_t3"
SCAN_RC=$?

echo ""
echo "=== encerramento ==="
if [ "$WIN" = "1" ]; then
  "$PY" "$BRIDGE/tests/token/processos_win.py" --work "$WORK" --t3iso "$T3ISO" --prova "$BIN" > "$WORK/procs.txt" 2>/dev/null || true
  cat "$WORK/procs.txt" 2>/dev/null || true
fi
if [ -n "${T3ISO:-}" ] && [ -f "$T3ISO" ] && [ "$WIN" != "1" ]; then
  # POSIX: confere processos remanescentes pela pasta da prova.
  VIVOS=$(ps -axo pid=,args= | grep -F "$WORK" | grep -v grep | wc -l | tr -d ' ')
  echo "processos_com_caminho_de_trabalho=$VIVOS"
fi
cleanup
trap - EXIT
if [ -d "$WORK" ]; then echo "AVISO: nao foi possivel apagar a pasta temporaria"; else echo "pasta_de_trabalho_apagada=sim"; fi

echo ""
echo "=== resumo ==="
echo "ws_t3: rc=$PROVA_RC checks=${CHECKS:-0} falhas=${FALHAS:-0} scan_rc=$SCAN_RC"
if [ "$PROVA_RC" = "0" ] && [ "${FALHAS:-0}" = "0" ] && [ "$SCAN_RC" = "0" ] && grep -q '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$OUT"; then
  echo "RESULTADO GERAL: TODOS OS CHECKS PASSARAM"
  exit 0
else
  echo "RESULTADO GERAL: HA FALHAS"
  exit 1
fi
