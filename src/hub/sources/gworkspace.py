"""Google Workspace — Stage 2 슬롯 (SPEC §8.6). Stage 1에서는 구현하지 않는다."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from hub.config import Settings
from hub.models import Record, Scope
from hub.timeutil import Window


class GWorkspaceSource:
    name = "gworkspace"
    backfill_days = 0

    def __init__(self, settings: Settings, **_: Any) -> None:
        self.settings = settings

    def enabled(self) -> bool:
        return False

    def disabled_reason(self) -> str:
        return "Stage 2"

    def scopes(self) -> list[Scope]:
        raise NotImplementedError("Google Workspace는 Stage 2에서 구현한다")

    def iter_records(self, scope: Scope, window: Window, state: dict[str, Any]) -> Iterator[Record]:
        raise NotImplementedError("Google Workspace는 Stage 2에서 구현한다")
