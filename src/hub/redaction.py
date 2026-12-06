"""시크릿 마스킹 (SPEC S-8, §6.4). 저장·로그 양쪽에서 쓰므로 별도 모듈."""

from __future__ import annotations

import re
from typing import Any


class Redactor:
    def __init__(self, patterns: list[str], replacement: str = "[REDACTED]", enabled: bool = True) -> None:
        self.enabled = enabled
        self.replacement = replacement
        self._res = [re.compile(p) for p in patterns]

    def text(self, s: str) -> str:
        if not self.enabled or not s:
            return s
        for r in self._res:
            s = r.sub(self.replacement, s)
        return s

    def obj(self, value: Any) -> Any:
        """dict/list/str 재귀 마스킹."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {k: self.obj(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.obj(v) for v in value]
        return value

    def contains_secret(self, s: str) -> bool:
        return any(r.search(s) for r in self._res)
