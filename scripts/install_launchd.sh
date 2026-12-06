#!/bin/bash
# plist 템플릿의 경로를 이 저장소 위치로 치환해 등록한다. 해제: launchctl bootout gui/$(id -u)/com.example.wikihub.daily
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="com.example.wikihub.daily"
DEST="$HOME/Library/LaunchAgents/$LABEL.plist"
mkdir -p "$ROOT/logs" "$HOME/Library/LaunchAgents"
sed "s|/Users/CHANGE_ME/dev/company-wiki-hub|$ROOT|g" "$ROOT/scripts/$LABEL.plist" > "$DEST"
plutil -lint "$DEST"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$DEST"
echo "registered: $DEST  (즉시 시험: launchctl kickstart -k gui/$(id -u)/$LABEL)"
