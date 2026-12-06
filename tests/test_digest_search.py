"""다이제스트(§10) · 한국어 검색(AC-9)."""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from hub import db
from hub.compile.validator import check_line
from hub.config import RedactionCfg, Settings
from hub.digest import EMPTY, render, run_digest, write
from hub.models import Record
from hub.redaction import Redactor
from hub.search import escape_like, search
from hub.timeutil import FakeClock

NOW = datetime(2026, 12, 6, 3, tzinfo=UTC)
RED = Redactor(RedactionCfg().patterns)


def _add(conn: sqlite3.Connection, native: str, *, title: str = "", body: str = "", **kw: object) -> None:
    rec = Record(
        source=kw.pop("source", "slack"),
        kind=kw.pop("kind", "message"),
        native_id=native,
        title=title,
        body=body,
        body_text=body,
        permalink=f"https://x.test/{native}",
        updated_at=NOW,
        **kw,
    )
    db.upsert_item(conn, db.prepare_row(rec, now=NOW, redactor=RED))


# ---------------------------------------------------------------- digest


def test_digest_has_all_sections_and_empty_marker() -> None:
    text = render(date(2026, 12, 6), {}, NOW)
    assert text.count(EMPTY) == 5 and "## 오늘 첫 3개" in text


def test_digest_mention_and_assignment(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    _add(conn, "m1", body="<@U0000000001> 확인 부탁드려요?")
    _add(conn, "t1", title="내 태스크", source="clickup", kind="task", assignee_ids=["1001"])
    _, block = run_digest(conn, settings, now=clock.now(), dry_run=True)
    mine = block.split("## 내게 온 것")[1].split("##")[0]
    assigned = block.split("## 내 담당 변경")[1].split("##")[0]
    assert "x.test/m1" in mine and "x.test/t1" in assigned
    assert all(
        check_line(ln, {f"https://x.test/{n}" for n in ("m1", "t1")})
        for ln in block.splitlines()
        if ln.startswith("- ") and ln != EMPTY
    )


def test_digest_rewrite_preserves_human_memo(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    path, _ = run_digest(conn, settings, now=clock.now())
    path.write_text(path.read_text() + "내 메모 한 줄\n")
    _add(conn, "m2", body="<@U0000000001> 새 멘션")
    run_digest(conn, settings, now=clock.now())
    text = path.read_text()
    assert "내 메모 한 줄" in text and "x.test/m2" in text and text.count("<!-- hub:auto:begin digest -->") == 1


# ---------------------------------------------------------------- search


def test_two_char_query_uses_like_and_matches_particle(conn: sqlite3.Connection) -> None:
    _add(conn, "a", body="결제가 완료되었습니다")
    db.rebuild_fts(conn)
    assert [r["item_key"] for r in search(conn, "결제")] == ["slack:message:a"]


def test_long_query_uses_fts(conn: sqlite3.Connection) -> None:
    _add(conn, "a", body="PG는 토스페이먼츠로 확정")
    _add(conn, "b", body="무관한 글")
    db.rebuild_fts(conn)
    assert [r["item_key"] for r in search(conn, "토스페이먼츠")] == ["slack:message:a"]


def test_title_match_ranks_above_body(conn: sqlite3.Connection) -> None:
    _add(conn, "body", body="배포 일정 공유드립니다 배포")
    _add(conn, "title", title="배포 일정", body="내용")
    db.rebuild_fts(conn)
    assert search(conn, "배포 일정")[0]["item_key"] == "slack:message:title"


def test_fts_operators_are_not_injected(conn: sqlite3.Connection) -> None:
    _add(conn, "a", body='결제 "OR" NEAR 테스트')
    db.rebuild_fts(conn)
    assert search(conn, '" OR NEAR(') == []


def test_escape_like() -> None:
    assert escape_like("50%_\\") == "50\\%\\_\\\\"


def test_like_fallback_under_300ms_on_100k(conn: sqlite3.Connection) -> None:
    rows = [
        (
            f"slack:message:{i}",
            "slack",
            "message",
            str(i),
            f"본문 {i} 일반 대화 내용입니다",
            f"https://x.test/{i}",
            "2026-12-01T00:00:00Z",
            "2026-12-01T00:00:00Z",
            "h",
        )
        for i in range(100_000)
    ]
    conn.execute("BEGIN")
    conn.executemany(
        "INSERT INTO items (item_key, source, kind, native_id, body_text, permalink, first_seen_at, fetched_at, "
        "content_hash) VALUES (?,?,?,?,?,?,?,?,?)",
        rows,
    )
    conn.execute("COMMIT")
    _add(conn, "target", body="결제가 실패했습니다")
    start = time.perf_counter()
    found = search(conn, "결제")
    assert (time.perf_counter() - start) < 0.3 and found[0]["item_key"] == "slack:message:target"


def test_digest_groups_updates_in_order(conn: sqlite3.Connection, settings: Settings) -> None:
    for index, (native, section) in enumerate((("b", "risks"), ("a", "decisions"), ("b", "questions"), ("c", "risks"))):
        _add(conn, native, body="확인")
        db.record_wiki_update(
            conn,
            run_id="test",
            page_path="test",
            section_id=section,
            entry_id=str(index),
            action="append_entry",
            item_keys=[f"slack:message:{native}"],
            content_hash="hash",
            now=NOW,
        )
    _, block = run_digest(conn, settings, now=NOW, dry_run=True)
    decisions = block.split("## 결정·공지")[1].split("##")[0]
    risks = block.split("## 리스크·질문")[1].split("##")[0]
    assert "x.test/a" in decisions and "x.test/b" not in decisions
    assert risks.count("x.test/b") == 1 and risks.index("x.test/b") < risks.index("x.test/c")


def test_digest_overlapping_replacements(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "digest.md"
    day = NOW.date()
    first = render(day, {"내게 온 것": ["첫 번째"]}, NOW)
    second = render(day, {"내게 온 것": ["두 번째"]}, NOW)
    replace = os.replace
    staged: list[Path] = []

    def overlap(src: Path, dst: Path) -> None:
        staged.append(src)
        if len(staged) == 1:
            write(path, day, second)
            assert second in path.read_text()
        replace(src, dst)

    monkeypatch.setattr(os, "replace", overlap)
    write(path, day, first)
    assert first in path.read_text()
    assert list(tmp_path.iterdir()) == [path]


def test_digest_failed_replace_keeps_existing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "digest.md"
    path.write_text("사람 메모")

    def fail(src: Path, dst: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="replace failed"):
        write(path, NOW.date(), render(NOW.date(), {}, NOW))
    assert path.read_text() == "사람 메모"
    assert list(tmp_path.iterdir()) == [path]
