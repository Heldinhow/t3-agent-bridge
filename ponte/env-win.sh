# Uso no Git Bash do Windows: . /c/.../ponte/env-win.sh   (Blood 0.0.23 e pacotes fixados)
# Antes, uma vez: bash ponte/preparar-windows.sh
# O cache fica fora do repositório: o Blood recusa cache dentro dele.
PONTE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export PATH="$PONTE/toolchain-win/bin:$PATH"
export BLOOD_TOOLCHAIN=local BLOOD_OFFLINE=1
export BLOOD_PKG_OFFICIAL_REPO="$(cygpath -m "$PONTE/blood-repo")" BLOOD_PKG_CACHE="$(cygpath -m "$LOCALAPPDATA")/t3-agent-bridge/pkg-cache"
