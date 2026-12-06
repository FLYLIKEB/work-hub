"""동기화 엔진: 스코프 루프 · 워터마크 · upsert · 실패 격리 · dry-run (SPEC §8.2, §11.2)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx

from hub import db
from hub.config import Settings
from hub.constants import (
    EXIT_FATAL,
    EXIT_OK,
    EXIT_PARTIAL,
    STATUS_DISABLED,
    STATUS_ERROR,
    STATUS_OK,
    STATUS_PARTIAL,
)
from hub.http import RateLimitExhausted, SourceError
from hub.logging import get_logger
from hub.models import Record
from hub.redaction import Redactor
from hub.sources.base import Source
from hub.sources.clickup import ClickUpSource
from hub.sources.github import GitHubSource
from hub.sources.slack import SlackSource
from hub.timeutil import Clock, Window, compute_window, to_iso

ApiSource = ClickUpSource | GitHubSource | SlackSource
SOURCE_CLASSES: dict[str, type[ApiSource]] = {"clickup": ClickUpSource, "github": GitHubSource, "slack": SlackSource}


@dataclass
class ScopeResult:
    scope_id: str
    label: str
    window: Window | None = None
    fetched: int = 0
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    status: str = STATUS_OK
    error: str | None = None


@dataclass
class SourceResult:
    source: str
    status: str = STATUS_OK
    reason: str | None = None
    fatal: bool = False
    scopes: list[ScopeResult] = field(default_factory=list)

    @property
    def totals(self) -> dict[str, int]:
        keys = ("fetched", "new", "changed", "unchanged")
        return {k: sum(getattr(s, k) for s in self.scopes) for k in keys}


def build_sources(
    settings: Settings,
    names: list[str],
    *,
    clock: Clock,
    run_id: str,
    transports: dict[str, httpx.BaseTransport] | None = None,
) -> list[ApiSource]:
    transports = transports or {}
    return [SOURCE_CLASSES[n](settings, clock=clock, run_id=run_id, transport=transports.get(n)) for n in names]


def sync_source(
    conn: sqlite3.Connection,
    src: Source,
    settings: Settings,
    *,
    run_id: str,
    clock: Clock,
    redactor: Redactor,
    dry_run: bool = False,
    since: timedelta | None = None,
    full: bool = False,
    limit: int | None = None,
    scope_filter: str | None = None,
) -> SourceResult:
    log = get_logger("hub.sync", run_id=run_id, source=src.name)
    result = SourceResult(source=src.name)
    if not src.enabled():
        result.status, result.reason = STATUS_DISABLED, src.disabled_reason()
        return result

    run_started = clock.now()
    try:
        scopes = src.scopes()
    except SourceError as e:
        log.error("sync.error", extra={"stage": "scopes", "error": str(e), "transient": e.transient})
        result.status, result.reason, result.fatal = STATUS_ERROR, str(e), not e.transient
        return result
    if scope_filter:
        scopes = [s for s in scopes if scope_filter in (s.scope_id, s.label)]

    remaining = limit
    for scope in scopes:
        sr = ScopeResult(scope_id=scope.scope_id, label=scope.label)
        result.scopes.append(sr)
        cur = db.cursor_get(conn, src.name, scope.scope_id)
        state: dict[str, Any] = _load_state(cur)
        if since is not None:
            sr.window = Window(start=run_started - since, end=run_started)
        else:
            cursor_value = None if full or cur is None else cur["cursor_value"]
            sr.window = compute_window(cursor_value, run_started, src.backfill_days, settings.general.overlap_minutes)
        log.info("sync.scope.start", extra={"scope": scope.scope_id})
        limited = False
        try:
            records = src.iter_records(scope, sr.window, state)
            rows, limited = _collect_rows(conn, records, sr, clock, redactor, remaining)
            if not dry_run:
                with db.transaction(conn):  # 스코프 단위 커밋
                    for row in rows:
                        db.upsert_item(conn, row)
                    db.cursor_save(
                        conn,
                        source=src.name,
                        scope=scope.scope_id,
                        value=None if limited else to_iso(run_started),  # 성공 시에만 전진
                        state=state,
                        run_id=run_id,
                        now=clock.now(),
                        status=STATUS_PARTIAL if limited else STATUS_OK,
                    )
            if limited:
                sr.status = STATUS_PARTIAL
        except RateLimitExhausted as e:
            sr.status, sr.error = STATUS_PARTIAL, str(e)
            _save_failure(conn, src.name, scope.scope_id, state, run_id, clock, STATUS_PARTIAL, str(e), dry_run)
            log.warning("sync.error", extra={"scope": scope.scope_id, "error": str(e)})
            break  # 한도 소진: 이 소스는 다음 실행에 맡긴다
        except SourceError as e:
            sr.status, sr.error = STATUS_ERROR, str(e)
            result.fatal = result.fatal or not e.transient
            _save_failure(conn, src.name, scope.scope_id, state, run_id, clock, STATUS_ERROR, str(e), dry_run)
            log.error("sync.error", extra={"scope": scope.scope_id, "error": str(e), "transient": e.transient})
        if remaining is not None:
            remaining -= sr.fetched
        log.info("sync.scope.end", extra={"scope": scope.scope_id, "count": sr.fetched, "status": sr.status})
        if limited:
            break

    statuses = {s.status for s in result.scopes}
    if result.scopes and statuses == {STATUS_ERROR}:
        result.status = STATUS_ERROR
    elif statuses - {STATUS_OK}:
        result.status = STATUS_PARTIAL
    return result


def _collect_rows(
    conn: sqlite3.Connection,
    records: Iterator[Record],
    result: ScopeResult,
    clock: Clock,
    redactor: Redactor,
    limit: int | None,
) -> tuple[list[dict[str, Any]], bool]:
    rows = []
    for record in records:
        row = db.prepare_row(record, now=clock.now(), redactor=redactor)
        change = db.item_change(conn, row)
        setattr(result, change, getattr(result, change) + 1)
        result.fetched += 1
        rows.append(row)
        if limit is not None and result.fetched >= limit:
            return rows, True
    return rows, False


def _load_state(cur: sqlite3.Row | None) -> dict[str, Any]:
    return json.loads(cur["state"]) if cur and cur["state"] else {}


def _save_failure(
    conn: sqlite3.Connection,
    source: str,
    scope: str,
    state: dict[str, Any],
    run_id: str,
    clock: Clock,
    status: str,
    error: str,
    dry_run: bool,
) -> None:
    if dry_run:
        return
    with db.transaction(conn):
        db.cursor_save(
            conn,
            source=source,
            scope=scope,
            value=None,  # 워터마크 불변
            state=state,
            run_id=run_id,
            now=clock.now(),
            status=status,
            error=error[:500],
        )


def exit_code(results: list[SourceResult]) -> int:
    """§11.4/§13.2: 모든 활성 소스가 치명 오류면 1, 일부 실패면 2."""
    active = [r for r in results if r.status != STATUS_DISABLED]
    failed = [r for r in active if r.status in (STATUS_ERROR, STATUS_PARTIAL)]
    if active and all(r.fatal for r in active):
        return EXIT_FATAL
    return EXIT_PARTIAL if failed else EXIT_OK


def format_result(r: SourceResult) -> list[str]:
    if r.status == STATUS_DISABLED:
        return [f"[{r.source}] skipped ({r.reason})"]
    if not r.scopes and r.reason:
        return [f"[{r.source}] error: {r.reason}"]
    lines = []
    for s in r.scopes:
        w = f"{to_iso(s.window.start)}..{to_iso(s.window.end)}" if s.window else "-"
        lines.append(f"[{r.source}] scope={s.scope_id} ({s.label}) window={w}")
        tail = f"  status={s.status}" + (f" error={s.error}" if s.error else "")
        lines.append(
            f"  fetched {s.fetched}  new {s.new}  changed {s.changed}  unchanged {s.unchanged}  "
            f"would_upsert {s.new + s.changed}{tail}"
        )
    return lines


def reconcile_source(
    conn: sqlite3.Connection,
    src: Source,
    *,
    clock: Clock,
    dry_run: bool,
) -> tuple[int, int]:
    """backfill 기간을 다시 읽어, 그 기간 DB 항목 중 소스에 없는 것을 source_state='missing'으로 표시만 한다.

    삭제하지 않는다(위키·원문 보존). 반환: (확인한 항목 수, missing 표시 수)
    """
    now = clock.now()
    window = Window(start=now - timedelta(days=src.backfill_days), end=now)
    seen: set[str] = set()
    for scope in src.scopes():
        for rec in src.iter_records(scope, window, {}):
            seen.add(rec.item_key)
    rows = conn.execute(
        "SELECT item_key FROM items WHERE source=? AND COALESCE(created_at, updated_at) >= ? "
        "AND COALESCE(source_state, '') <> 'missing'",
        (src.name, to_iso(window.start)),
    ).fetchall()
    missing = [r[0] for r in rows if r[0] not in seen]
    if missing and not dry_run:
        with db.transaction(conn):
            for k in missing:
                conn.execute(
                    "UPDATE items SET source_state='missing', raw_json=json_set(COALESCE(raw_json,'{}'), "
                    "'$._missing_at', ?) WHERE item_key=?",
                    (to_iso(now), k),
                )
    return len(rows), len(missing)


def rebuild_index(conn: sqlite3.Connection) -> None:
    with db.transaction(conn):
        db.rebuild_fts(conn)


__all__ = ["STATUS_PARTIAL", "build_sources", "exit_code", "format_result", "rebuild_index", "sync_source"]
