"""유일한 외부 호출 통로. GET/HEAD만 정의한다 (SPEC S-2, §8.1).

post/put/patch/delete/request 메서드는 의도적으로 존재하지 않는다. tests/test_writeless.py가 AST로 강제.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from hub.logging import get_logger
from hub.timeutil import Clock, SystemClock

RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_RETRIES = 5
_SENSITIVE_PARAMS = {"token", "code", "access_token", "client_secret"}


class SourceError(Exception):
    def __init__(self, message: str, *, transient: bool, status: int | None = None) -> None:
        super().__init__(message)
        self.transient = transient
        self.status = status


class RateLimitExhausted(SourceError):
    """GitHub x-ratelimit-remaining: 0 → 기다리지 않고 partial 종료."""

    def __init__(self, message: str, *, status: int = 403) -> None:
        super().__init__(message, transient=True, status=status)


def safe_url(url: str) -> str:
    """로그용 URL: token/code 쿼리 파라미터 제거 (S-10)."""
    parts = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(parts.query) if k.lower() not in _SENSITIVE_PARAMS]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), ""))


class ReadOnlyClient:
    def __init__(
        self,
        *,
        source: str,
        headers: dict[str, str] | None = None,
        min_interval_s: float = 0.0,
        clock: Clock | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
        run_id: str | None = None,
    ) -> None:
        self.source = source
        self.clock = clock or SystemClock()
        self.min_interval_s = min_interval_s
        self._last: dict[str, float] = {}
        self._log = get_logger("hub.http", run_id=run_id, source=source)
        self._client = httpx.Client(
            headers=headers or {},
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        return self._send("GET", url, params=params, headers=headers, timeout=timeout)

    def head(self, url: str, **kw: Any) -> httpx.Response:
        return self._send("HEAD", url, **kw)

    def get_json(self, url: str, **kw: Any) -> Any:
        resp = self.get(url, **kw)
        ctype = resp.headers.get("content-type", "")
        if "json" not in ctype:
            raise SourceError(f"JSON이 아닌 응답: {ctype or 'unknown'}", transient=False, status=resp.status_code)
        try:
            return resp.json()
        except json.JSONDecodeError as e:
            raise SourceError("잘못된 JSON 응답", transient=False, status=resp.status_code) from e

    # ------------------------------------------------------------------ 내부

    def _throttle(self, key: str) -> None:
        if self.min_interval_s <= 0:
            return
        last = self._last.get(key)
        if last is not None:
            wait = self.min_interval_s - (self.clock.monotonic() - last)
            if wait > 0:
                self.clock.sleep(wait)
        self._last[key] = self.clock.monotonic()

    def _send(self, method: str, url: str, **kw: Any) -> httpx.Response:
        params = kw.get("params")
        key = urlsplit(url).path  # 메서드(엔드포인트) 단위 간격
        for attempt in range(MAX_RETRIES + 1):
            self._throttle(key)
            try:
                send = self._client.get if method == "GET" else self._client.head
                resp = send(
                    url,
                    params=params,
                    headers=kw.get("headers"),
                    timeout=kw.get("timeout") or httpx.USE_CLIENT_DEFAULT,
                )
            except httpx.TransportError as e:
                if attempt >= MAX_RETRIES:
                    raise SourceError(f"연결 실패: {type(e).__name__}", transient=True) from e
                self._backoff(attempt, None, url, "transport")
                continue

            if (
                self.source == "github"
                and resp.status_code in (403, 429)
                and resp.headers.get("x-ratelimit-remaining") == "0"
            ):
                raise RateLimitExhausted(f"rate limit exhausted ({safe_url(url)})", status=resp.status_code)
            if resp.status_code in RETRY_STATUS:
                if attempt >= MAX_RETRIES:
                    raise SourceError(
                        f"HTTP {resp.status_code} 재시도 상한 초과", transient=True, status=resp.status_code
                    )
                self._backoff(attempt, resp.headers.get("retry-after"), url, str(resp.status_code))
                continue
            if resp.status_code in (401, 403, 404):
                raise SourceError(
                    f"HTTP {resp.status_code} ({safe_url(url)})", transient=False, status=resp.status_code
                )
            if resp.status_code >= 400:
                raise SourceError(f"HTTP {resp.status_code}", transient=False, status=resp.status_code)
            return resp
        raise AssertionError("unreachable")

    def _backoff(self, attempt: int, retry_after: str | None, url: str, reason: str) -> None:
        if retry_after and retry_after.strip().isdigit():
            wait = float(retry_after)
        else:
            wait = min(2**attempt + random.uniform(0, 1), 60.0)
        self._log.info("sync.retry", extra={"url": safe_url(url), "reason": reason, "wait_s": round(wait, 2)})
        self.clock.sleep(wait)


# ---------------------------------------------------------------------- 오프라인 재생


def offline_transport(fixtures_dir: Path, source: str) -> httpx.MockTransport:
    """HUB_OFFLINE=1 / --offline: tests/fixtures/{source}/{경로}.json 재생. 네트워크 0회.

    파일명 규칙: URL 경로에서 앞 '/'를 떼고 '/'→'__'. 예) /api/v2/team → api__v2__team.json
    첫 페이지(GitHub 1, ClickUp 0)는 기본 파일, 이후는 '{이름}.page{n}.json'(없으면 빈 응답).
    """
    base = fixtures_dir / source

    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.lstrip("/").replace("/", "__") or "root"
        page = request.url.params.get("page")
        first_page = "1" if source == "github" else "0"
        if page and page != first_page:
            path = base / f"{name}.page{page}.json"
            if not path.exists():
                return httpx.Response(200, json=[] if source == "github" else {"tasks": [], "last_page": True})
        else:
            path = base / f"{name}.json"
        if not path.exists():
            return httpx.Response(404, json={"error": "fixture_not_found", "path": name})
        return httpx.Response(200, content=path.read_bytes(), headers={"content-type": "application/json"})

    return httpx.MockTransport(handler)
