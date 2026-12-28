#!/bin/bash
# Prova única da integração (Blood 0.0.23) em macOS, Linux e Windows (Git Bash).
# Partes independentes em paralelo; saída literal em saida.txt; limpa processos (por PID),
# bases de teste e portas ao final.
# - macOS/Linux: ramo POSIX (t3iso.sh, env.sh, kill -9 por grupo, modos 0600/0700).
# - Windows (Git Bash): t3iso-win.py, env-win.sh, app_teste.exe/ponte.exe, cli_runner.exe
#   para a CLI T3 isolada, TerminateProcess por PID, DACL no lugar de modos.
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
  BRIDGE_W=$(cd "$W/../.." && pwd -W)
else
  W=$(cd "$(dirname "$0")" && pwd)
  BRIDGE_W=""
fi
BRIDGE=$(cd "$W/../.." && pwd)
if [ "$WIN" = "1" ]; then
  ENV_SH="${ENV_SH:-$BRIDGE/../env-win.sh}"
  PY="${PYTHON:-python}"
  T3ISO="${T3ISO:-$(cygpath -m "$BRIDGE/../t3iso-win.py")}"
  T3APP="${T3APP:-$(cygpath -m "$LOCALAPPDATA")/Programs/t3code}"
  BIN="$W/app_teste.exe"
  PROD="$BRIDGE_W/app/ponte.exe"
  RUNNER="$BRIDGE_W/tests/token/cli_runner.exe"
  MCP_RUNNER="${MCP_RUNNER:-$BRIDGE_W/tests/mcp/cli_runner.exe}"
else
  if [ "$EH_LINUX" = "1" ] && [ -f "$BRIDGE/../env-linux.sh" ]; then
    ENV_SH="${ENV_SH:-$BRIDGE/../env-linux.sh}"
  else
    ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  fi
  PY="${PYTHON:-python3}"
  if [ "$EH_LINUX" = "1" ]; then
    T3ISO="${T3ISO:-$BRIDGE/../t3iso-win.py}"
    T3APP="${T3APP:-${T3CODE_APP_DIR:-/opt/t3code}}"
  else
    T3ISO="${T3ISO:-$BRIDGE/../t3iso.sh}"
    T3APP="${T3APP:-${T3CODE_APP_DIR:-/Applications/T3 Code (Nightly).app/Contents}}"
  fi
  BIN="$W/app_teste"
  PROD="$BRIDGE/app/ponte"
  RUNNER=""
  MCP_RUNNER=""
fi
if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
BLOOD="${BLOOD:-blood}"
OUT="$W/saida.txt"
WORK="$W/prova-run"
APROVAR="$BRIDGE/tests/token/aprovar.py"
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
if [ "$WIN" = "1" ]; then
  export TOKEN_CLI_RUNNER="$RUNNER"
  export MCP_CLI_RUNNER="$MCP_RUNNER"
  export BASH_EXE="$(cygpath -m "$(command -v bash)")"
  export GIT_BIN="$(dirname "$BASH_EXE")"
  export GIT_USR_BIN="$(dirname "$(dirname "$BASH_EXE")")/usr/bin"
fi
PA=""; PB=""; PC=""; PC2=""; PD=""; PE=""; PF=""; PG=""; PH=""; PI=""

# Mensagem do compilador traz caminho pessoal: so aparece quando a compilacao falha.
compilar() {
  local saida rc
  if saida="$("$BLOOD" build --release "$@" 2>&1)"; then
    echo "ok: compilado $1"
  else
    rc=$?; echo "$saida"; return $rc
  fi
}

limpar() {
  for p in "$PA" "$PB" "$PC" "$PC2" "$PD" "$PE" "$PF" "$PG" "$PH" "$PI"; do
    [ -n "${p:-}" ] && kill "$p" 2>/dev/null || true
  done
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
mkdir -p "$WORK/logs"
chmod 700 "$WORK" 2>/dev/null || true

exec >"$OUT" 2>&1

echo "=== PROVA DA BASE DE INTEGRACAO (Blood 0.0.23, T3 isolado) ==="
echo "data=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
echo "diretorio=pasta_do_script"
echo "portas: T3 isolado 49210-49214, 49217, 49218; falsos 49220-49231; auxiliar 49290"
if [ "$WIN" = "1" ]; then
  echo "plataforma=Windows (Git Bash; t3iso-win.py; TerminateProcess por PID; DACL)"
elif [ "$EH_LINUX" = "1" ]; then
  echo "plataforma=Linux (ramo POSIX)"
else
  echo "plataforma=macOS"
fi

echo ""
echo "=== compilacao (--release) ==="
if [ "${PRONTO:-0}" = "1" ] && [ -x "$BIN" ] && [ -x "$PROD" ] && { [ "$WIN" != "1" ] || { [ -x "$RUNNER" ] && [ -x "$MCP_RUNNER" ]; }; }; then
  LOCK_RC=0; CHECK_RC=0; BUILD_RC=0; PROD_RC=0; RUNNER_RC=0; MCP_RUNNER_RC=0
  echo "pkg_lock_rc=0 (pre-compilado)"
  echo "blood_check_rc=0 (pre-compilado)"
  echo "blood_build_rc=0 (pre-compilado)"
  echo "prod_build_rc=0 (pre-compilado)"
else
  cd "$BRIDGE" || exit 1
  "$BLOOD" pkg lock
  LOCK_RC=$?
  echo "pkg_lock_rc=$LOCK_RC"
  "$BLOOD" check
  CHECK_RC=$?
  echo "blood_check_rc=$CHECK_RC"
  compilar appteste.main -o "$BIN"
  BUILD_RC=$?
  echo "blood_build_rc=$BUILD_RC"
  compilar app.main -o "$PROD"
  PROD_RC=$?
  echo "prod_build_rc=$PROD_RC"
  if [ "$WIN" = "1" ]; then
    compilar cli_runner.main -o "$RUNNER"
    RUNNER_RC=$?
    echo "runner_build_rc=$RUNNER_RC"
    if [ ! -x "$MCP_RUNNER" ]; then
      compilar cli_runner.main -o "$MCP_RUNNER"
      MCP_RUNNER_RC=$?
      echo "mcp_runner_build_rc=$MCP_RUNNER_RC"
    fi
  fi
fi
if [ "$LOCK_RC" != "0" ] || [ "$CHECK_RC" != "0" ] || [ "$BUILD_RC" != "0" ] || [ "$PROD_RC" != "0" ] || [ "${RUNNER_RC:-0}" != "0" ] || [ "${MCP_RUNNER_RC:-0}" != "0" ]; then
  echo "ABORTADO: falha de compilacao"
  exit 1
fi
echo "binario=$(ls -l "$BIN" | awk '{print $5}') bytes"

echo ""
echo "=== producao: opcoes de falha/pausa ausentes ==="
if command -v strings >/dev/null 2>&1; then
  PROIB=$(strings "$PROD" | grep -E -e '--save-fault' -e '--pause' -e '--marker' -e 'save-fault' -e '--report-ms' -e '--cleanup-ms' -e '--reconcile-ms' -e '--retry-ms' -e '--alert-ms' -e '--tick-ms' -e '--request-ttl-ms' -e '--recover-ms' -e '--gate-claim-ms' -e '--gate-send-ms' -e '--gate-marker' | wc -l | tr -d ' ')
else
  PROIB=$(LC_ALL=C grep -a -o -E -e '--save-fault' -e '--pause' -e '--marker' -e 'save-fault' -e '--report-ms' -e '--cleanup-ms' -e '--reconcile-ms' -e '--retry-ms' -e '--alert-ms' -e '--tick-ms' -e '--request-ttl-ms' -e '--recover-ms' -e '--gate-claim-ms' -e '--gate-send-ms' -e '--gate-marker' "$PROD" | wc -l | tr -d ' ')
fi
echo "prod_strings_proibidas=$PROIB"
NAO_EXISTE="/tmp/ponte-nao-existe"
if [ "$WIN" = "1" ]; then NAO_EXISTE="C:/ponte-nao-existe"; fi
"$PROD" start "$NAO_EXISTE" --save-fault not-written > "$WORK/prod1.txt" 2>&1; PR1=$?
grep -q "kind=usage" "$WORK/prod1.txt" && ! grep -q "nao-existe" "$WORK/prod1.txt"; RJ1=$?
"$PROD" start "$NAO_EXISTE" --pause before-issue > "$WORK/prod2.txt" 2>&1; PR2=$?
grep -q "kind=usage" "$WORK/prod2.txt" && ! grep -q "nao-existe" "$WORK/prod2.txt"; RJ2=$?
echo "prod_rejeita_save_fault=$([ "$PR1" != "0" ] && [ "$RJ1" = "0" ] && echo sim || echo nao) prod_rejeita_pause=$([ "$PR2" != "0" ] && [ "$RJ2" = "0" ] && echo sim || echo nao)"
if [ "$PROIB" != "0" ] || [ "$PR1" = "0" ] || [ "$RJ1" != "0" ] || [ "$PR2" = "0" ] || [ "$RJ2" != "0" ]; then
  echo "PROD_FALHOU"
  exit 1
fi
echo "PROD_OK"

echo ""
echo "=== partes em paralelo ==="
"$PY" "$W/parte_a.py" --base "$BIN" --work "$WORK" > "$WORK/out-a.txt" 2>&1 &
PA=$!
"$PY" "$W/parte_b.py" --base "$BIN" --work "$WORK" --t3iso "$T3ISO" --aprovar "$APROVAR" --port 49210 > "$WORK/out-b.txt" 2>&1 &
PB=$!
"$PY" "$W/parte_c.py" --base "$BIN" --work "$WORK" --t3iso "$T3ISO" --aprovar "$APROVAR" --port 49211 --token operate > "$WORK/out-c-op.txt" 2>&1 &
PC=$!
"$PY" "$W/parte_c.py" --base "$BIN" --work "$WORK" --t3iso "$T3ISO" --aprovar "$APROVAR" --port 49214 --token mcp > "$WORK/out-c-mcp.txt" 2>&1 &
PC2=$!
"$PY" "$W/parte_d.py" --base "$BIN" --work "$WORK" --t3iso "$T3ISO" --aprovar "$APROVAR" --port 49212 > "$WORK/out-d.txt" 2>&1 &
PD=$!
"$PY" "$W/parte_e.py" --base "$BIN" --work "$WORK" --t3iso "$T3ISO" --port 49213 > "$WORK/out-e.txt" 2>&1 &
PE=$!
"$PY" "$W/parte_f.py" --base "$BIN" --work "$WORK" > "$WORK/out-f.txt" 2>&1 &
PF=$!
"$PY" "$W/parte_g.py" --base "$BIN" --work "$WORK" --t3iso "$T3ISO" --port 49217 > "$WORK/out-g.txt" 2>&1 &
PG=$!
"$PY" "$W/parte_h.py" --base "$BIN" --work "$WORK" --t3iso "$T3ISO" --t3-app "$T3APP" --port 49218 --port-base 49220 > "$WORK/out-h.txt" 2>&1 &
PH=$!
"$PY" "$W/parte_i.py" --base "$BIN" --work "$WORK" --t3iso "$T3ISO" --t3-app "$T3APP" --prod "$PROD" --port 49219 --hook-port 49232 --inbox-port 49233 > "$WORK/out-i.txt" 2>&1 &
PI=$!

wait "$PA"; RA=$?
wait "$PB"; RB=$?
wait "$PC"; RCOP=$?
wait "$PC2"; RCMCP=$?
wait "$PD"; RD=$?
wait "$PE"; RE=$?
wait "$PF"; RF=$?
wait "$PG"; RG=$?
wait "$PH"; RH=$?
wait "$PI"; RI=$?

echo ""
echo "================ PARTE A: partida, erros e trava ================"
cat "$WORK/out-a.txt"
echo "PARTE_A_RC=$RA"

echo ""
echo "================ PARTE B: renovacao real, reinicio e token expirado ================"
cat "$WORK/out-b.txt"
echo "PARTE_B_RC=$RB"

echo ""
echo "================ PARTE C (operacao): kill -9 em cada etapa (10x) ================"
cat "$WORK/out-c-op.txt"
echo "PARTE_C_OPERATE_RC=$RCOP"

echo ""
echo "================ PARTE C (mcp): kill -9 em cada etapa (10x) ================"
cat "$WORK/out-c-mcp.txt"
echo "PARTE_C_MCP_RC=$RCMCP"

echo ""
echo "================ PARTE D: falha injetada no salvar (3 casos) ================"
cat "$WORK/out-d.txt"
echo "PARTE_D_RC=$RD"

echo ""
echo "================ PARTE E: orfas ================"
cat "$WORK/out-e.txt"
echo "PARTE_E_RC=$RE"

echo ""
echo "================ PARTE F: varredura de saidas e logs ================"
cat "$WORK/out-f.txt"
echo "PARTE_F_RC=$RF"

echo ""
echo "================ PARTE G: kill -9 em instantes aleatorios ================"
cat "$WORK/out-g.txt"
echo "PARTE_G_RC=$RG"

echo ""
echo "================ PARTE H: observe e report ================"
cat "$WORK/out-h.txt"
echo "PARTE_H_RC=$RH"

echo ""
echo "================ PARTE I: daemon run (T3 real, webhooks, command_folder, quedas) ================"
cat "$WORK/out-i.txt"
echo "PARTE_I_RC=$RI"

echo ""
echo "================ VARREDURA FINAL DE SEGREDOS ================"
"$PY" "$W/scan.py" --work "$WORK" --out "$OUT"
SCAN_RC=$?
echo "SCAN_RC=$SCAN_RC"

echo ""
echo "=== encerramento ==="
if [ "$WIN" = "1" ]; then
  "$PY" "$W/../token/processos_win.py" --work "$WORK" --t3iso "$T3ISO" --prova "$BIN" > "$WORK/procs-raw.txt"
  sed 's/^processos_prova=/processos_base=/' "$WORK/procs-raw.txt" > "$WORK/procs.txt"
  cat "$WORK/procs.txt"
  VIVOS=$(sed -n 's/^processos_com_caminho_de_trabalho=//p' "$WORK/procs.txt")
  T3_VIVOS=$(sed -n 's/^processos_t3iso=//p' "$WORK/procs.txt")
  BASE_VIVOS=$(sed -n 's/^processos_base=//p' "$WORK/procs.txt")
else
  VIVOS=$(ps -axo pid=,args= | grep -F "$WORK" | grep -v grep | wc -l | tr -d ' ')
  echo "processos_com_caminho_de_trabalho=$VIVOS"
  T3_VIVOS=$(ps -axo args= | grep -F "$T3ISO" | grep -v grep | wc -l | tr -d ' ')
  echo "processos_t3iso=$T3_VIVOS"
  BASE_VIVOS=$(ps -axo args= | grep -F "$W/app_teste " | grep -v grep | wc -l | tr -d ' ')
  echo "processos_base=$BASE_VIVOS"
fi
OCUPADAS=0
if [ "$WIN" = "1" ]; then
  "$PY" "$W/../token/checar_portas.py" 49210 49211 49212 49213 49214 49217 49218 49219 49220 49221 49222 49223 49224 49225 49226 49227 49228 49229 49230 49231 49232 49233 49290 > "$WORK/portas.txt"
  cat "$WORK/portas.txt"
  OCUPADAS=$(sed -n 's/^portas_ocupadas=//p' "$WORK/portas.txt")
else
  for port in 49210 49211 49212 49213 49214 49217 49218 49219 49220 49221 49222 49223 49224 49225 49226 49227 49228 49229 49230 49231 49232 49233 49290; do
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
      echo "PORTA $port OCUPADA"
      OCUPADAS=$((OCUPADAS + 1))
    else
      echo "PORTA $port livre"
    fi
  done
  echo "portas_ocupadas=$OCUPADAS"
fi

if [ "$WIN" = "1" ]; then sleep 0.3; fi
rm -rf "$WORK"
if [ -d "$WORK" ]; then
  echo "AVISO: nao foi possivel apagar $WORK"
else
  echo "bases_de_teste_apagadas=sim"
fi

FALHAS=$(grep -c -E "CHECK FALHOU|PARTE [A-H](-[a-z]+)? FALHOU|resultado=FALHOU|^ERRO |PROD_FALHOU|blood trap" "$OUT" 2>/dev/null || true)
PARTES_FALHA=0
for rc in "$RA" "$RB" "$RCOP" "$RCMCP" "$RD" "$RE" "$RF" "$RG" "$RH" "$RI" "$SCAN_RC"; do
  [ "$rc" = "0" ] || PARTES_FALHA=$((PARTES_FALHA + 1))
done
echo "resumo: partes_com_falha=$PARTES_FALHA linhas_falha=$FALHAS processos_rem=$VIVOS t3_rem=$T3_VIVOS base_rem=$BASE_VIVOS portas_ocupadas=$OCUPADAS"
if [ "$PARTES_FALHA" = "0" ] && [ "$T3_VIVOS" = "0" ] && [ "$BASE_VIVOS" = "0" ] && [ "$OCUPADAS" = "0" ] && [ "$VIVOS" = "0" ]; then
  echo "RESULTADO GERAL: TODOS OS CHECKS PASSARAM"
  exit 0
else
  echo "RESULTADO GERAL: HA FALHAS"
  exit 1
fi
