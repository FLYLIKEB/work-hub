"""Source 프로토콜과 공통 헬퍼 (SPEC §8.1)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol, TypeVar

import httpx

from hub.config import Settings
from hub.http import SourceError, offline_transport
from hub.models import Record, Scope
from hub.timeutil import Window

FIXTURES_DIR = Path(__file__).resolve().parents[3] / "tests" / "fixtures"


_Cursor = TypeVar("_Cursor")


def check_page_progress(seen: set[_Cursor], cursor: _Cursor, source: str) -> None:
    if cursor in seen:
        raise SourceError(f"{source} 페이지 커서 반복", transient=True)
    seen.add(cursor)


def pick_transport(
    settings: Settings, source: str, transport: httpx.BaseTransport | None
) -> httpx.BaseTransport | None:
    """주입된 transport > 오프라인 픽스처 재생 > 실제 네트워크."""
    if transport is not None:
        return transport
    if settings.offline:
        return offline_transport(FIXTURES_DIR, source)
    return None


class Source(Protocol):
    name: str
    backfill_days: int

    def enabled(self) -> bool: ...
    def disabled_reason(self) -> str: ...
    def scopes(self) -> list[Scope]: ...
    def iter_records(self, scope: Scope, window: Window, state: dict[str, Any]) -> Iterator[Record]:
        """state: 스코프별 재개 정보(JSON). 소스가 제자리에서 갱신하면 sync가 저장한다."""
        ...


def clip(s: str | None, n: int) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"
