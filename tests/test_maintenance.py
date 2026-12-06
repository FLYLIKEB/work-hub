import sqlite3

from hub import db
from hub.config import Settings
from hub.maintenance import status
from hub.timeutil import FakeClock


def test_status_prioritizes_disabled_error_then_partial(
    conn: sqlite3.Connection, settings: Settings, clock: FakeClock
) -> None:
    def slack_status() -> str:
        return next(s["status"] for s in status(conn, settings, clock.now())["sources"] if s["source"] == "slack")

    assert slack_status() == "never"
    for state in ("ok", "partial", "error"):
        db.cursor_save(
            conn, source="slack", scope=state, value=None, state={}, run_id="test", now=clock.now(), status=state
        )
        assert slack_status() == state
    settings.slack.enabled = False
    assert slack_status() == "disabled"
