#!/bin/bash
# Instala o Blood 0.0.23 fixado (conferindo SHA-256) e compila os programas neste sistema.
# Uso: build.sh <pasta de resultados>. Sai com 1 se algum programa não compilar.
set -uo pipefail
OUT="$1"; mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
exec > >(tee "$OUT/execucao.log") 2>&1
RAIZ=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
BASE="${RUNNER_TEMP:?}"; EXT=""
case "$(uname -s)" in
  Linux)  P=blood-0.0.23-linux-x86_64.tar.gz; H=22bc7b4896607dfc0d69dab91db54416b94367b81646e77d12054f682866ec9a ;;
  Darwin) P=blood-0.0.23-macos-arm64.tar.gz; H=f211878a859e2c230a952092a10b07979783afc18d68ab321f4ea927c3e34355 ;;
  *)      P=blood-0.0.23-windows-x86_64.zip; H=5db3eb5c56217271f373b0000e5e6f8943a2eb22bf043af9d9da8aa95a2869dc; EXT=.exe; BASE=$(cygpath -u "$BASE") ;;
esac
T="$BASE/blood"; mkdir -p "$T"
curl -sSfL --retry 3 -o "$BASE/$P" "https://github.com/anomalyco/blood/releases/download/v0.0.23/$P" || exit 1
if command -v sha256sum >/dev/null; then S=$(sha256sum "$BASE/$P"); else S=$(shasum -a 256 "$BASE/$P"); fi
[ "${S%% *}" = "$H" ] || { echo "SHA-256 diferente"; exit 1; }
if [ -n "$EXT" ]; then /c/Windows/System32/tar.exe -xf "$(cygpath -w "$BASE/$P")" -C "$(cygpath -w "$T")"; else tar -xf "$BASE/$P" -C "$T"; fi || exit 1
BIN=$(find "$T" -type f -name "blood$EXT" | head -1); [ -n "$BIN" ] || { echo "blood nao encontrado"; exit 1; }
export PATH="$(dirname "$BIN"):$PATH" BLOOD_TOOLCHAIN=local BLOOD_OFFLINE=1
git clone -q -c core.autocrlf=false -c core.longpaths=true -c advice.detachedHead=false --depth 1 -b v0.0.23 https://github.com/anomalyco/blood "$BASE/blood-repo" || exit 1
[ "$(git -C "$BASE/blood-repo" rev-parse HEAD)" = f3fc22cb0beab5bef698feaf274a7d472deb61af ] || { echo "commit do Blood diferente"; exit 1; }
nativo() { if [ -n "$EXT" ]; then cygpath -m "$1"; else echo "$1"; fi; }
export BLOOD_PKG_OFFICIAL_REPO="$(nativo "$BASE/blood-repo")" BLOOD_PKG_CACHE="$(nativo "$BASE/pkg-cache")"
cd "$RAIZ/ponte/bridge" || exit 1
{ blood --version; uname -a; blood pkg lock && blood check; } > "$OUT/check.log" 2>&1 || { cat "$OUT/check.log"; exit 1; }
FALHAS=0; : > "$OUT/resumo.txt"
# A ponte recusa pasta aberta a outros usuarios; no CI as pastas de prova nascem abertas.
umask 077
if [ -n "$EXT" ] && [ "${GITHUB_ACTIONS:-}" = "true" ]; then
  MSYS_NO_PATHCONV=1 icacls "$(cygpath -w "$PWD/tests")" /inheritance:r /grant:r "$(whoami):(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" > "$OUT/icacls.log" 2>&1 || exit 1
fi
while read -r M D; do
  blood build --release "$M" -o "$D$EXT" > "$OUT/$M.log" 2>&1 < /dev/null; R=$?
  [ $R = 0 ] || FALHAS=$((FALHAS+1))
  echo "$M rc=$R $(grep -m1 -i error "$OUT/$M.log" | cut -c1-220)" | tee -a "$OUT/resumo.txt"
done <<'L'
app.main app/ponte
appteste.main tests/app/app_teste
store.teste.main tests/store/teste
cfgprovar.main tests/cfg/cfgprovar
prova.main tests/token/prova
command_folder_prova.main tests/command_folder/command_folder_prova
protocol_prova.main tests/protocol/protocol_prova
runner_prova.main tests/runner/runner_prova
mcp_prova.main tests/mcp/mcp_prova
events_prova.main tests/events/events_prova
outbox_prova.main tests/outbox/outbox_prova
fake_curl.main tests/outbox/fake_curl
status_prova.main tests/status/status_prova
t3cli_prova.main tests/t3cli/t3cli_prova
cli_runner.main tests/status/cli_runner
ws_t3_prova.main tests/ws_t3/ws_t3_prova
arbiter_prova.main tests/arbiter/arbiter_prova
totp_prova.main tests/totp/totp_prova
http_inbox_prova.main tests/http_inbox/http_inbox_prova
http_api_prova.main tests/http_api/http_api_prova
L
# Provas que não dependem de T3 instalado (só binários e Python): cfg, store, command_folder, runner,
# status, t3cli, outbox, events, ws_t3 e arbiter (SEM_T3=1 pula a parte que sobe T3 isolado).
# token, mcp e app ficam fora porque sobem T3 isolado.
# Os resumos têm formatos diferentes.
prova_resumo() {
  case "$1" in
    store) grep -a -m1 '^=== RESUMO GERAL' "$2" | sed 's/^=== //; s/ ===$//' ;;
    cfg) grep -a -m1 -E '^=== (TODAS AS PARTES OK|ALGUMA PARTE FALHOU)' "$2" | sed 's/^=== //; s/ ===$//' ;;
    runner|command_folder) grep -a -m1 -E '^RESUMO (GERAL |)' "$2" ;;
    events|status|t3cli|outbox|ws_t3|arbiter|totp|http_inbox|protocol|http_api|docs) grep -a -m1 -E '^RESULTADO GERAL:' "$2" ;;
  esac
}
if [ "$(uname -s)" = Linux ] && sudo -n true 2>/dev/null; then
  # Portas fixas dos testes: fora do sorteio das conexoes de saida, senao o bind falha as vezes.
  sudo sysctl -w net.ipv4.ip_local_reserved_ports=49200-49999 || true
  sudo apt-get install -y -q acl lsof > "$OUT/apt.log" 2>&1 || true
  export PONTE_VOLUME_PEQUENO="$BASE/volume-pequeno"; mkdir -p "$PONTE_VOLUME_PEQUENO"
  sudo mount -t tmpfs -o "size=8m,mode=0700,uid=$(id -u),gid=$(id -g)" tmpfs "$PONTE_VOLUME_PEQUENO" || unset PONTE_VOLUME_PEQUENO
fi
export PONTE_PING_P95_MS=2000  # maquina virtual compartilhada; nas maquinas reais vale 1000
for PAR in "runner runner_prova.main" "cfg cfgprovar.main" "store store.teste.main" "command_folder command_folder_prova.main" "protocol protocol_prova.main" "status status_prova.main" "t3cli t3cli_prova.main" "events events_prova.main" "outbox outbox_prova.main" "ws_t3 ws_t3_prova.main" "arbiter arbiter_prova.main" "totp totp_prova.main" "http_inbox http_inbox_prova.main" "http_api http_api_prova.main"; do
  set -- $PAR; S="$1"; M="$2"
  if grep -q "^${M} rc=0" "$OUT/resumo.txt"; then
    if [ "$S" = "events" ] || [ "$S" = "ws_t3" ] || [ "$S" = "arbiter" ]; then
      SEM_T3=1 PRONTO=1 bash "tests/$S/provar.sh" > "$OUT/prova-$S.log" 2>&1 < /dev/null; R=$?
    else
      PRONTO=1 bash "tests/$S/provar.sh" > "$OUT/prova-$S.log" 2>&1 < /dev/null; R=$?
    fi
    # Algumas suites so escrevem em saida.txt; junta ao log para a falha aparecer no CI.
    if [ -f "tests/$S/saida.txt" ] && ! grep -aqE '^(RESULTADO GERAL|=== RESUMO GERAL|=== TODAS AS PARTES|=== ALGUMA PARTE|RESUMO )' "$OUT/prova-$S.log"; then
      cat "tests/$S/saida.txt" >> "$OUT/prova-$S.log"
    fi
    [ $R = 0 ] || FALHAS=$((FALHAS+1))
    RESUMO=$(prova_resumo "$S" "$OUT/prova-$S.log")
    echo "prova $S rc=$R ${RESUMO:-sem_resumo}" | tee -a "$OUT/resumo.txt"
    grep -a -E 'CHECK FALHOU|PARTE .* FALHOU|ALGUMA PARTE FALHOU|=== PROVA .*ok=False|FALHA|^ERRO |RESULTADO GERAL: HA FALHAS' "$OUT/prova-$S.log" | head -40 | tee -a "$OUT/resumo.txt" || true
  else
    echo "prova $S PULADA: $M nao compilou" | tee -a "$OUT/resumo.txt"
  fi
done
echo "=== docs (blocos JSON, links, paridade EN/PT e exemplos curl/PowerShell) ==="
PRONTO=1 bash "tests/docs/provar.sh" > "$OUT/prova-docs.log" 2>&1 < /dev/null; R=$?
cat "tests/docs/saida.txt" >> "$OUT/prova-docs.log" 2>/dev/null || true
[ $R = 0 ] || FALHAS=$((FALHAS+1))
echo "prova docs rc=$R $(grep -a -m1 -E '^RESULTADO GERAL:' tests/docs/saida.txt 2>/dev/null)" | tee -a "$OUT/resumo.txt"
grep -a -E 'CHECK FALHOU|RESULTADO GERAL: HA FALHAS' "$OUT/prova-docs.log" | head -40 | tee -a "$OUT/resumo.txt" || true
echo "falhas=$FALHAS" | tee -a "$OUT/resumo.txt"; [ $FALHAS = 0 ]
