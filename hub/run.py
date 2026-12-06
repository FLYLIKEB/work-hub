"""수집 → 컴파일 1회 실행. launchd가 호출: python3 -m hub.run"""
import sys
import traceback
from datetime import datetime

from . import common, compile as wiki, sync_clickup, sync_github, sync_slack


def main():
    common.load_env()
    conn = common.connect()
    failures = []
    print(f"=== {datetime.now():%Y-%m-%d %H:%M} ===")
    for name, mod in (("clickup", sync_clickup), ("github", sync_github), ("slack", sync_slack)):
        try:
            with conn:  # 소스 단위 트랜잭션: 실패 시 커서도 롤백
                ran = mod.sync(conn)
            print(f"{name}: {'ok' if ran else 'skip (토큰/설정 없음)'}")
        except Exception:
            failures.append(name)
            traceback.print_exc()
    with conn:
        n = wiki.compile(conn, failures)
    print(f"compiled {n} items")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
