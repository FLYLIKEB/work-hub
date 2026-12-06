#!/bin/sh
# 평일 09:30 / 19:30 자동 실행 등록. 해제: launchctl bootout gui/$(id -u)/com.local.workhub
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/com.local.workhub.plist"
mkdir -p "$DIR/data"
sed "s|__DIR__|$DIR|g" "$DIR/launchd/com.local.workhub.plist" > "$PLIST"
launchctl bootout "gui/$(id -u)/com.local.workhub" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "installed: $PLIST (log: $DIR/data/run.log)"
