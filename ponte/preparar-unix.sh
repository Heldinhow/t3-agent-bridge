#!/bin/bash
# Baixa o Blood 0.0.23 (SHA-256 conferido) e o codigo-fonte do mesmo commit, dentro deste repositorio
# (pastas ignoradas pelo git). macOS arm64, Linux x86_64 e Linux arm64. Nao instala nada no sistema.
set -euo pipefail
RAIZ=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
case "$(uname -s)-$(uname -m)" in
  Linux-x86_64) P=blood-0.0.23-linux-x86_64.tar.gz; H=22bc7b4896607dfc0d69dab91db54416b94367b81646e77d12054f682866ec9a ;;
  Linux-aarch64) P=blood-0.0.23-linux-arm64.tar.gz; H=d91624e00ac7560d213b17b6e0e44bd147710971a15a4fbd6985bf6efb506d7e ;;
  Darwin-arm64) P=blood-0.0.23-macos-arm64.tar.gz; H=f211878a859e2c230a952092a10b07979783afc18d68ab321f4ea927c3e34355 ;;
  *) echo "sistema sem pacote fixado: $(uname -sm)" >&2; exit 1 ;;
esac
COMMIT=f3fc22cb0beab5bef698feaf274a7d472deb61af
T="$RAIZ/ponte/toolchain"; R="$RAIZ/ponte/blood-repo"
if [ ! -x "$T/bin/blood" ]; then
  [ ! -e "$T" ] || { echo "ja existe e esta incompleta: $T" >&2; exit 1; }
  D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
  curl -sSfL --retry 3 -o "$D/$P" "https://github.com/anomalyco/blood/releases/download/v0.0.23/$P"
  if command -v sha256sum >/dev/null; then S=$(sha256sum "$D/$P"); else S=$(shasum -a 256 "$D/$P"); fi
  [ "${S%% *}" = "$H" ] || { echo "SHA-256 diferente" >&2; exit 1; }
  mkdir "$D/x"; tar -xf "$D/$P" -C "$D/x"
  B=$(find "$D/x" -type f -name blood -path '*/bin/*' | head -1)
  [ -n "$B" ] || B=$(find "$D/x" -type f -name blood | head -1)
  [ -n "$B" ] || { echo "blood nao encontrado no pacote" >&2; exit 1; }
  O=$(dirname "$B"); mkdir -p "$T"
  if [ "$(basename "$O")" = bin ]; then cp -R "$(dirname "$O")/." "$T/"; else mkdir -p "$T/bin"; cp -R "$O/." "$T/bin/"; fi
fi
if [ ! -d "$R/.git" ]; then
  git clone -q -c advice.detachedHead=false --depth 1 -b v0.0.23 https://github.com/anomalyco/blood "$R"
fi
[ "$(git -C "$R" rev-parse HEAD)" = "$COMMIT" ] || { echo "commit do Blood diferente" >&2; exit 1; }
"$T/bin/blood" --version
