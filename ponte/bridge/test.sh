#!/bin/bash
# Compila tudo e roda as provas dos módulos em macOS, Linux e Windows (Git Bash).
# Cada módulo roda sozinho: store (bench), app (tempos de queda), command_folder (fila rápida/
# p95/CPU), runner (janelas de prazo/cancelamento), cfg (corridas de trava), token e mcp
# (T3 isolado e latência) medem tempos ou disputam CPU; rodar em sequência evita que um
# atrapalhe o outro. Saídas literais em tests/<módulo>/saida.txt.
set -u

SIS=$(uname -s)
case "$SIS" in
  MINGW*|MSYS*|CYGWIN*) WIN=1; EH_LINUX=0; EH_MAC=0 ;;
  Linux*) WIN=0; EH_LINUX=1; EH_MAC=0 ;;
  Darwin*) WIN=0; EH_LINUX=0; EH_MAC=1 ;;
  *) WIN=0; EH_LINUX=0; EH_MAC=1 ;;
esac
if [ "$WIN" = "1" ]; then
  BRIDGE_W=$(cd "$(dirname "$0")" && pwd -W)
  BRIDGE=$(cd "$BRIDGE_W" && pwd)
  ENV_SH="${ENV_SH:-$BRIDGE/../env-win.sh}"
  EXT=".exe"
  PY="${PYTHON:-python}"
else
  BRIDGE=$(cd "$(dirname "$0")" && pwd)
  BRIDGE_W="$BRIDGE"
  if [ "$EH_LINUX" = "1" ] && [ -f "$BRIDGE/../env-linux.sh" ]; then
    ENV_SH="${ENV_SH:-$BRIDGE/../env-linux.sh}"
  else
    ENV_SH="${ENV_SH:-$BRIDGE/../env.sh}"
  fi
  EXT=""
  PY="${PYTHON:-python3}"
fi
if [ -f "$ENV_SH" ]; then . "$ENV_SH"; fi
BLOOD="${BLOOD:-blood}"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/ponte-test.XXXXXX") || exit 1
limpar() {
  if [ "$WIN" = "1" ]; then sleep 0.3; rm -rf "$TMP" 2>/dev/null || true; else rm -rf "$TMP"; fi
}
trap limpar EXIT

agora() { date +%s; }
INICIO=$(agora)

echo "=== compilacao ==="
cd "$BRIDGE" || exit 1
"$BLOOD" pkg lock || { echo "FALHOU pkg lock"; exit 1; }
"$BLOOD" check || { echo "FALHOU blood check"; exit 1; }
"$BLOOD" build --release app.main -o "$BRIDGE_W/app/ponte$EXT" || { echo "FALHOU build app"; exit 1; }
"$BLOOD" build --release appteste.main -o "$BRIDGE_W/tests/app/app_teste$EXT" || { echo "FALHOU build app_teste"; exit 1; }
"$BLOOD" build --release store.teste.main -o "$BRIDGE_W/tests/store/teste$EXT" || { echo "FALHOU build store"; exit 1; }
"$BLOOD" build --release cfgprovar.main -o "$BRIDGE_W/tests/cfg/cfgprovar$EXT" || { echo "FALHOU build cfg"; exit 1; }
"$BLOOD" build --release prova.main -o "$BRIDGE_W/tests/token/prova$EXT" || { echo "FALHOU build token"; exit 1; }
"$BLOOD" build --release cli_runner.main -o "$BRIDGE_W/tests/token/cli_runner$EXT" || { echo "FALHOU build cli_runner token"; exit 1; }
"$BLOOD" build --release cli_runner.main -o "$BRIDGE_W/tests/mcp/cli_runner$EXT" || { echo "FALHOU build cli_runner mcp"; exit 1; }
"$BLOOD" build --release cli_runner.main -o "$BRIDGE_W/tests/status/cli_runner$EXT" || { echo "FALHOU build cli_runner status"; exit 1; }
"$BLOOD" build --release command_folder_prova.main -o "$BRIDGE_W/tests/command_folder/command_folder_prova$EXT" || { echo "FALHOU build command_folder"; exit 1; }
"$BLOOD" build --release protocol_prova.main -o "$BRIDGE_W/tests/protocol/protocol_prova$EXT" || { echo "FALHOU build protocol"; exit 1; }
"$BLOOD" build --release t3cli_prova.main -o "$BRIDGE_W/tests/t3cli/t3cli_prova$EXT" || { echo "FALHOU build t3cli"; exit 1; }
"$BLOOD" build --release status_prova.main -o "$BRIDGE_W/tests/status/status_prova$EXT" || { echo "FALHOU build status"; exit 1; }
"$BLOOD" build --release runner_prova.main -o "$BRIDGE_W/tests/runner/runner_prova$EXT" || { echo "FALHOU build runner"; exit 1; }
"$BLOOD" build --release mcp_prova.main -o "$BRIDGE_W/tests/mcp/mcp_prova$EXT" || { echo "FALHOU build mcp"; exit 1; }
"$BLOOD" build --release events_prova.main -o "$BRIDGE_W/tests/events/events_prova$EXT" || { echo "FALHOU build events"; exit 1; }
"$BLOOD" build --release outbox_prova.main -o "$BRIDGE_W/tests/outbox/outbox_prova$EXT" || { echo "FALHOU build outbox_prova"; exit 1; }
"$BLOOD" build --release fake_curl.main -o "$BRIDGE_W/tests/outbox/fake_curl$EXT" || { echo "FALHOU build fake_curl"; exit 1; }
"$BLOOD" build --release ws_t3_prova.main -o "$BRIDGE_W/tests/ws_t3/ws_t3_prova$EXT" || { echo "FALHOU build ws_t3"; exit 1; }
"$BLOOD" build --release cli_runner.main -o "$BRIDGE_W/tests/ws_t3/cli_runner$EXT" || { echo "FALHOU build cli_runner ws_t3"; exit 1; }
"$BLOOD" build --release arbiter_prova.main -o "$BRIDGE_W/tests/arbiter/arbiter_prova$EXT" || { echo "FALHOU build arbiter"; exit 1; }
"$BLOOD" build --release cli_runner.main -o "$BRIDGE_W/tests/arbiter/cli_runner$EXT" || { echo "FALHOU build cli_runner arbiter"; exit 1; }
"$BLOOD" build --release totp_prova.main -o "$BRIDGE_W/tests/totp/totp_prova$EXT" || { echo "FALHOU build totp"; exit 1; }
"$BLOOD" build --release http_inbox_prova.main -o "$BRIDGE_W/tests/http_inbox/http_inbox_prova$EXT" || { echo "FALHOU build http_inbox"; exit 1; }
"$BLOOD" build --release http_api_prova.main -o "$BRIDGE_W/tests/http_api/http_api_prova$EXT" || { echo "FALHOU build http_api"; exit 1; }
echo "compilacao_ok=sim"

echo "=== store (sozinho: mede desempenho) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/store/provar.sh" > "$TMP/store.log" 2>&1
R_STORE=$?
T_STORE=$(( $(agora) - t0 ))
[ "$R_STORE" = "0" ] || cat "$TMP/store.log"

echo "=== app (sozinho: mede tempos de queda) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/app/provar.sh" > "$TMP/app.log" 2>&1
R_APP=$?
T_APP=$(( $(agora) - t0 ))
[ "$R_APP" = "0" ] || cat "$BRIDGE/tests/app/saida.txt"

echo "=== command_folder (sozinho: mede fila rapida/p95/CPU) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/command_folder/provar.sh" > "$TMP/command_folder.log" 2>&1
R_MB=$?
T_MB=$(( $(agora) - t0 ))
[ "$R_MB" = "0" ] || cat "$BRIDGE/tests/command_folder/saida.txt"

echo "=== protocol (sozinho: protocolo JSON, registro e pasta) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/protocol/provar.sh" > "$TMP/protocol.log" 2>&1
R_PROTO=$?
T_PROTO=$(( $(agora) - t0 ))
[ "$R_PROTO" = "0" ] || cat "$BRIDGE/tests/protocol/saida.txt"

echo "=== runner (sozinho: mede janelas de prazo/cancelamento) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/runner/provar.sh" > "$TMP/runner.log" 2>&1
R_RN=$?
T_RN=$(( $(agora) - t0 ))
[ "$R_RN" = "0" ] || cat "$BRIDGE/tests/runner/saida.txt"

echo "=== cfg (sozinho: corridas de trava) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/cfg/provar.sh" > "$TMP/cfg.log" 2>&1
R_CFG=$?
T_CFG=$(( $(agora) - t0 ))
[ "$R_CFG" = "0" ] || cat "$BRIDGE/tests/cfg/saida.txt"

echo "=== token (sozinho: T3 isolados e prazos) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/token/provar.sh" > "$TMP/token.log" 2>&1
R_TOKEN=$?
T_TOKEN=$(( $(agora) - t0 ))
[ "$R_TOKEN" = "0" ] || cat "$BRIDGE/tests/token/saida.txt"

echo "=== mcp (sozinho: sobe T3 isolados e mede latencia) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/mcp/provar.sh" > "$TMP/mcp.log" 2>&1
R_MCP=$?
T_MCP=$(( $(agora) - t0 ))
[ "$R_MCP" = "0" ] || cat "$BRIDGE/tests/mcp/saida.txt"

echo "=== status (servidor MCP falso e T3 isolado) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/status/provar.sh" > "$TMP/status.log" 2>&1
R_STATUS=$?
T_STATUS=$(( $(agora) - t0 ))
[ "$R_STATUS" = "0" ] || cat "$BRIDGE/tests/status/saida.txt"

echo "=== t3cli (vetores da allowlist e CLI falso) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/t3cli/provar.sh" > "$TMP/t3cli.log" 2>&1
R_T3CLI=$?
T_T3CLI=$(( $(agora) - t0 ))
[ "$R_T3CLI" = "0" ] || cat "$BRIDGE/tests/t3cli/saida.txt"

echo "=== events (sozinho: T3 isolado, 200 quedas e 1000 threads) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/events/provar.sh" > "$TMP/events.log" 2>&1
R_EV=$?
T_EV=$(( $(agora) - t0 ))
[ "$R_EV" = "0" ] || cat "$BRIDGE/tests/events/saida.txt"

echo "=== outbox (sozinho: http_out, webhooks, filas independentes e quedas) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/outbox/provar.sh" > "$TMP/outbox.log" 2>&1
R_OUT=$?
T_OUT=$(( $(agora) - t0 ))
[ "$R_OUT" = "0" ] || cat "$BRIDGE/tests/outbox/saida.txt"

echo "=== ws_t3 (sozinho: T3 isolado real, protocolo e perguntas) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/ws_t3/provar.sh" > "$TMP/ws_t3.log" 2>&1
R_WS=$?
T_WS=$(( $(agora) - t0 ))
[ "$R_WS" = "0" ] || cat "$BRIDGE/tests/ws_t3/saida.txt"

echo "=== arbiter (sozinho: 1000 disputas com quedas e T3 real) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/arbiter/provar.sh" > "$TMP/arbiter.log" 2>&1
R_AR=$?
T_AR=$(( $(agora) - t0 ))
[ "$R_AR" = "0" ] || cat "$BRIDGE/tests/arbiter/saida.txt"

echo "=== totp (sozinho: vetores RFC, cadastro, uso unico, bloqueio e arbitro) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/totp/provar.sh" > "$TMP/totp.log" 2>&1
R_TOTP=$?
T_TOTP=$(( $(agora) - t0 ))
[ "$R_TOTP" = "0" ] || cat "$BRIDGE/tests/totp/saida.txt"

echo "=== http_inbox (sozinho: receiver simulado local, ancora, TOTP, laco e corridas) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/http_inbox/provar.sh" > "$TMP/http_inbox.log" 2>&1
R_INBOX=$?
T_INBOX=$(( $(agora) - t0 ))
[ "$R_INBOX" = "0" ] || cat "$BRIDGE/tests/http_inbox/saida.txt"

echo "=== http_api (sozinho: HTTP local, socket cru, T3 falso e concorrencia) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/http_api/provar.sh" > "$TMP/http_api.log" 2>&1
R_HTTP=$?
T_HTTP=$(( $(agora) - t0 ))
[ "$R_HTTP" = "0" ] || cat "$BRIDGE/tests/http_api/saida.txt"

echo "=== docs (blocos JSON, links, paridade e exemplos curl/PowerShell) ==="
t0=$(agora)
PRONTO=1 bash "$BRIDGE/tests/docs/provar.sh" > "$TMP/docs.log" 2>&1
R_DOCS=$?
T_DOCS=$(( $(agora) - t0 ))
[ "$R_DOCS" = "0" ] || cat "$BRIDGE/tests/docs/saida.txt"

# Resumo e contagens (mínimos por sistema quando a cobertura difere)
conta() {
  local n
  n=$(grep -c -a "$1" "$2" 2>/dev/null) || n=0
  echo "${n:-0}"
}
falhas() {
  local n
  n=$(grep -a -c -E 'CHECK FALHOU|RESULTADO GERAL: HA FALHAS' "$1" 2>/dev/null) || n=0
  echo "${n:-0}"
}
if [ "$WIN" = "1" ]; then
  # Windows: command_folder pula a parte B (original ausente) e avisa_antes_de_matar -> 38 checks;
  # runner roda 14 checks exclusivos de Windows -> 53.
  MB_MIN=38
  RN_MIN=53
else
  # macOS/Linux: command_folder 39 checks (parte B exige BRIDGE_ORIGINAL); runner 39 comuns (14 exclusivos de Windows ficam PULADO).
  MB_MIN=39
  RN_MIN=39
fi
ST_PROVAS=$(conta '^=== PROVA .* ok=True ===' "$BRIDGE/tests/store/saida.txt")
ST_OK=$(conta '^=== RESUMO GERAL ok=True' "$BRIDGE/tests/store/saida.txt")
CFG_PARTES=$(conta '^PARTE [0-9] OK$' "$BRIDGE/tests/cfg/saida.txt")
CFG_OK=$(conta '^=== TODAS AS PARTES OK ===' "$BRIDGE/tests/cfg/saida.txt")
TOK_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/token/saida.txt")
TOK_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/token/saida.txt")
TOK_CONV=$(conta '^CONV: PULADO' "$BRIDGE/tests/token/saida.txt")
APP_CHECKS=$(awk '/^RESUMO /{for(i=1;i<=NF;i++){split($i,a,"="); if(a[1]=="check_ok") s+=a[2]}} END{print s+0}' "$BRIDGE/tests/app/saida.txt" 2>/dev/null)
APP_FALHAS=$(awk '/^RESUMO /{for(i=1;i<=NF;i++){split($i,a,"="); if(a[1]=="check_falhou") s+=a[2]}} END{print s+0}' "$BRIDGE/tests/app/saida.txt" 2>/dev/null)
APP_PARTES=$(conta '^PARTE .* OK$' "$BRIDGE/tests/app/saida.txt")
APP_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/app/saida.txt")
MB_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/command_folder/saida.txt")
MB_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/command_folder/saida.txt")
RN_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/runner/saida.txt")
RN_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/runner/saida.txt")
MCP_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/mcp/saida.txt")
MCP_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/mcp/saida.txt")
EV_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/events/saida.txt")
EV_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/events/saida.txt")
OUT_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/outbox/saida.txt")
OUT_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/outbox/saida.txt")
STATUS_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/status/saida.txt")
STATUS_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/status/saida.txt")
T3CLI_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/t3cli/saida.txt")
T3CLI_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/t3cli/saida.txt")
WS_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/ws_t3/saida.txt")
WS_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/ws_t3/saida.txt")
AR_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/arbiter/saida.txt")
AR_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/arbiter/saida.txt")
TOTP_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/totp/saida.txt")
TOTP_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/totp/saida.txt")
INBOX_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/http_inbox/saida.txt")
INBOX_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/http_inbox/saida.txt")
PROTO_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/protocol/saida.txt")
PROTO_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/protocol/saida.txt")
HTTP_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/http_api/saida.txt")
HTTP_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/http_api/saida.txt")
DOCS_CHECKS=$(conta '^CHECK OK' "$BRIDGE/tests/docs/saida.txt")
DOCS_OK=$(conta '^RESULTADO GERAL: TODOS OS CHECKS PASSARAM' "$BRIDGE/tests/docs/saida.txt")
ST_FAIL=$(falhas "$BRIDGE/tests/store/saida.txt")
CFG_FAIL=$(falhas "$BRIDGE/tests/cfg/saida.txt")
TOK_FAIL=$(falhas "$BRIDGE/tests/token/saida.txt")
APP_FAIL=$(falhas "$BRIDGE/tests/app/saida.txt")
MB_FAIL=$(falhas "$BRIDGE/tests/command_folder/saida.txt")
RN_FAIL=$(falhas "$BRIDGE/tests/runner/saida.txt")
MCP_FAIL=$(falhas "$BRIDGE/tests/mcp/saida.txt")
STATUS_FAIL=$(falhas "$BRIDGE/tests/status/saida.txt")
T3CLI_FAIL=$(falhas "$BRIDGE/tests/t3cli/saida.txt")
EV_FAIL=$(falhas "$BRIDGE/tests/events/saida.txt")
OUT_FAIL=$(falhas "$BRIDGE/tests/outbox/saida.txt")
WS_FAIL=$(falhas "$BRIDGE/tests/ws_t3/saida.txt")
AR_FAIL=$(falhas "$BRIDGE/tests/arbiter/saida.txt")
TOTP_FAIL=$(falhas "$BRIDGE/tests/totp/saida.txt")
INBOX_FAIL=$(falhas "$BRIDGE/tests/http_inbox/saida.txt")
PROTO_FAIL=$(falhas "$BRIDGE/tests/protocol/saida.txt")
HTTP_FAIL=$(falhas "$BRIDGE/tests/http_api/saida.txt")
DOCS_FAIL=$(falhas "$BRIDGE/tests/docs/saida.txt")
TOTAL=$(( $(agora) - INICIO ))

echo "=== resumo ==="
echo "store:   rc=$R_STORE provas=${ST_PROVAS}/17 resumo_ok=${ST_OK} tempo=${T_STORE}s"
echo "cfg:     rc=$R_CFG partes=${CFG_PARTES}/7 todas_ok=${CFG_OK} tempo=${T_CFG}s"
if [ "$TOK_CONV" != "0" ]; then
  echo "token:   rc=$R_TOKEN checks=${TOK_CHECKS} conv_pulada=sim (RELAY_ORIGINAL ausente) geral_ok=${TOK_OK} tempo=${T_TOKEN}s"
else
  echo "token:   rc=$R_TOKEN checks=${TOK_CHECKS} conv_pulada=nao geral_ok=${TOK_OK} tempo=${T_TOKEN}s"
fi
echo "app:     rc=$R_APP checks=${APP_CHECKS} falhas=${APP_FALHAS} partes=${APP_PARTES}/10 geral_ok=${APP_OK} tempo=${T_APP}s"
echo "command_folder: rc=$R_MB checks=${MB_CHECKS} (min=${MB_MIN}) geral_ok=${MB_OK} tempo=${T_MB}s"
echo "protocol: rc=$R_PROTO checks=${PROTO_CHECKS} (min=95) geral_ok=${PROTO_OK} tempo=${T_PROTO}s"
echo "runner:  rc=$R_RN checks=${RN_CHECKS} (min=${RN_MIN}) geral_ok=${RN_OK} tempo=${T_RN}s"
echo "mcp:     rc=$R_MCP checks=${MCP_CHECKS} (min=73) geral_ok=${MCP_OK} tempo=${T_MCP}s"
echo "status:  rc=$R_STATUS checks=${STATUS_CHECKS} (min=41) geral_ok=${STATUS_OK} tempo=${T_STATUS}s"
echo "t3cli:   rc=$R_T3CLI checks=${T3CLI_CHECKS} (min=20) geral_ok=${T3CLI_OK} tempo=${T_T3CLI}s"
echo "events:  rc=$R_EV checks=${EV_CHECKS} (min=178) geral_ok=${EV_OK} tempo=${T_EV}s"
echo "outbox:  rc=$R_OUT checks=${OUT_CHECKS} (min=30) geral_ok=${OUT_OK} tempo=${T_OUT}s"
echo "ws_t3:   rc=$R_WS checks=${WS_CHECKS} (min=64) geral_ok=${WS_OK} tempo=${T_WS}s"
echo "arbiter: rc=$R_AR checks=${AR_CHECKS} (min=87) geral_ok=${AR_OK} tempo=${T_AR}s"
echo "totp:    rc=$R_TOTP checks=${TOTP_CHECKS} (min=50) geral_ok=${TOTP_OK} tempo=${T_TOTP}s"
echo "http_inbox: rc=$R_INBOX checks=${INBOX_CHECKS} (min=47) geral_ok=${INBOX_OK} tempo=${T_INBOX}s"
echo "http_api: rc=$R_HTTP checks=${HTTP_CHECKS} (min=130) geral_ok=${HTTP_OK} tempo=${T_HTTP}s"
echo "docs:    rc=$R_DOCS checks=${DOCS_CHECKS} (min=30) geral_ok=${DOCS_OK} tempo=${T_DOCS}s"
echo "tempo_total=${TOTAL}s"
if [ "$R_STORE" = "0" ] && [ "$ST_PROVAS" = "17" ] && [ "$ST_OK" -ge 1 ] && [ "$ST_FAIL" = "0" ] \
   && [ "$R_CFG" = "0" ] && [ "$CFG_PARTES" = "7" ] && [ "$CFG_OK" -ge 1 ] && [ "$CFG_FAIL" = "0" ] \
   && [ "$R_TOKEN" = "0" ] && [ "$TOK_OK" -ge 1 ] && [ "$TOK_FAIL" = "0" ] \
   && [ "$R_APP" = "0" ] && [ "$APP_FALHAS" = "0" ] && [ "$APP_FAIL" = "0" ] && [ "$APP_PARTES" = "10" ] && [ "$APP_OK" -ge 1 ] \
   && [ "$R_MB" = "0" ] && [ "$MB_OK" -ge 1 ] && [ "$MB_FAIL" = "0" ] && [ "$MB_CHECKS" -ge "$MB_MIN" ] \
   && [ "$R_PROTO" = "0" ] && [ "$PROTO_OK" -ge 1 ] && [ "$PROTO_FAIL" = "0" ] && [ "$PROTO_CHECKS" -ge 95 ] \
   && [ "$R_RN" = "0" ] && [ "$RN_OK" -ge 1 ] && [ "$RN_FAIL" = "0" ] && [ "$RN_CHECKS" -ge "$RN_MIN" ] \
   && [ "$R_MCP" = "0" ] && [ "$MCP_OK" -ge 1 ] && [ "$MCP_FAIL" = "0" ] && [ "$MCP_CHECKS" -ge 73 ] \
   && [ "$R_STATUS" = "0" ] && [ "$STATUS_OK" -ge 1 ] && [ "$STATUS_FAIL" = "0" ] && [ "$STATUS_CHECKS" -ge 41 ] \
   && [ "$R_T3CLI" = "0" ] && [ "$T3CLI_OK" -ge 1 ] && [ "$T3CLI_FAIL" = "0" ] && [ "$T3CLI_CHECKS" -ge 20 ] \
   && [ "$R_EV" = "0" ] && [ "$EV_OK" -ge 1 ] && [ "$EV_FAIL" = "0" ] && [ "$EV_CHECKS" -ge 178 ] \
   && [ "$R_OUT" = "0" ] && [ "$OUT_OK" -ge 1 ] && [ "$OUT_FAIL" = "0" ] && [ "$OUT_CHECKS" -ge 30 ] \
   && [ "$R_WS" = "0" ] && [ "$WS_OK" -ge 1 ] && [ "$WS_FAIL" = "0" ] && [ "$WS_CHECKS" -ge 64 ] \
   && [ "$R_AR" = "0" ] && [ "$AR_OK" -ge 1 ] && [ "$AR_FAIL" = "0" ] && [ "$AR_CHECKS" -ge 87 ] \
   && [ "$R_TOTP" = "0" ] && [ "$TOTP_OK" -ge 1 ] && [ "$TOTP_FAIL" = "0" ] && [ "$TOTP_CHECKS" -ge 50 ] \
   && [ "$R_INBOX" = "0" ] && [ "$INBOX_OK" -ge 1 ] && [ "$INBOX_FAIL" = "0" ] && [ "$INBOX_CHECKS" -ge 47 ] \
   && [ "$R_HTTP" = "0" ] && [ "$HTTP_OK" -ge 1 ] && [ "$HTTP_FAIL" = "0" ] && [ "$HTTP_CHECKS" -ge 130 ] \
   && [ "$R_DOCS" = "0" ] && [ "$DOCS_OK" -ge 1 ] && [ "$DOCS_FAIL" = "0" ] && [ "$DOCS_CHECKS" -ge 30 ]; then
  echo "RESULTADO GERAL: TODOS OS CHECKS PASSARAM"
  exit 0
else
  echo "RESULTADO GERAL: HA FALHAS"
  exit 1
fi
