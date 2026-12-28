# macOS e Linux. Uso (bash): . <repositorio>/ponte/env.sh   (antes, uma vez: bash ponte/preparar-unix.sh)
# Define o blood 0.0.23 fixado e os pacotes oficiais do mesmo commit.
PONTE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export PATH="$PONTE/toolchain/bin:$PATH"
export BLOOD_TOOLCHAIN=local BLOOD_OFFLINE=1
export BLOOD_PKG_OFFICIAL_REPO="$PONTE/blood-repo"
# O Blood recusa um cache de pacotes dentro do repositorio.
export BLOOD_PKG_CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/t3-agent-bridge/pkg-cache"
