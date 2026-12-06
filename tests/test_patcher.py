"""패처: create/append/update/skip, 마커 손상(AC-14), 사람 메모 보존."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from hub import db
from hub.compile.patcher import Candidate, Patcher, apply_to_block, outside_markers, update_front_matter
from hub.config import Settings
from hub.models import WikiEntry
from hub.timeutil import FakeClock

PAGE = "01_Projects/payments"


def _entry(headline: str = "PG사 확정", keys: tuple[str, ...] = ("slack:message:C1:1",)) -> WikiEntry:
    return WikiEntry(
        page=PAGE,
        section="decisions",
        kind="decision",
        headline=headline,
        summary="",
        item_keys=list(keys),
        confidence=0.5,
    )


def _cand(e: WikiEntry, date: str = "2026-12-06") -> Candidate:
    return Candidate(entry=e, line=f"- {date} · **{e.headline}** ([Slack](https://x.test/1))", sources={"slack"})


def _patcher(conn: sqlite3.Connection, settings: Settings, clock: FakeClock, **kw: object) -> Patcher:
    return Patcher(conn, settings.wiki_dir, run_id="r", now=clock.now(), **kw)


def _page(settings: Settings) -> Path:
    return settings.wiki_dir / f"{PAGE}.md"


def test_create_page_from_template(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    res = _patcher(conn, settings, clock).apply_page(PAGE, [_cand(_entry())])
    text = _page(settings).read_text()
    assert res.created and res.appended == 1
    assert "**PG사 확정**" in text and "sources: [slack]" in text


def test_reapply_same_entry_is_skipped(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    p = _patcher(conn, settings, clock)
    p.apply_page(PAGE, [_cand(_entry())])
    res = p.apply_page(PAGE, [_cand(_entry())])
    assert res.skipped == 1 and _page(settings).read_text().count("PG사 확정") == 1


def test_same_items_new_headline_updates_line(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    p = _patcher(conn, settings, clock)
    p.apply_page(PAGE, [_cand(_entry("옛 제목"))])
    res = p.apply_page(PAGE, [_cand(_entry("새 제목"))])
    text = _page(settings).read_text()
    assert res.updated == 1 and "새 제목" in text and "옛 제목" not in text


def test_human_notes_outside_markers_preserved(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    p = _patcher(conn, settings, clock)
    p.apply_page(PAGE, [_cand(_entry("a", ("k:1",)))])
    path = _page(settings)
    path.write_text(path.read_text() + "\n사람이 쓴 메모\n")
    p.apply_page(PAGE, [_cand(_entry("b", ("k:2",)))])
    assert "사람이 쓴 메모" in path.read_text()


def test_malformed_markers_skip_page_and_keep_hash(
    conn: sqlite3.Connection, settings: Settings, clock: FakeClock
) -> None:
    path = _page(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    marker = "<!-- hub:auto:begin section=decisions -->"
    path.write_text(f"# 결제\n{marker}\n<!-- hub:auto:end -->\n{marker}\n<!-- hub:auto:end -->\n")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    res = _patcher(conn, settings, clock).apply_page(PAGE, [_cand(_entry())])
    assert res.malformed and hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_dry_run_does_not_touch_files(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    res = _patcher(conn, settings, clock, dry_run=True).apply_page(PAGE, [_cand(_entry())])
    assert res.after and not _page(settings).exists()
    assert not (settings.wiki_dir / "_templates" / "page.md").exists()


def test_block_sorted_by_date_desc() -> None:
    block, _ = apply_to_block([], "a" * 16, "- 2026-12-01 · old", None)
    block, _ = apply_to_block(block, "b" * 16, "- 2026-12-05 · new", None)
    assert block[1].startswith("- 2026-12-05")


def test_front_matter_keeps_human_keys() -> None:
    text = "---\nhub_id: x\nowner: 사람\nupdated_at: old\nsources: [github]\n---\nbody"
    out = update_front_matter(text, "new", {"slack"})
    assert "owner: 사람" in out and "sources: [github, slack]" in out and "updated_at: new" in out


def test_outside_markers_ignores_machine_block() -> None:
    a = "x\n<!-- hub:auto:begin section=s -->\n1\n<!-- hub:auto:end -->\ny"
    b = "x\n<!-- hub:auto:begin section=s -->\n2\n3\n<!-- hub:auto:end -->\ny"
    assert outside_markers(a) == outside_markers(b)


@pytest.mark.parametrize("prior_headline,action", [(None, "append_entry"), ("옛 제목", "update_entry")])
def test_retry_after_history_failure_recovers_single_entry(
    conn: sqlite3.Connection,
    settings: Settings,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    prior_headline: str | None,
    action: str,
) -> None:
    patcher = _patcher(conn, settings, clock)
    if prior_headline:
        patcher.apply_page(PAGE, [_cand(_entry(prior_headline))])
    candidate = _cand(_entry("복구 대상"))

    def fail(*args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("기록 실패")

    with monkeypatch.context() as patch:
        patch.setattr(db, "record_wiki_update", fail)
        with pytest.raises(sqlite3.OperationalError, match="기록 실패"):
            patcher.apply_page(PAGE, [candidate])

    published = _page(settings).read_bytes()
    clock.sleep(60)
    patcher = _patcher(conn, settings, clock)
    patcher.apply_page(PAGE, [candidate])
    history = conn.execute("SELECT action FROM wiki_updates WHERE entry_id=?", (candidate.entry_id,)).fetchall()
    assert [row[0] for row in history] == [action]
    assert _page(settings).read_bytes() == published
    assert patcher.apply_page(PAGE, [candidate]).skipped == 1
