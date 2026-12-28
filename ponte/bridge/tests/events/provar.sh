#!/bin/bash
# Prova unica do modulo events (Blood 0.0.23). Saida literal em saida.txt;
# limpa processos, bases de teste e portas ao final.
# Windows (Git Bash): t3iso-win.py, agente ACP falso nativo, Job Objects.
# macOS/Linux: mesmo contrato de t3iso (ramo POSIX), nao executado nesta maquina.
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
else
  if [ "$EH_LINUX" = "1" ] && [ -f "$BRIDGE/../env-linux.sh" ]; then
    ENV_SH="${ENV_SH:-$BRIDGE/../env-linux.sh}"
  else
    ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  fi
  PY="${PYTHON:-python3}"
fi
OUT="$W/saida.txt"
WORK="$W/prova-run"
SEM_T3="${SEM_T3:-0}"
if [ "$WIN" = "1" ]; then
  T3ISO="${T3ISO:-$(cygpath -m "$BRIDGE/../t3iso-win.py")}"
  T3APP="$(cygpath -m "$LOCALAPPDATA")/Programs/t3code"
  BIN="$W/events_prova.exe"
  MCP_CLI_RUNNER_PATH="$W/../mcp/cli_runner.exe"
elif [ "$EH_LINUX" = "1" ]; then
  T3ISO="${T3ISO:-$BRIDGE/../t3iso-win.py}"
  T3APP="${T3CODE_APP_DIR:-/opt/t3code}"
  BIN="$W/events_prova"
else
  T3ISO="${T3ISO:-$BRIDGE/../t3iso-win.py}"
  T3APP="${T3CODE_APP_DIR:-/Applications/T3 Code (Nightly).app/Contents}"
  BIN="$W/events_prova"
fi
PA=""; PB=""; PC=""; PD=""; PE=""; PF=""; PG=""; PH=""; SAMPLER=""

if [ "$WIN" = "1" ]; then
  export MCP_CLI_RUNNER="$MCP_CLI_RUNNER_PATH"
fi

limpar() {
  for p in "$PA" "$PB" "$PC" "$PD" "$PE" "$PF" "$PG" "$PH"; do
    [ -n "${p:-}" ] && kill "$p" 2>/dev/null || true
  done
  if [ -n "${SAMPLER:-}" ]; then kill "$SAMPLER" 2>/dev/null || true; fi
  if [ -d "$WORK" ]; then
    for f in "$WORK"/*.t3pid "$WORK"/*/*.t3pid; do
      [ -f "$f" ] || continue
      pid=$(cat "$f" 2>/dev/null || true)
      if [ -n "${pid:-}" ]; then
        if [ "$WIN" = "1" ]; then
          "$PY" "$W/../token/matar_pid.py" "$pid" 2>/dev/null || true
        else
          kill -- -"$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
        fi
      fi
    done
  fi
  wait 2>/dev/null || true
  if [ "$WIN" = "1" ]; then sleep 0.4; rm -rf "$WORK" 2>/dev/null || true; else rm -rf "$WORK"; fi
}
trap limpar EXIT

rm -rf "$WORK"
rm -f "$OUT"
mkdir -p "$WORK/secrets" "$WORK/logs"
chmod 700 "$WORK" "$WORK/secrets"

exec >"$OUT" 2>&1

echo "=== PROVA DO MODULO EVENTS (Blood 0.0.23; T3 isolado so na parte B) ==="
echo "data=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
echo "diretorio=pasta_do_script"
echo "portas: B(T3) 49350; D 49430-49436; F 49440-49443; E 49450; G 49470-49471; C 49480; H 49460-49467"
if [ "$WIN" = "1" ]; then echo "plataforma=Windows (Git Bash; t3iso-win.py; TerminateProcess por PID; Job Objects)"; elif [ "$EH_LINUX" = "1" ]; then echo "plataforma=Linux (ramo POSIX; nao executado nesta maquina)"; else echo "plataforma=macOS (ramo POSIX; nao executado nesta maquina)"; fi
if [ -z "$T3APP" ]; then echo "ABORTADO: nao achei o aplicativo do T3"; exit 1; fi

echo ""
echo "=== compilacao (--release) ==="
if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
BLOOD="${BLOOD:-blood}"
if [ "${PRONTO:-0}" = "1" ] && [ -x "$BIN" ]; then
  echo "pre-compilado"
else
  cd "$BRIDGE" || exit 1
  # A mensagem do compilador traz o caminho da maquina: so aparece se falhar.
  { "$BLOOD" pkg lock && "$BLOOD" check lib/events tests/events && "$BLOOD" build --release events_prova.main -o "$BIN"; } > "$WORK/logs/build.txt" 2>&1 || { cat "$WORK/logs/build.txt"; echo "ABORTADO: falha de compilacao"; exit 1; }
  if [ "$WIN" = "1" ] && [ ! -f "$MCP_CLI_RUNNER_PATH" ]; then
    "$BLOOD" build --release cli_runner.main -o "$MCP_CLI_RUNNER_PATH" || { echo "ABORTADO: falha ao compilar cli_runner"; exit 1; }
  fi
fi
echo "binario=$(ls -l "$BIN" | awk '{print $5}') bytes"

echo ""
echo "=== amostrador de ps (argumentos de processo) ==="
if [ "$WIN" = "1" ]; then
  echo "(Windows: sem amostrador continuo de ps; a varredura final usa CIM em scan.py)"
  : > "$WORK/ps.log"
else
  ( while :; do ps -axo pid=,args= >> "$WORK/ps.log" 2>/dev/null; sleep 0.15; done ) &
  SAMPLER=$!
fi

echo ""
echo "=== parte E sozinha (mede CPU/tempo em repouso) ==="
"$PY" "$W/testes/parte_e.py" --work "$WORK" --secrets "$WORK/secrets" --port-base 49450 > "$WORK/out-E.txt" 2>&1
RE=$?

echo ""
echo "=== partes A, B, C, D, F, G, H em paralelo ==="
"$PY" "$W/testes/parte_a.py" --work "$WORK" > "$WORK/out-A.txt" 2>&1 &
PA=$!
if [ "$SEM_T3" = "1" ]; then
  echo "PARTE B PULADA: SEM_T3=1 (sem T3 isolado neste ambiente)" > "$WORK/out-B.txt"
else
  "$PY" "$W/testes/parte_b.py" --work "$WORK" --t3iso "$T3ISO" --t3-app "$T3APP" --port 49350 --secrets "$WORK/secrets" > "$WORK/out-B.txt" 2>&1 &
  PB=$!
fi
"$PY" "$W/testes/parte_c.py" --work "$WORK" --secrets "$WORK/secrets" --port-base 49480 > "$WORK/out-C.txt" 2>&1 &
PC=$!
"$PY" "$W/testes/parte_d.py" --work "$WORK" --secrets "$WORK/secrets" --port-base 49430 > "$WORK/out-D.txt" 2>&1 &
PD=$!
"$PY" "$W/testes/parte_f.py" --work "$WORK" --secrets "$WORK/secrets" --port-base 49440 > "$WORK/out-F.txt" 2>&1 &
PF=$!
"$PY" "$W/testes/parte_g.py" --work "$WORK" --secrets "$WORK/secrets" --port-base 49470 > "$WORK/out-G.txt" 2>&1 &
PG=$!
"$PY" "$W/testes/parte_h.py" --work "$WORK" --secrets "$WORK/secrets" --port-base 49460 > "$WORK/out-H.txt" 2>&1 &
PH=$!

wait "$PA"; RA=$?
if [ -n "$PB" ]; then wait "$PB"; RB=$?; else RB=0; fi
wait "$PC"; RC=$?
wait "$PD"; RD=$?
wait "$PF"; RF=$?
wait "$PG"; RG=$?
wait "$PH"; RH=$?

if [ -n "${SAMPLER:-}" ]; then
  kill "$SAMPLER" 2>/dev/null || true
  wait "$SAMPLER" 2>/dev/null || true
  SAMPLER=""
fi

for par in A B C D E F G H; do
  var="R$par"; rc=${!var}
  echo ""
  echo "================ PARTE $par ================"
  cat "$WORK/out-$par.txt"
  echo "PARTE_${par}_RC=$rc"
done

echo ""
echo "================ VARREDURA ================"
"$PY" "$W/testes/scan.py" --work "$WORK" --saida "$OUT" --pslog "$WORK/ps.log" --source-root "$W" --lib-root "$W/../../lib/events" > "$WORK/out-SCAN.txt" 2>&1
SCAN_RC=$?
cat "$WORK/out-SCAN.txt"
echo "SCAN_RC=$SCAN_RC"

echo ""
echo "=== encerramento ==="
if [ "$WIN" = "1" ]; then
  "$PY" "$W/../token/processos_win.py" --work "$WORK" --t3iso "$T3ISO" --prova "$BIN" > "$WORK/procs.txt"
  cat "$WORK/procs.txt"
  VIVOS=$(sed -n 's/^processos_com_caminho_de_trabalho=//p' "$WORK/procs.txt")
  T3_VIVOS=$(sed -n 's/^processos_t3iso=//p' "$WORK/procs.txt")
  PROVA_VIVOS=$(sed -n 's/^processos_prova=//p' "$WORK/procs.txt")
  "$PY" "$W/../token/checar_portas.py" 49350 49430 49431 49432 49433 49434 49435 49436 49440 49441 49442 49443 49450 49460 49461 49462 49463 49464 49465 49466 49467 49470 49471 49480 > "$WORK/portas.txt"
  cat "$WORK/portas.txt"
  OCUPADAS=$(sed -n 's/^portas_ocupadas=//p' "$WORK/portas.txt")
else
  VIVOS=$(ps -axo pid=,args= | grep -F "$WORK" | grep -v grep | wc -l | tr -d ' ')
  echo "processos_com_caminho_de_trabalho=$VIVOS"
  T3_VIVOS=$(ps -axo args= | grep -F "$T3ISO" | grep -v grep | wc -l | tr -d ' ')
  echo "processos_t3iso=$T3_VIVOS"
  PROVA_VIVOS=$(ps -axo args= | grep -F "$BIN " | grep -v grep | wc -l | tr -d ' ')
  echo "processos_prova=$PROVA_VIVOS"
  OCUPADAS=0
  for port in 49350 49430 49431 49432 49433 49434 49435 49436 49440 49441 49442 49443 49450 49460 49461 49462 49463 49464 49465 49466 49467 49470 49471 49480; do
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then echo "PORTA $port OCUPADA"; OCUPADAS=$((OCUPADAS + 1)); else echo "PORTA $port livre"; fi
  done
  echo "portas_ocupadas=$OCUPADAS"
fi

if [ "$WIN" = "1" ]; then sleep 0.3; fi
rm -rf "$WORK"
if [ -d "$WORK" ]; then echo "AVISO: nao foi possivel apagar $WORK"; else echo "tokens_e_base_de_teste_apagados=sim"; fi

FALHAS=$(grep -a -c -E "CHECK FALHOU|SCAN resultado=FALHOU|SCAN_FONTE.*FALHOU|blood trap" "$OUT" 2>/dev/null || true)
PARTES_FALHA=0
for rc in "$RA" "$RB" "$RC" "$RD" "$RE" "$RF" "$RG" "$RH" "$SCAN_RC"; do
  [ "$rc" = "0" ] || PARTES_FALHA=$((PARTES_FALHA + 1))
done
echo "resumo: partes_com_falha=$PARTES_FALHA linhas_falha=$FALHAS processos_rem=$VIVOS t3_rem=$T3_VIVOS prova_rem=$PROVA_VIVOS portas_ocupadas=$OCUPADAS"
if [ "$PARTES_FALHA" = "0" ] && [ "$FALHAS" = "0" ] && [ "$T3_VIVOS" = "0" ] && [ "$PROVA_VIVOS" = "0" ] && [ "$OCUPADAS" = "0" ] && [ "$VIVOS" = "0" ]; then
  echo "RESULTADO GERAL: TODOS OS CHECKS PASSARAM"
  exit 0
else
  echo "RESULTADO GERAL: HA FALHAS"
  exit 1
fi
