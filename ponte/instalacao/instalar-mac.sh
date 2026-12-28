#!/bin/sh
# Instala a ponte Blood no macOS como LaunchAgent com label propria (com.ponte.blood).
# Nao altera nenhum outro LaunchAgent.
# Uso: ./instalar-mac.sh <binario-ponte> [config.json]
set -eu

if [ "$(uname -s)" != "Darwin" ]; then
  echo "este script e para macOS" >&2
  exit 1
fi
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  echo "uso: $0 <binario-ponte> [config.json]" >&2
  exit 2
fi
ORIGEM="$1"
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
CFG_ORIGEM="${2:-$SCRIPT_DIR/config.example.json}"
TEMPLATE="$SCRIPT_DIR/com.ponte.blood.plist"
for f in "$ORIGEM" "$CFG_ORIGEM" "$TEMPLATE"; do
  if [ ! -f "$f" ]; then
    echo "arquivo nao encontrado: $f" >&2
    exit 1
  fi
done

DATA="${PONTE_BLOOD_DATA:-$HOME/Library/Application Support/ponte-blood}"
AGENTS="$HOME/Library/LaunchAgents"
PLIST="$AGENTS/com.ponte.blood.plist"

mkdir -p "$DATA" "$DATA/bin" "$DATA/secrets" "$DATA/commands" "$AGENTS"
chmod 700 "$DATA" "$DATA/secrets" "$DATA/commands"
chmod 700 "$DATA/bin"

cp "$ORIGEM" "$DATA/bin/ponte"
chmod 755 "$DATA/bin/ponte"
if [ ! -f "$DATA/config.json" ]; then
  cp "$CFG_ORIGEM" "$DATA/config.json"
fi
chmod 600 "$DATA/config.json"

# Substitui os marcadores do modelo por caminhos absolutos (sem tocar em outros agents).
BIN_ESC=$(printf '%s' "$DATA/bin/ponte" | sed 's/[&|]/\\&/g')
DATA_ESC=$(printf '%s' "$DATA" | sed 's/[&|]/\\&/g')
sed -e "s|__BIN__|$BIN_ESC|g" -e "s|__DATA__|$DATA_ESC|g" "$TEMPLATE" > "$PLIST"
chmod 644 "$PLIST"

UID_NUM=$(id -u)
launchctl bootout "gui/$UID_NUM/com.ponte.blood" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$UID_NUM" "$PLIST"

echo "INSTALL_OK label=com.ponte.blood data=$DATA"
echo "config=$DATA/config.json (edite canais/enderecos e segredos em $DATA/secrets)"
echo "remocao: launchctl bootout gui/$UID_NUM/com.ponte.blood; rm -f '$PLIST'"
