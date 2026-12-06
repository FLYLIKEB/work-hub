"""AC-3 dry-run 불변 · AC-4 멱등 · AC-12 부분 실패 격리."""

from __future__ import annotations

import sqlite3

import httpx

from hub import db
from hub.config import Settings
from hub.constants import EXIT_OK, EXIT_PARTIAL
from hub.redaction import Redactor
from hub.sync import build_sources, exit_code, sync_source
from hub.timeutil import FakeClock


def _sync_all(conn, settings, clock, *, dry_run=False, transports=None):  # noqa: ANN001, ANN202
    red = Redactor(settings.redaction.patterns)
    srcs = build_sources(settings, ["clickup", "github", "slack"], clock=clock, run_id="r", transports=transports)
    return [sync_source(conn, s, settings, run_id="r", clock=clock, redactor=red, dry_run=dry_run) for s in srcs]


def _snapshot(conn: sqlite3.Connection) -> tuple:
    return (
        db.count_items(conn),
        [tuple(r) for r in conn.execute("SELECT * FROM sync_cursors ORDER BY source, scope")],
    )


def test_dry_run_writes_nothing(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    before = _snapshot(conn)
    results = _sync_all(conn, settings, clock, dry_run=True)
    assert _snapshot(conn) == before
    assert sum(r.totals["new"] for r in results) > 0


def test_second_sync_of_same_window_adds_nothing(
    conn: sqlite3.Connection, settings: Settings, clock: FakeClock
) -> None:
    _sync_all(conn, settings, clock)
    first = db.count_items(conn)
    results = _sync_all(conn, settings, clock)
    assert db.count_items(conn) == first
    assert sum(r.totals["new"] + r.totals["changed"] for r in results) == 0


def test_successful_sync_advances_cursor_to_run_start(
    conn: sqlite3.Connection, settings: Settings, clock: FakeClock
) -> None:
    _sync_all(conn, settings, clock)
    values = {r["cursor_value"] for r in conn.execute("SELECT cursor_value FROM sync_cursors")}
    assert values == {"2026-12-06T03:00:00Z"}


def test_github_500_isolated_from_clickup(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    broken = {"github": httpx.MockTransport(lambda _: httpx.Response(500))}
    results = _sync_all(conn, settings, clock, transports=broken)
    cursors = {r["source"]: r for r in conn.execute("SELECT * FROM sync_cursors")}
    assert cursors["clickup"]["cursor_value"] == "2026-12-06T03:00:00Z"
    assert cursors["github"]["cursor_value"] is None and cursors["github"]["last_status"] == "error"
    assert exit_code(results) == EXIT_PARTIAL


def test_all_ok_exit_code_zero(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    assert exit_code(_sync_all(conn, settings, clock)) == EXIT_OK


def test_sync_limit_applies_across_scopes_without_advancing_last_cursor(
    conn: sqlite3.Connection, settings: Settings, clock: FakeClock
) -> None:
    src = build_sources(settings, ["clickup"], clock=clock, run_id="r")[0]
    result = sync_source(conn, src, settings, run_id="r", clock=clock, redactor=Redactor([]), limit=4)
    assert [(s.scope_id, s.fetched, s.status) for s in result.scopes] == [
        ("list:301", 3, "ok"),
        ("list:302", 1, "partial"),
    ]
    assert db.cursor_get(conn, "clickup", "list:302")["cursor_value"] is None


def test_github_exhausted_rate_limit_skips_remaining_repos(
    conn: sqlite3.Connection, settings: Settings, clock: FakeClock
) -> None:
    settings.github.repos.append("example-org/second")
    exhausted = httpx.MockTransport(lambda _: httpx.Response(403, headers={"x-ratelimit-remaining": "0"}))
    src = build_sources(settings, ["github"], clock=clock, run_id="r", transports={"github": exhausted})[0]
    result = sync_source(conn, src, settings, run_id="r", clock=clock, redactor=Redactor([]))
    assert [(s.scope_id, s.status) for s in result.scopes] == [("repo:example-org/api", "partial")]
    assert db.cursor_get(conn, "github", result.scopes[0].scope_id)["cursor_value"] is None


def test_sync_checks_each_fetched_hash_once(conn: sqlite3.Connection, settings: Settings, clock: FakeClock) -> None:
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        results = _sync_all(conn, settings, clock)
    finally:
        conn.set_trace_callback(None)
    fetched = sum(scope.fetched for result in results for scope in result.scopes)
    assert fetched > 0
    assert sum(sql.startswith("SELECT content_hash FROM items") for sql in statements) == fetched
