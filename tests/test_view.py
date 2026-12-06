"""대시보드 브리핑의 날짜 선택, 분류 순서, 중복 표시 규칙."""

import sqlite3

from hub.config import Settings
from hub.view import collect


def test_brief_uses_latest_digest_and_keeps_other_memberships(conn: sqlite3.Connection, settings: Settings) -> None:
    digest = settings.wiki_dir / "05_Daily_Digest"
    digest.mkdir(parents=True)
    line = "- 09:30 항목 — 세부 내용 ([원문](https://example.com/item))\n"
    (digest / "2026-12-01.md").write_text("## 리스크·질문\n" + line)
    (digest / "2026-12-02.md").write_text("## 내게 온 것\n" + line + "## 오늘 첫 3개\n" + line)

    data = collect(conn, settings)

    assert data["day"] == "2026-12-02"
    priority, mentions, _, _, risks = data["brief"]
    assert priority["total"] == mentions["total"] == 1
    assert priority["rows"] == [
        {"when": "09:30", "head": "항목", "sum": "세부 내용", "url": "https://example.com/item", "also": ["멘션"]}
    ]
    assert mentions["rows"] == []
    assert risks["total"] == 0
