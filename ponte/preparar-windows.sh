#!/bin/bash
# Git Bash no Windows x86_64: baixa o Blood 0.0.23 (SHA-256 conferido) e o codigo-fonte do mesmo
# commit, dentro deste repositorio (pastas ignoradas pelo git). Nao instala nada no sistema.
set -euo pipefail
PONTE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
P=blood-0.0.23-windows-x86_64.zip
H=5db3eb5c56217271f373b0000e5e6f8943a2eb22bf043af9d9da8aa95a2869dc
COMMIT=f3fc22cb0beab5bef698feaf274a7d472deb61af
T="$PONTE/toolchain-win"; R="$PONTE/blood-repo"
if [ ! -x "$T/bin/blood.exe" ]; then
  [ ! -e "$T" ] || { echo "ja existe e esta incompleta: $T" >&2; exit 1; }
  D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
  curl -sSfL --retry 3 -o "$D/$P" "https://github.com/anomalyco/blood/releases/download/v0.0.23/$P"
  S=$(sha256sum "$D/$P"); [ "${S%% *}" = "$H" ] || { echo "SHA-256 diferente" >&2; exit 1; }
  mkdir "$D/x"
  /c/Windows/System32/tar.exe -xf "$(cygpath -w "$D/$P")" -C "$(cygpath -w "$D/x")"
  B=$(find "$D/x" -type f -name blood.exe | head -1)
  [ -n "$B" ] || { echo "blood.exe nao encontrado no pacote" >&2; exit 1; }
  O=$(dirname "$B"); mkdir -p "$T"
  if [ "$(basename "$O")" = bin ]; then cp -R "$(dirname "$O")/." "$T/"; else mkdir -p "$T/bin"; cp -R "$O/." "$T/bin/"; fi
fi
if [ ! -d "$R/.git" ]; then
  git clone -q -c core.autocrlf=false -c core.longpaths=true -c advice.detachedHead=false --depth 1 -b v0.0.23 https://github.com/anomalyco/blood "$R"
fi
[ "$(git -C "$R" rev-parse HEAD)" = "$COMMIT" ] || { echo "commit do Blood diferente" >&2; exit 1; }
"$T/bin/blood.exe" --version
