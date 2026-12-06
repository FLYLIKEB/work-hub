"""ReadOnlyClient 재시도·레이트리밋 (주입 시계 — 실제 대기 없음)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from hub.http import RateLimitExhausted, ReadOnlyClient, SourceError, offline_transport, safe_url
from hub.timeutil import FakeClock


def _client(responses: list[httpx.Response], clock: FakeClock, *, source: str = "t", **kw: object) -> ReadOnlyClient:
    it = iter(responses)
    return ReadOnlyClient(source=source, clock=clock, transport=httpx.MockTransport(lambda _: next(it)), **kw)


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


@pytest.mark.parametrize("status", [403, 429])
def test_github_ratelimit_zero_raises_exhausted_without_sleep(clock: FakeClock, status: int) -> None:
    resp = httpx.Response(status, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "9999999999"})
    with pytest.raises(RateLimitExhausted) as error:
        _client([resp], clock, source="github").get("https://api.test/x")
    assert clock.slept == []
    assert error.value.status == status


def test_clickup_retries_429_with_no_remaining_requests(clock: FakeClock) -> None:
    resp = httpx.Response(429, headers={"x-ratelimit-remaining": "0", "retry-after": "2"})
    client = _client([resp, _ok()], clock, source="clickup")
    assert client.get_json("https://api.test/x") == {"ok": True}
    assert clock.slept == [2]


@pytest.mark.parametrize(("source", "first"), [("github", 1), ("clickup", 0)])
def test_offline_transport_uses_source_page_numbering(tmp_path: Path, source: str, first: int) -> None:
    folder = tmp_path / source
    folder.mkdir()
    (folder / "items.json").write_text('["first"]')
    (folder / f"items.page{first + 1}.json").write_text('["second"]')
    with httpx.Client(transport=offline_transport(tmp_path, source)) as client:
        assert client.get("https://api.test/items", params={"page": first}).json() == ["first"]
        assert client.get("https://api.test/items", params={"page": first + 1}).json() == ["second"]
        empty = [] if source == "github" else {"tasks": [], "last_page": True}
        assert client.get("https://api.test/items", params={"page": first + 2}).json() == empty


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
