#!/bin/bash
# Prova única do módulo token (Blood 0.0.23) contra T3 isolado.
# Saída literal em saida.txt; partes paralelas; limpa tokens e processos ao final.
# Um unico conjunto para macOS, Linux e Windows, escolhendo por sistema:
# - macOS: caminho original (t3iso.sh, env.sh, ps/lsof).
# - Linux: mesmo ramo POSIX, launcher t3iso-win.py pelo contrato Linux (nao testado aqui).
# - Windows (Git Bash): t3iso-win.py, CLIs de prova nativas (cli_runner.exe), Job Objects.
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
if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
BLOOD="${BLOOD:-blood}"
if [ "$WIN" = "1" ]; then
  T3ISO="${T3ISO:-$BRIDGE/../t3iso-win.py}"
  BIN="$W/prova.exe"
  RUNNER="$W/cli_runner.exe"
elif [ "$EH_LINUX" = "1" ]; then
  T3ISO="${T3ISO:-$BRIDGE/../t3iso-win.py}"
  BIN="$W/prova"
  RUNNER=""
else
  T3ISO="${T3ISO:-$BRIDGE/../t3iso-win.py}"
  BIN="$W/prova"
  RUNNER=""
fi
OUT="$W/saida.txt"
WORK="$W/prova-run"
APROVAR="$W/aprovar.py"
SAMPLER=""
export TOKEN_PROVA_SUBLOG="$WORK/logs/subprocessos.log"
if [ "$WIN" = "1" ]; then
  export TOKEN_CLI_RUNNER="$RUNNER"
  export BASH_EXE="$(cygpath -m "$(command -v bash)")"
  export GIT_BIN="$(dirname "$BASH_EXE")"
  export GIT_USR_BIN="$(dirname "$(dirname "$BASH_EXE")")/usr/bin"
fi
PA=""; PB=""; PB2=""; PCONV=""; PC=""; PD1=""; PD2=""; PD3=""; PE=""; PF=""

limpar() {
  for p in "$PA" "$PB" "$PB2" "$PCONV" "$PC" "$PD1" "$PD2" "$PD3" "$PE" "$PF"; do
    [ -n "${p:-}" ] && kill "$p" 2>/dev/null || true
  done
  if [ -n "${SAMPLER:-}" ]; then kill "$SAMPLER" 2>/dev/null || true; fi
  if [ -d "$WORK" ]; then
    for f in "$WORK"/*.t3pid; do
      [ -f "$f" ] || continue
      pid=$(cat "$f" 2>/dev/null || true)
      if [ -n "${pid:-}" ]; then
        if [ "$WIN" = "1" ]; then
          "$PY" "$W/matar_pid.py" "$pid" 2>/dev/null || true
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
chmod 700 "$WORK"

exec >"$OUT" 2>&1

echo "=== PROVA DO MODULO TOKEN (Blood 0.0.23, T3 isolado) ==="
echo "data=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
echo "diretorio=pasta_do_script"
echo "portas: T3 49200-49206; servidores falsos 49210-49219"
if [ "$WIN" = "1" ]; then echo "plataforma=Windows (Git Bash; t3iso-win.py; processos por Job Object)"; elif [ "$EH_LINUX" = "1" ]; then echo "plataforma=Linux (ramo POSIX; t3iso-win.py pelo contrato Linux)"; else echo "plataforma=macOS"; fi

echo ""
echo "=== compilacao (--release) ==="
cd "$BRIDGE" || exit 1
if [ "${PRONTO:-0}" = "1" ] && [ -x "$BIN" ]; then
  LOCK_RC=0; CHECK_RC=0; BUILD_RC=0
  echo "pkg_lock_rc=0 (pre-compilado)"
  echo "blood_check_rc=0 (pre-compilado)"
  echo "blood_build_rc=0 (pre-compilado)"
else
  "$BLOOD" pkg lock
  LOCK_RC=$?
  echo "pkg_lock_rc=$LOCK_RC"
  if [ "$WIN" = "1" ]; then
    "$BLOOD" check lib/token tests/token
  else
    "$BLOOD" check
  fi
  CHECK_RC=$?
  echo "blood_check_rc=$CHECK_RC"
  "$BLOOD" build --release prova.main -o "$BIN"
  BUILD_RC=$?
  echo "blood_build_rc=$BUILD_RC"
  if [ "$WIN" = "1" ]; then
    "$BLOOD" build --release cli_runner.main -o "$RUNNER"
    RUNNER_RC=$?
    echo "blood_build_runner_rc=$RUNNER_RC"
    if [ "$RUNNER_RC" != "0" ]; then BUILD_RC=$RUNNER_RC; fi
  fi
fi
if [ "$LOCK_RC" != "0" ] || [ "$CHECK_RC" != "0" ] || [ "$BUILD_RC" != "0" ]; then
  echo "ABORTADO: falha de compilacao"
  exit 1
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
echo "=== partes em paralelo ==="
"$PY" "$W/parte_a.py" --prova "$BIN" --work "$WORK" --t3iso "$T3ISO" --aprovar "$APROVAR" --port 49200 > "$WORK/out-A.txt" 2>&1 &
PA=$!
"$PY" "$W/parte_b.py" --prova "$BIN" --work "$WORK" --t3iso "$T3ISO" --aprovar "$APROVAR" --port 49201 > "$WORK/out-B.txt" 2>&1 &
PB=$!
"$PY" "$W/parte_b_mcp.py" --prova "$BIN" --work "$WORK" --t3iso "$T3ISO" --aprovar "$APROVAR" --port 49205 > "$WORK/out-BM.txt" 2>&1 &
PB2=$!
"$PY" "$W/parte_c.py" --prova "$BIN" --work "$WORK" --t3iso "$T3ISO" --aprovar "$APROVAR" --port 49202 > "$WORK/out-C.txt" 2>&1 &
PC=$!
"$PY" "$W/convivencia.py" --prova "$BIN" --work "$WORK" --t3iso "$T3ISO" --port 49203 --port-F 49204 > "$WORK/out-CONV.txt" 2>&1 &
PCONV=$!
"$PY" "$W/parte_e.py" --prova "$BIN" --work "$WORK" --t3iso "$T3ISO" --aprovar "$APROVAR" --port 49206 > "$WORK/out-E.txt" 2>&1 &
PE=$!
"$PY" "$W/parte_f.py" --prova "$BIN" --work "$WORK" --t3iso "$T3ISO" --aprovar "$APROVAR" --port 49207 > "$WORK/out-F.txt" 2>&1 &
PF=$!

"$PY" "$W/teste-conexao-muda.py" "$BIN" > "$WORK/out-D1.txt" 2>&1 &
PD1=$!
"$PY" "$W/teste-300-mudas.py" "$BIN" > "$WORK/out-D2.txt" 2>&1 &
PD2=$!
mkdir -p "$WORK/d-ir"
( cd "$WORK/d-ir" && "$PY" "$W/teste-servidor-malicioso.py" "$BIN" login --base @B --out @F --timeout-ms 3000 > "$WORK/out-D3.txt" 2>&1; echo $? > "$WORK/d3.rc" ) &
PD3=$!

wait "$PA"; RA=$?
wait "$PB"; RB=$?
wait "$PB2"; RBM=$?
wait "$PC"; RC=$?
wait "$PCONV"; RCONV=$?
wait "$PE"; RE=$?
wait "$PF"; RF=$?
wait "$PD1"; RD1=$?
wait "$PD2"; RD2=$?
wait "$PD3"; RD3=$?
if [ -f "$WORK/d3.rc" ]; then RD3=$(cat "$WORK/d3.rc"); fi

if [ -n "${SAMPLER:-}" ]; then
  kill "$SAMPLER" 2>/dev/null || true
  wait "$SAMPLER" 2>/dev/null || true
  SAMPLER=""
fi

echo ""
echo "================ PARTE A: prova 1 (login, emissao, renovacao) e prova 5 (status) ================"
cat "$WORK/out-A.txt"
echo "PARTE_A_RC=$RA"

echo ""
echo "================ PARTE B: prova 2 (falhas, kill -9) e prova 3 (CLI maliciosa) ================"
cat "$WORK/out-B.txt"
echo "PARTE_B_RC=$RB"

echo ""
echo "================ PARTE B-MCP: falhas de renovacao do token MCP ================"
cat "$WORK/out-BM.txt"
echo "PARTE_BM_RC=$RBM"

echo ""
echo "================ PARTE C: prova 6 (T3 parado, iniciando 503, reiniciado) ================"
cat "$WORK/out-C.txt"
echo "PARTE_C_RC=$RC"

echo ""
echo "================ PARTE CONV: convivencia de nomes e relay original ================"
cat "$WORK/out-CONV.txt"
echo "PARTE_CONV_RC=$RCONV"

echo ""
echo "================ PARTE E: correcoes da revisao (captura, prazos, nomes, MCP) ================"
cat "$WORK/out-E.txt"
echo "PARTE_E_RC=$RE"

echo ""
echo "================ PARTE F: motivos fixos de falha (executaveis falsos) ================"
cat "$WORK/out-F.txt"
echo "PARTE_F_RC=$RF"

echo ""
echo "================ PARTE D: prova 7 (testes do b-login adaptados) ================"
echo "--- teste-conexao-muda.py (porta 49210) ---"
cat "$WORK/out-D1.txt"
echo "D1_RC=$RD1"
echo "--- teste-300-mudas.py (porta 49211) ---"
cat "$WORK/out-D2.txt"
echo "D2_RC=$RD2"
echo "--- teste-servidor-malicioso.py (portas 49212-49217) ---"
cat "$WORK/out-D3.txt"
echo "D3_RC=$RD3"

echo ""
echo "================ PARTE 4: varredura de segredos ================"
"$PY" "$W/scan.py" --work "$WORK" --source-root "$W" --saida "$OUT" --pslog "$WORK/ps.log" > "$WORK/out-scan.txt" 2>&1
SCAN_RC=$?
cat "$WORK/out-scan.txt"
echo "SCAN_RC=$SCAN_RC"

echo ""
echo "=== encerramento ==="
if [ "$WIN" = "1" ]; then
  "$PY" "$W/processos_win.py" --work "$WORK" --t3iso "$T3ISO" --prova "$BIN" > "$WORK/procs.txt"
  cat "$WORK/procs.txt"
  VIVOS=$(sed -n 's/^processos_com_caminho_de_trabalho=//p' "$WORK/procs.txt")
  T3_VIVOS=$(sed -n 's/^processos_t3iso=//p' "$WORK/procs.txt")
  PROVA_VIVOS=$(sed -n 's/^processos_prova=//p' "$WORK/procs.txt")
else
  VIVOS=$(ps -axo pid=,args= | grep -F "$WORK" | grep -v grep | wc -l | tr -d ' ')
  echo "processos_com_caminho_de_trabalho=$VIVOS"
  T3_VIVOS=$(ps -axo args= | grep -F "$T3ISO" | grep -v grep | wc -l | tr -d ' ')
  echo "processos_t3iso=$T3_VIVOS"
  PROVA_VIVOS=$(ps -axo args= | grep -F "$W/prova " | grep -v grep | wc -l | tr -d ' ')
  echo "processos_prova=$PROVA_VIVOS"
fi
OCUPADAS=0
if [ "$WIN" = "1" ]; then
  "$PY" "$W/checar_portas.py" 49200 49201 49202 49203 49204 49205 49206 49210 49211 49212 49213 49214 49215 49216 49217 49218 49219 > "$WORK/portas.txt"
  cat "$WORK/portas.txt"
  OCUPADAS=$(sed -n 's/^portas_ocupadas=//p' "$WORK/portas.txt")
else
  for port in 49200 49201 49202 49203 49204 49205 49206 49210 49211 49212 49213 49214 49215 49216 49217 49218 49219; do
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
      echo "PORTA $port OCUPADA"
      OCUPADAS=$((OCUPADAS + 1))
    else
      echo "PORTA $port livre"
    fi
  done
  echo "portas_ocupadas=$OCUPADAS"
fi

# apaga tokens de teste, bases isoladas, logs e temporarios da prova
if [ "$WIN" = "1" ]; then sleep 0.3; fi
rm -rf "$WORK"
if [ -d "$WORK" ]; then
  echo "AVISO: nao foi possivel apagar $WORK"
else
  echo "tokens_e_base_de_teste_apagados=sim"
fi

FALHAS=$(grep -c -E "CHECK FALHOU|SCAN resultado=FALHOU|RESULTADO: [0-9]+ FALHA|^ERRO " "$OUT" 2>/dev/null || true)
PARTES_FALHA=0
for rc in "$RA" "$RB" "$RBM" "$RC" "$RCONV" "$RE" "$RF" "$RD1" "$RD2" "$RD3" "$SCAN_RC"; do
  [ "$rc" = "0" ] || PARTES_FALHA=$((PARTES_FALHA + 1))
done
echo "resumo: partes_com_falha=$PARTES_FALHA linhas_falha=$FALHAS processos_rem=$VIVOS t3_rem=$T3_VIVOS porta_ocupada=$OCUPADAS"
if [ "$PARTES_FALHA" = "0" ] && [ "$T3_VIVOS" = "0" ] && [ "$PROVA_VIVOS" = "0" ] && [ "$OCUPADAS" = "0" ] && [ "$VIVOS" = "0" ]; then
  echo "RESULTADO GERAL: TODOS OS CHECKS PASSARAM"
  exit 0
else
  echo "RESULTADO GERAL: HA FALHAS"
  exit 1
fi
