"""backup · purge · reindex · status (SPEC §11.1, §11.5, S-9)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from hub import db
from hub.config import Settings
from hub.constants import SOURCES
from hub.timeutil import from_iso, to_iso, to_kst


def backup(conn: sqlite3.Connection, settings: Settings, now: datetime, out: Path | None = None) -> Path:
    out = out or settings.data_dir / "backups" / f"hub-{now:%Y%m%dT%H%M%SZ}.db"
    db.backup_to(conn, out)
    with db.transaction(conn):
        db.meta_set(conn, "last_backup_at", to_iso(now))
    return out


@dataclass
class PurgeResult:
    candidates: int
    deleted: int
    backup_path: Path | None


def purge(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    now: datetime,
    older_than: timedelta,
    source: str | None,
    dry_run: bool,
    yes: bool,
) -> PurgeResult:
    """--yes 없이는 아무것도 지우지 않는다. 삭제 전 자동 백업. 위키 파일은 건드리지 않는다."""
    before = to_iso(now - older_than)
    n = db.purge_candidates(conn, before, source)
    if dry_run or not yes or n == 0:
        return PurgeResult(n, 0, None)
    path = backup(conn, settings, now)
    with db.transaction(conn):
        deleted = db.purge_items(conn, before, source)
        db.rebuild_fts(conn)
    return PurgeResult(n, deleted, path)


def reindex(conn: sqlite3.Connection) -> None:
    with db.transaction(conn):
        db.rebuild_fts(conn)


def next_run(settings: Settings, now: datetime) -> datetime | None:
    cfg = settings.launchd
    k = to_kst(now)
    for days in range(0, 8):
        d = k + timedelta(days=days)
        if cfg.weekdays_only and d.weekday() >= 5:
            continue
        for hm in (cfg.morning, cfg.evening):
            h, m = (int(x) for x in hm.split(":"))
            cand = d.replace(hour=h, minute=m, second=0, microsecond=0)
            if cand > k:
                return cand
    return None


def status(conn: sqlite3.Connection, settings: Settings, now: datetime) -> dict[str, Any]:
    enabled = {"clickup": settings.clickup.enabled, "github": settings.github.enabled, "slack": settings.slack.enabled}
    rows = db.all_cursors(conn)
    nxt = next_run(settings, now)
    sources = []
    for s in SOURCES:
        cur = [r for r in rows if r["source"] == s]
        oks = [r["cursor_value"] for r in cur if r["cursor_value"]]
        last_ok = max(oks) if oks else None
        statuses = {r["last_status"] for r in cur}
        state = (
            "disabled"
            if not enabled[s]
            else (
                "error" if "error" in statuses else ("partial" if "partial" in statuses else ("ok" if cur else "never"))
            )
        )
        sources.append(
            {
                "source": s,
                "scopes": len(cur),
                "last_success": last_ok,
                "status": state,
                "next_run": to_iso(nxt) if nxt and enabled[s] else None,
            }
        )
    wiki = settings.wiki_dir
    pages = (
        [p for p in wiki.rglob("*.md") if not any(part.startswith((".", "_")) for part in p.relative_to(wiki).parts)]
        if wiki.exists()
        else []
    )
    review = conn.execute("SELECT COUNT(*) FROM items WHERE compile_status='review'").fetchone()[0]
    return {
        "sources": sources,
        "items": db.count_items(conn),
        "pending_compile": db.count_pending(conn),
        "wiki_pages": len(pages),
        "quarantined": review,
        "last_backup_at": db.meta_get(conn, "last_backup_at"),
    }


def is_fresh(report: dict[str, Any], max_age: timedelta, now: datetime) -> bool:
    """활성 소스 모두가 max_age 안에 성공했는가."""
    for s in report["sources"]:
        if s["status"] == "disabled":
            continue
        if not s["last_success"] or now - from_iso(s["last_success"]) > max_age:
            return False
    return True


def format_status(report: dict[str, Any], now: datetime) -> str:
    def kst(iso: str | None) -> str:
        return f"{to_kst(from_iso(iso)):%Y-%m-%d %H:%M} KST" if iso else "—"

    lines = [f"{'소스':<10}{'스코프':>6}   {'마지막 성공':<22} {'상태':<9} 다음 예정"]
    for s in report["sources"]:
        nxt = "—"
        if s["next_run"]:
            n = to_kst(from_iso(s["next_run"]))
            nxt = ("오늘 " if n.date() == to_kst(now).date() else f"{n:%m-%d} ") + f"{n:%H:%M}"
        lines.append(f"{s['source']:<10}{s['scopes']:>6}   {kst(s['last_success']):<22} {s['status']:<9} {nxt}")
    lines.append(
        f"items {report['items']:,} · 미컴파일 {report['pending_compile']:,} · "
        f"위키 페이지 {report['wiki_pages']} · 격리 {report['quarantined']}"
    )
    lines.append(f"마지막 백업 {kst(report['last_backup_at'])}")
    return "\n".join(lines)
