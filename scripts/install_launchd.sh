#!/usr/bin/env bash
# Install (or reinstall) the launchd agent for the current user.
# The bot process starts llama-server as a child unless LLAMA_AUTOSTART=false.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.serein.ai"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
mkdir -p "$HOME/Library/LaunchAgents" "$ROOT/data"

# Remove the old Dory-era agent if it exists.
OLD_PLIST="$HOME/Library/LaunchAgents/com.serein.dory.plist"
launchctl bootout "gui/$(id -u)" "$OLD_PLIST" 2>/dev/null || true
rm -f "$OLD_PLIST"

sed "s#__PROJECT__#$ROOT#g" "$ROOT/deploy/launchd/$LABEL.plist" > "$PLIST"
launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl enable "gui/$(id -u)/$LABEL"
echo "已安装并启动: $PLIST"
echo "查看日志: tail -f $ROOT/data/serein.out.log $ROOT/data/serein.err.log"
echo "模型日志: tail -f $ROOT/data/llama-server.log"
echo "停止: launchctl bootout gui/$(id -u) $PLIST"
