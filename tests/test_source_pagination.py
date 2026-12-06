"""페이지 상한 이후 수집과 반복 응답의 워터마크 보존."""

import sqlite3

import httpx
import pytest

from hub import db
from hub.config import Settings
from hub.http import SourceError
from hub.redaction import Redactor
from hub.sources import clickup, github
from hub.sources.slack import SlackSource
from hub.sync import sync_source
from hub.timeutil import FakeClock, Window, to_ms


@pytest.mark.parametrize("repeat", [False, True])
@pytest.mark.parametrize("source", ["clickup", "github"])
def test_pagination_beyond_old_caps_and_repeated_pages(
    conn: sqlite3.Connection,
    settings: Settings,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    repeat: bool,
) -> None:
    pages = 0
    last = 51 if source == "github" else 21

    def response(request: httpx.Request) -> httpx.Response:
        nonlocal pages
        if request.url.path.endswith("/task"):
            task = {"id": "t1", "date_updated": str(to_ms(clock.now()))}
            return httpx.Response(200, json={"tasks": [task], "last_page": True})
        pages += 1
        assert pages <= last + 1
        item = pages if not repeat else (pages - 1) % 2 + 1
        if source == "github":
            assert int(request.url.params["page"]) == pages
            return httpx.Response(200, json=[{"number": item}] if pages <= last else [])
        if pages > 1:
            previous = (pages - 2) % 2 + 1 if repeat else pages - 1
            assert request.url.params["start_id"] == str(previous)
        comments = [{"id": str(item), "date": str(item)}] if pages <= last else []
        return httpx.Response(200, json={"comments": comments})

    transport = httpx.MockTransport(response)
    if source == "github":
        settings.github.include_commits = False
        monkeypatch.setattr(github, "PER_PAGE", 1)
        src = github.GitHubSource(settings, clock=clock, transport=transport)
    else:
        settings.clickup.list_ids = ["1"]
        monkeypatch.setattr(clickup, "COMMENT_PAGE", 1)
        src = clickup.ClickUpSource(settings, clock=clock, transport=transport)
    scope = src.scopes()[0].scope_id
    old_value = "2026-12-05T00:00:00Z"
    db.cursor_save(
        conn, source=source, scope=scope, value=old_value, state={}, run_id="old", now=clock.now(), status="ok"
    )
    try:
        result = sync_source(conn, src, settings, run_id="test", clock=clock, redactor=Redactor([]))
    finally:
        src.client.close()
    cursor = db.cursor_get(conn, source, scope)
    assert cursor is not None
    if repeat:
        assert result.status == "error" and pages == 3
        assert cursor["cursor_value"] == old_value and db.count_items(conn) == 0
    else:
        assert result.status == "ok" and pages == last + 1
        assert cursor["cursor_value"] != old_value
        assert db.count_items(conn) == last + (source == "clickup")


@pytest.mark.parametrize("repeat", [True, False])
def test_clickup_task_pages_follow_flag_or_full_page_fallback(
    settings: Settings,
    clock: FakeClock,
    repeat: bool,
) -> None:
    settings.clickup.list_ids = ["1"]
    settings.clickup.page_size = 2
    pages = [
        {"tasks": [{"id": "a"}, {"id": "b"}]},
        {"tasks": [{"id": "c"}], "last_page": False},
        {"tasks": [{"id": "a"}, {"id": "b"}]} if repeat else {"tasks": [{"id": "d"}], "last_page": True},
    ]

    def response(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=pages[int(request.url.params["page"])])

    src = clickup.ClickUpSource(settings, clock=clock, transport=httpx.MockTransport(response))
    try:
        records = src.iter_records(src.scopes()[0], Window(start=clock.now(), end=clock.now()), {})
        if repeat:
            with pytest.raises(SourceError):
                list(records)
        else:
            assert [rec.native_id for rec in records] == list("abcd")
    finally:
        src.client.close()


def test_slack_repeated_cursor_stops_paging(settings: Settings, clock: FakeClock) -> None:
    cursors = iter(["first", "second", "first"])

    def response(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"ok": True, "members": [], "response_metadata": {"next_cursor": next(cursors)}}
        )

    src = SlackSource(settings, clock=clock, transport=httpx.MockTransport(response))
    try:
        with pytest.raises(SourceError):
            list(src.paged("users.list", "members"))
    finally:
        src.client.close()
