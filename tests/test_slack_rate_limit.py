"""AC-7: Slack 429 Retry-After 준수 (주입 시계로 2초, 실제 대기 없음)."""

from __future__ import annotations

import httpx

from hub.config import Settings
from hub.sources.slack import SlackSource
from hub.timeutil import FakeClock


def test_slack_429_retry_after_is_honored(settings: Settings, clock: FakeClock) -> None:
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        return httpx.Response(200, json={"ok": True, "user_id": "U1", "url": "https://example.slack.com/"})

    src = SlackSource(settings, clock=clock, transport=httpx.MockTransport(handler))
    assert src.call("auth.test")["ok"] is True
    assert clock.slept == [2.0] and len(calls) == 2


def test_slack_api_error_invalid_auth_is_fatal(settings: Settings, clock: FakeClock) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"ok": False, "error": "invalid_auth"}))
    src = SlackSource(settings, clock=clock, transport=transport)
    try:
        src.call("auth.test")
    except Exception as e:  # noqa: BLE001
        assert getattr(e, "transient", None) is False
    else:
        raise AssertionError("invalid_auth가 예외를 내지 않음")
