from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from hub.timeutil import compute_window, from_ms, from_slack_ts, parse_duration, to_iso, to_slack_ts

RUN = datetime(2026, 12, 7, 0, 30, tzinfo=UTC)


def test_window_empty_cursor_uses_backfill_minus_overlap() -> None:
    w = compute_window(None, RUN, backfill_days=30, overlap_minutes=10)
    assert w.start == RUN - timedelta(days=30, minutes=10) and w.end == RUN


def test_window_with_cursor_subtracts_overlap() -> None:
    w = compute_window("2026-12-06T12:00:00Z", RUN, backfill_days=30, overlap_minutes=10)
    assert to_iso(w.start) == "2026-12-06T11:50:00Z"


def test_window_future_cursor_falls_back_to_backfill() -> None:
    w = compute_window("2027-01-01T00:00:00Z", RUN, backfill_days=7, overlap_minutes=10)
    assert w.start == RUN - timedelta(days=7, minutes=10)


def test_window_overlap_reaches_before_previous_run() -> None:
    prev = compute_window(None, RUN - timedelta(hours=10), 1, 10).end
    w = compute_window(to_iso(prev), RUN, 1, 10)
    assert w.start < prev


def test_conversions_roundtrip() -> None:
    assert to_iso(from_ms("1765000000000")) == "2025-12-06T05:46:40Z"
    assert to_slack_ts(from_slack_ts("1765000000.000100")) == "1765000000.000100"


def test_to_iso_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        to_iso(datetime(2026, 1, 1))  # noqa: DTZ001


@pytest.mark.parametrize(("s", "expected"), [("7d", timedelta(days=7)), ("26h", timedelta(hours=26))])
def test_parse_duration(s: str, expected: timedelta) -> None:
    assert parse_duration(s) == expected
