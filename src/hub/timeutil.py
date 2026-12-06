"""시각 변환·워터마크 계산. DB는 UTC ISO8601(Z), 표시는 Asia/Seoul (SPEC §7.4)."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel

KST = ZoneInfo("Asia/Seoul")


class Clock(Protocol):
    def now(self) -> datetime: ...
    def sleep(self, seconds: float) -> None: ...
    def monotonic(self) -> float: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def monotonic(self) -> float:
        return time.monotonic()


class FakeClock:
    """테스트용: sleep은 시간을 전진시키고 기록만 한다."""

    def __init__(self, now: datetime | None = None) -> None:
        self._now = now or datetime(2026, 12, 7, 0, 30, tzinfo=UTC)
        self._mono = 1000.0
        self.slept: list[float] = []

    def now(self) -> datetime:
        return self._now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self._now += timedelta(seconds=seconds)
        self._mono += seconds

    def monotonic(self) -> float:
        return self._mono


class Window(BaseModel):
    start: datetime
    end: datetime


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("naive datetime 금지")
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_iso(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"timezone 없는 시각: {s}")
    return dt.astimezone(UTC)


def from_ms(ms: str | int) -> datetime:
    """ClickUp: unix 밀리초."""
    return datetime.fromtimestamp(int(ms) / 1000, UTC)


def to_ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def from_slack_ts(ts: str) -> datetime:
    """Slack: '초.마이크로초' 문자열."""
    return datetime.fromtimestamp(float(ts), UTC)


def to_slack_ts(dt: datetime) -> str:
    return f"{dt.timestamp():.6f}"


def to_kst(dt: datetime) -> datetime:
    return dt.astimezone(KST)


def parse_duration(s: str) -> timedelta:
    """'7d' / '26h' / '30m' → timedelta."""
    unit = s[-1]
    n = int(s[:-1])
    if unit == "d":
        return timedelta(days=n)
    if unit == "h":
        return timedelta(hours=n)
    if unit == "m":
        return timedelta(minutes=n)
    raise ValueError(f"지원하지 않는 기간 형식: {s} (예: 7d, 26h, 30m)")


def compute_window(
    cursor_value: str | None,
    run_started_at: datetime,
    backfill_days: int,
    overlap_minutes: int,
) -> Window:
    """SPEC §8.2: 시작=커서(없으면 backfill) - 겹침, 끝=실행 시작 시각.

    커서가 미래(시계 오류)면 backfill 기준으로 되돌린다.
    """
    start = from_iso(cursor_value) if cursor_value else run_started_at - timedelta(days=backfill_days)
    if start > run_started_at:
        start = run_started_at - timedelta(days=backfill_days)
    return Window(start=start - timedelta(minutes=overlap_minutes), end=run_started_at)
