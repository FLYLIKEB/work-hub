#!/bin/bash
# launchd 진입점: hub run-daily 실행 · 로그 회전(14일) · 실패 시 알림. 토큰은 .env에서만 읽는다.
set -uo pipefail
ROOT="${HUB_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
UV="${UV_BIN:-$(command -v uv || echo /opt/homebrew/bin/uv)}"
cd "$ROOT" || exit 1
mkdir -p logs
STAMP=$(date +%Y%m%d-%H%M%S)
"$UV" run --project "$ROOT" hub run-daily >>"logs/daily-$STAMP.log" 2>&1
CODE=$?
find logs -name 'daily-*.log' -mtime +14 -delete 2>/dev/null
if [ "$CODE" -ne 0 ]; then
  /usr/bin/osascript -e "display notification \"hub run-daily 종료 코드 $CODE\" with title \"Wiki Hub\"" || true
fi
exit "$CODE"
