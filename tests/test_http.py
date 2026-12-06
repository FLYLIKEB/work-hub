"""ReadOnlyClient 재시도·레이트리밋 (주입 시계 — 실제 대기 없음)."""

from __future__ import annotations

import httpx
import pytest

from hub.http import RateLimitExhausted, ReadOnlyClient, SourceError, safe_url
from hub.timeutil import FakeClock


def _client(responses: list[httpx.Response], clock: FakeClock, **kw: object) -> ReadOnlyClient:
    it = iter(responses)
    return ReadOnlyClient(source="t", clock=clock, transport=httpx.MockTransport(lambda _: next(it)), **kw)


def _ok() -> httpx.Response:
    return httpx.Response(200, json={"ok": True})


def test_5xx_then_success_retries(clock: FakeClock) -> None:
    c = _client([httpx.Response(503), _ok()], clock)
    assert c.get_json("https://api.test/x") == {"ok": True}
    assert len(clock.slept) == 1


def test_retry_cap_raises_transient(clock: FakeClock) -> None:
    c = _client([httpx.Response(500)] * 10, clock)
    with pytest.raises(SourceError) as e:
        c.get("https://api.test/x")
    assert e.value.transient and len(clock.slept) == 5


def test_401_is_not_transient(clock: FakeClock) -> None:
    with pytest.raises(SourceError) as e:
        _client([httpx.Response(401)], clock).get("https://api.test/x")
    assert e.value.transient is False and e.value.status == 401


def test_github_ratelimit_zero_raises_exhausted_without_sleep(clock: FakeClock) -> None:
    resp = httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "9999999999"})
    with pytest.raises(RateLimitExhausted):
        _client([resp], clock).get("https://api.test/x")
    assert clock.slept == []


def test_invalid_json_is_not_transient(clock: FakeClock) -> None:
    resp = httpx.Response(200, content=b"{bad", headers={"content-type": "application/json"})
    with pytest.raises(SourceError) as e:
        _client([resp], clock).get_json("https://api.test/x")
    assert e.value.transient is False


def test_non_json_content_type_rejected(clock: FakeClock) -> None:
    with pytest.raises(SourceError):
        _client([httpx.Response(200, text="<html>")], clock).get_json("https://api.test/x")


def test_min_interval_throttles_same_endpoint(clock: FakeClock) -> None:
    c = _client([_ok(), _ok()], clock, min_interval_s=0.65)
    c.get("https://api.test/x")
    c.get("https://api.test/x")
    assert clock.slept == [pytest.approx(0.65)]


def test_safe_url_strips_token_params() -> None:
    assert "token" not in safe_url("https://a.test/p?token=abc&page=2")
