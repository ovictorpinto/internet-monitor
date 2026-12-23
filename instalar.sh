#!/bin/bash
# Instala o monitor para o usuário atual, sem sudo. Remover: ./instalar.sh remover
set -euo pipefail
ID=casa.monitor-internet
DEST="$HOME/Library/Application Support/monitor-internet"
PLIST="$HOME/Library/LaunchAgents/$ID.plist"
launchctl bootout "gui/$(id -u)/$ID" 2>/dev/null || true
if [ "${1:-}" = remover ]; then
  rm -f "$PLIST"; echo "Monitor parado. Os dados continuam em: $DEST"; exit 0
fi
PY=$(command -v /usr/bin/python3) && "$PY" -c 'import sqlite3' || { echo "Falta o python3 da Apple: rode xcode-select --install"; exit 1; }
SRC=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$DEST" "$HOME/Library/LaunchAgents"
cp "$SRC/monitor.py" "$SRC/painel.html" "$DEST/"
cat > "$PLIST" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$ID</string>
<key>ProgramArguments</key><array><string>$PY</string><string>$DEST/monitor.py</string></array>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
<key>StandardErrorPath</key><string>$DEST/erros.log</string>
</dict></plist>
P
sleep 1
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Pronto: http://127.0.0.1:8787"
