"""가짜 데이터로 upsert → compile → 출처 링크 검증. python3 -m hub.selftest"""
import os
import pathlib
import tempfile

from .common import ROOT, connect, upsert

tmp = pathlib.Path(tempfile.mkdtemp())
os.environ.update(HUB_DB=str(tmp / "t.db"), HUB_WIKI=str(tmp / "wiki"),
                  HUB_CONFIG=str(ROOT / "config.example.json"))

from .compile import LINK_RE, compile  # noqa: E402
from .search import search  # noqa: E402

T = "2026-12-05T01:00:00Z"
ITEMS = [
    dict(id="slack:C1:1.1", source="slack", kind="message", container="#payments", author="A",
         body="결제 PG사는 토스로 확정", url="https://x.slack.com/archives/C1/p11", created_at=T, updated_at=T),
    dict(id="clickup:t1", source="clickup", kind="task", container="런칭", author="B",
         title="강사런칭 랜딩 QA", url="https://app.clickup.com/t/t1", assignee_me=1, created_at=T, updated_at=T),
    dict(id="github:o/r#1", source="github", kind="pr", container="o/r", author="C",
         title="#1 lint 정리", url="https://github.com/o/r/pull/1", created_at=T, updated_at=T),
]

conn = connect()
with conn:
    for i in ITEMS:
        upsert(conn, i)
    assert compile(conn) == 3

wiki = tmp / "wiki"
assert (wiki / "01_Projects/결제.md").exists()
assert (wiki / "01_Projects/12-17-강사런칭.md").exists()
assert (wiki / "04_Decisions/2026-12.md").exists()
assert list((wiki / "00_Inbox").glob("*.md")), "미분류는 Inbox로"
digest = next((wiki / "05_Daily_Digest").glob("*.md")).read_text()
assert "내 담당·멘션 (1)" in digest and "결정 사항 (1)" in digest
for md in wiki.rglob("*.md"):
    for line in md.read_text().splitlines():
        if line.startswith("- "):
            assert LINK_RE.search(line), f"출처 없는 bullet: {md}: {line}"

with conn:
    upsert(conn, ITEMS[0])  # 변경 없음 → 재컴파일 안 됨
    assert compile(conn) == 0
    upsert(conn, {**ITEMS[0], "updated_at": "2026-12-06T01:00:00Z"})  # 수정됨 → 재컴파일
    assert compile(conn) == 1

try:
    upsert(conn, {**ITEMS[0], "id": "x", "url": ""})
    raise AssertionError("url 없는 항목이 저장됨")
except ValueError:
    pass

assert [r["id"] for r in search(conn, "토스로")] == ["slack:C1:1.1"]  # FTS
assert [r["id"] for r in search(conn, "결제")] == ["slack:C1:1.1"]  # 2글자 LIKE
print("selftest ok")
