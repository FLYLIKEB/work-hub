"""날짜별 다이제스트 (SPEC §10). digest 블록 안만 재생성하고 사람 메모는 보존한다."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from hub import db
from hub.compile.extractive import headline_and_summary
from hub.compile.validator import check_line
from hub.config import Settings
from hub.constants import DIGEST_BEGIN, MARKER_END
from hub.timeutil import KST, from_iso, from_ms, to_iso, to_kst

EMPTY = "- 없음"
SECTIONS = ("내게 온 것", "내 담당 변경", "결정·공지", "리스크·질문", "오늘 첫 3개")
SUMMARY_MAX = 120


def digest_since(day: date) -> str:
    """전일 00:00 KST부터. 같은 날 파일은 매 실행 전체 재생성되므로(§10) 아침·저녁 변경분이 모두 담긴다."""
    return to_iso(datetime(day.year, day.month, day.day, tzinfo=KST) - timedelta(days=1))


def _line(row: sqlite3.Row) -> str:
    head, summary = headline_and_summary(row)
    text = head if not summary else f"{head} — {summary}"
    if len(text) > SUMMARY_MAX:
        text = text[: SUMMARY_MAX - 1] + "…"
    ts = row["updated_at"] or row["created_at"]
    hhmm = to_kst(from_iso(ts)).strftime("%H:%M") if ts else "--:--"
    text = text.replace("[", "［").replace("]", "］")
    return f"- {hhmm} {text} — [출처]({row['permalink']})"


def _lines(rows: list[sqlite3.Row]) -> list[str]:
    seen: set[str] = set()
    out = []
    for r in rows:
        if r["permalink"] and r["item_key"] not in seen:
            seen.add(r["item_key"])
            line = _line(r)
            if check_line(line, {r["permalink"]}):  # V3
                out.append(line)
    return out


def _mine_ids(settings: Settings) -> list[str]:
    me = settings.me
    return [v for v in (str(me.clickup_user_id) if me.clickup_user_id else "", me.github_login, me.slack_user_id) if v]


def collect(conn: sqlite3.Connection, settings: Settings, since: str, now: datetime) -> dict[str, list[str]]:
    me = settings.me
    ids = _mine_ids(settings)
    in_period = "COALESCE(updated_at, created_at) >= ? AND permalink IS NOT NULL"

    to_me: list[sqlite3.Row] = []
    if me.slack_user_id:
        to_me += conn.execute(
            f"SELECT * FROM items WHERE source='slack' AND {in_period} AND body LIKE ?",
            (since, f"%<@{me.slack_user_id}>%"),
        ).fetchall()
    if me.github_login and me.github_login != "your-login":
        to_me += conn.execute(
            f"SELECT * FROM items WHERE source='github' AND {in_period} AND lower(body) LIKE ?",
            (since, f"%@{me.github_login.lower()}%"),
        ).fetchall()
    if me.clickup_user_id:
        to_me += conn.execute(
            "SELECT c.* FROM items c JOIN items t ON t.item_key = c.parent_key "
            "WHERE c.source='clickup' AND c.kind='comment' AND c.permalink IS NOT NULL "
            "AND COALESCE(c.updated_at, c.created_at) >= ? AND t.assignee_ids LIKE ? AND c.author_id IS NOT ?",
            (since, f'%"{me.clickup_user_id}"%', str(me.clickup_user_id)),
        ).fetchall()

    assigned: list[sqlite3.Row] = []
    for i in ids:
        assigned += conn.execute(
            f"SELECT * FROM items WHERE kind IN ('task','issue','pr') AND {in_period} AND assignee_ids LIKE ? "
            "ORDER BY updated_at DESC",
            (since, f'%"{i}"%'),
        ).fetchall()

    decision_keys: list[str] = []
    risk_keys: list[str] = []
    sections = {"decisions": decision_keys, "questions": risk_keys, "risks": risk_keys}
    for update in db.wiki_updates_since(conn, since):
        section_keys = sections.get(update["section_id"])
        if section_keys is not None and update["action"] in ("append_entry", "update_entry"):
            section_keys.extend(json.loads(update["item_keys"]))

    def ordered_items(keys: list[str]) -> list[sqlite3.Row]:
        unique_keys = list(dict.fromkeys(keys))
        rows = db.items_by_keys(conn, unique_keys)
        return [rows[key] for key in unique_keys if key in rows]

    decisions = ordered_items(decision_keys)
    risks = ordered_items(risk_keys)
    risks.extend(conn.execute(f"SELECT * FROM items WHERE compile_status='review' AND {in_period}", (since,)))

    first3 = _first_three(conn, ids, to_me, risks, now)
    return {
        "내게 온 것": _lines(to_me),
        "내 담당 변경": _lines(assigned),
        "결정·공지": _lines(decisions),
        "리스크·질문": _lines(risks),
        "오늘 첫 3개": _lines(first3)[:3],
    }


def _first_three(
    conn: sqlite3.Connection,
    ids: list[str],
    to_me: list[sqlite3.Row],
    risks: list[sqlite3.Row],
    now: datetime,
) -> list[sqlite3.Row]:
    """(a) 마감 임박/지연 내 태스크 (b) 나에게 온 미해결 질문 (c) 차단성 이슈 — 결정론적 순서."""
    due: list[tuple[datetime, sqlite3.Row]] = []
    for i in ids:
        for r in conn.execute(
            "SELECT * FROM items WHERE kind='task' AND assignee_ids LIKE ? AND permalink IS NOT NULL",
            (f'%"{i}"%',),
        ):
            raw = json.loads(r["raw_json"] or "{}")
            state = (r["source_state"] or "").lower()
            if raw.get("due_date") and state not in ("closed", "complete", "done"):
                d = from_ms(raw["due_date"])
                if d <= now + timedelta(days=2):
                    due.append((d, r))
    picks = [r for _, r in sorted(due, key=lambda x: (x[0], x[1]["item_key"]))]
    picks += [r for r in to_me if "?" in (r["body_text"] or "")]
    picks += [r for r in risks if re.search(r"장애|차단|block|막힘", f"{r['title']} {r['body_text']}", re.I)]
    return picks


def render(day: date, sections: dict[str, list[str]], generated_at: datetime) -> str:
    out = [DIGEST_BEGIN, f"_생성: {to_kst(generated_at):%Y-%m-%d %H:%M} KST_", ""]
    for name in SECTIONS:
        out += [f"## {name}", *(sections.get(name) or [EMPTY]), ""]
    out.append(MARKER_END)
    return "\n".join(out)


def write(path: Path, day: date, block: str) -> None:
    """digest 블록만 교체. 블록 밖(사람 메모)은 보존."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        text = path.read_text(encoding="utf-8")
        start = text.find(DIGEST_BEGIN)
        end = text.find(MARKER_END, start) if start >= 0 else -1
        if start >= 0 and end >= 0:
            text = text[:start] + block + text[end + len(MARKER_END) :]
        else:
            text = text.rstrip("\n") + "\n\n" + block + "\n"
    else:
        text = f"# 다이제스트 {day.isoformat()}\n\n{block}\n\n## 메모\n"
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def run_digest(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    now: datetime,
    day: date | None = None,
    dry_run: bool = False,
) -> tuple[Path, str]:
    day = day or to_kst(now).date()
    since = digest_since(day)
    block = render(day, collect(conn, settings, since, now), now)
    path = settings.wiki_dir / "05_Daily_Digest" / f"{day.isoformat()}.md"
    if not dry_run:
        write(path, day, block)
    return path, block
