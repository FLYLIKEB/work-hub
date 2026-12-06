"""validator V1~V3 · 환각 차단(AC-13) · 추출형 링크 100%(AC-5)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import UTC, datetime

import pytest

from hub import db
from hub.compile import validator
from hub.compile.extractive import assign_section, extract, headline_and_summary, strip_links
from hub.compile.pipeline import run_compile
from hub.config import RedactionCfg, Settings
from hub.models import Record, WikiEntry
from hub.redaction import Redactor
from hub.timeutil import FakeClock

NOW = datetime(2026, 12, 6, 3, tzinfo=UTC)
LINK = re.compile(r"\]\((https?://[^)]+)\)")


def _add(conn: sqlite3.Connection, native: str, body: str, *, permalink: str | None = "auto", title: str = "") -> str:
    url = f"https://example.slack.com/archives/C1/p{native}" if permalink == "auto" else permalink
    rec = Record(
        source="slack",
        kind="message",
        native_id=native,
        title=title,
        body=body,
        body_text=body,
        container_name="#payments",
        author_name="pm",
        permalink=url,
        updated_at=NOW,
    )
    db.upsert_item(conn, db.prepare_row(rec, now=NOW, redactor=Redactor(RedactionCfg().patterns)))
    return rec.item_key


class StubLlm:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def complete(self, system: str, user: str) -> str:
        return json.dumps(self.payload, ensure_ascii=False)


def _entry(**kw: object) -> WikiEntry:
    base = dict(
        page="01_Projects/payments",
        section="decisions",
        kind="decision",
        headline="h",
        summary="s",
        item_keys=["slack:message:1"],
        confidence=0.9,
    )
    return WikiEntry(**{**base, **kw})


# ---------------------------------------------------------------- validator


def test_v1_unknown_item_key_rejected(conn: sqlite3.Connection) -> None:
    assert validator.check_entry(_entry(item_keys=["nope"]), {}) == "unknown_item_key"


def test_v2_model_emitted_url_rejected(conn: sqlite3.Connection) -> None:
    key = _add(conn, "1", "본문")
    known = db.items_by_keys(conn, [key])
    assert validator.check_entry(_entry(item_keys=[key], summary="see https://evil.test"), known) == "model_emitted_url"


def test_v3_line_with_foreign_url_fails() -> None:
    line = "- 2026-12-06 · **h** ([Slack](https://evil.test/x))"
    assert validator.check_line(line, {"https://ok.test/1"}) is False


def test_v3_line_without_link_fails() -> None:
    assert validator.check_line("- 2026-12-06 · **h**", {"https://ok.test/1"}) is False


def test_render_line_uses_only_permalinks(conn: sqlite3.Connection) -> None:
    key = _add(conn, "1", "본문")
    known = db.items_by_keys(conn, [key])
    line = validator.render_line(_entry(item_keys=[key]), known)
    assert LINK.findall(line) == [known[key]["permalink"]]


# ---------------------------------------------------------------- AC-13 환각 차단


def test_fake_key_and_url_from_llm_are_quarantined(
    conn: sqlite3.Connection, settings: Settings, clock: FakeClock
) -> None:
    real = _add(conn, "1", "토스페이먼츠로 확정")
    page = settings.wiki_dir / "01_Projects" / "payments.md"
    page.parent.mkdir(parents=True)
    page.write_text("# 결제\n<!-- hub:auto:begin section=decisions -->\n<!-- hub:auto:end -->\n")
    before = hashlib.sha256(page.read_bytes()).hexdigest()
    llm = StubLlm(
        {
            "wiki_entries": [
                {**_entry(item_keys=["slack:message:FAKE"]).model_dump()},
                {**_entry(item_keys=[real], summary="출처 https://evil.test").model_dump()},
            ]
        }
    )
    rep = run_compile(conn, settings, run_id="r", now=clock.now(), llm=llm)
    assert rep.quarantined == 2 and rep.appended == 0
    assert hashlib.sha256(page.read_bytes()).hexdigest() == before
    assert "unknown_item_key" in (settings.wiki_dir / "_review" / "2026-12-06.md").read_text()


def test_unparseable_llm_output_quarantines_batch(
    conn: sqlite3.Connection, settings: Settings, clock: FakeClock
) -> None:
    key = _add(conn, "1", "본문")

    class Bad:
        def complete(self, system: str, user: str) -> str:
            return "not json"

    rep = run_compile(conn, settings, run_id="r", now=clock.now(), llm=Bad())
    assert rep.quarantined == 1
    assert conn.execute("SELECT compile_status FROM items WHERE item_key=?", (key,)).fetchone()[0] == "review"


# ---------------------------------------------------------------- 추출형


@pytest.mark.parametrize(
    ("text", "section"),
    [
        ("토스로 확정", "decisions"),
        ("이거 미정인가요?", "questions"),
        ("결제 장애", "risks"),
        ("금요일까지 TODO", "tasks"),
        ("진행 중", "status"),
    ],
)
def test_section_rules(text: str, section: str) -> None:
    assert assign_section(text) == section


def test_strip_links_removes_urls() -> None:
    assert strip_links("[런북](https://example.com/r) 참고 https://x.test") == "런북 참고"


@pytest.mark.parametrize(
    ("title", "body", "expected"),
    [
        ("업무", "첫 문장. 둘째 문장.", ("업무", "첫 문장. 둘째 문장.")),
        ("", "첫 문장. 둘째 문장.", ("첫 문장.", "둘째 문장.")),
        ("", "", ("(내용 없음)", "")),
    ],
)
def test_headline_and_summary(conn: sqlite3.Connection, title: str, body: str, expected: tuple[str, str]) -> None:
    key = _add(conn, "1", body, title=title)
    assert headline_and_summary(db.items_by_keys(conn, [key])[key]) == expected


def test_extract_decision_also_goes_to_decisions_timeline(conn: sqlite3.Connection, settings: Settings) -> None:
    key = _add(conn, "1", "결제 PG사는 토스로 확정")
    entries = extract(list(db.items_by_keys(conn, [key]).values()), settings.projects)
    assert sorted(e.page for e in entries) == ["01_Projects/payments", "04_Decisions/2026-12"]


def test_every_entry_has_verified_link(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    keys = [_add(conn, str(i), body) for i, body in enumerate(["결제 확정", "배포 예정 https://x.test", "잡담"])]
    _add(conn, "99", "링크 없는 항목", permalink=None)
    run_compile(conn, settings, run_id="r", now=clock.now())
    permalinks = {r["permalink"] for r in db.items_by_keys(conn, keys).values()}
    lines = [
        ln
        for p in settings.wiki_dir.rglob("*.md")
        if "_templates" not in p.parts
        for ln in p.read_text().splitlines()
        if ln.startswith("- ")
    ]
    assert lines and all(validator.check_line(ln, permalinks) for ln in lines)
    assert conn.execute("SELECT compile_status FROM items WHERE native_id='99'").fetchone()[0] == "skipped"


def test_compile_twice_adds_no_duplicates(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    _add(conn, "1", "결제 확정")
    run_compile(conn, settings, run_id="r1", now=clock.now())
    page = (settings.wiki_dir / "01_Projects" / "payments.md").read_text()
    rep = run_compile(conn, settings, run_id="r2", now=clock.now())
    assert rep.appended == 0 and (settings.wiki_dir / "01_Projects" / "payments.md").read_text() == page


def test_compile_dry_run_changes_nothing(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    _add(conn, "1", "결제 확정")
    rep = run_compile(conn, settings, run_id="r", now=clock.now(), dry_run=True)
    assert rep.appended > 0 and not (settings.wiki_dir / "01_Projects").exists()
    assert conn.execute("SELECT COUNT(*) FROM wiki_updates").fetchone()[0] == 0


def test_comment_section_ignores_parent_title(conn: sqlite3.Connection, settings: Settings) -> None:
    rec = Record(
        source="clickup",
        kind="comment",
        native_id="c1",
        title="결제 확정 — 댓글",
        body="정산 주기는 미정",
        body_text="정산 주기는 미정",
        permalink="https://app.clickup.com/t/t1?comment=c1",
        updated_at=NOW,
    )
    db.upsert_item(conn, db.prepare_row(rec, now=NOW, redactor=Redactor(RedactionCfg().patterns)))
    entries = extract(list(db.items_by_keys(conn, [rec.item_key]).values()), settings.projects)
    assert [e.section for e in entries] == ["questions"]


def test_character_split_respects_batch_limit_and_resumes(conn: sqlite3.Connection, settings: Settings) -> None:
    for number in range(3):
        _add(conn, str(number), "x" * 500)
    settings.llm.max_input_chars = 500
    llm = StubLlm({"wiki_entries": []})
    for remaining in (2, 1, 0):
        report = run_compile(conn, settings, now=NOW, run_id=str(remaining), llm=llm, max_batches=1)
        assert report.batches_done == report.batches_total == 1
        assert report.remaining == remaining


def test_section_filter_keeps_other_sections_pending(conn: sqlite3.Connection, settings: Settings) -> None:
    key = _add(conn, "1", "미해결 질문입니다?")
    report = run_compile(conn, settings, now=NOW, run_id="filtered", only_section="decisions")
    assert report.entries == 0
    assert [row["item_key"] for row in db.pending_items(conn, 10)] == [key]
    assert run_compile(conn, settings, now=NOW, run_id="all").appended == 1
