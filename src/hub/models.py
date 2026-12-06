"""경계·내부 데이터 모델 (SPEC §8.1, §9.3)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

_PAGE_RE = re.compile(r"^[0-9A-Za-z_]+(/[0-9A-Za-z_\-가-힣]+)+$")


class Scope(BaseModel):
    source: str
    scope_id: str  # 'list:456', 'repo:owner/name', 'channel:C123'
    label: str
    meta: dict[str, Any] = {}


class Record(BaseModel):
    """소스 정규화 결과 (DB 매핑 전)."""

    source: str
    kind: str
    native_id: str
    parent_key: str | None = None
    container_id: str | None = None
    container_name: str | None = None
    title: str = ""
    author_id: str | None = None
    author_name: str | None = None
    body: str = ""
    body_text: str = ""
    body_format: str = "text"
    permalink: str | None = None
    url_origin: Literal["api", "constructed"] = "constructed"
    assignee_ids: list[str] = []
    source_state: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    raw: dict[str, Any] = {}

    @property
    def item_key(self) -> str:
        return f"{self.source}:{self.kind}:{self.native_id}"


WikiSection = Literal["status", "decisions", "questions", "risks", "tasks", "notes"]
WikiKind = Literal["decision", "task", "risk", "fact", "question", "update"]


class WikiEntry(BaseModel):
    page: str
    section: WikiSection
    kind: WikiKind
    headline: str = Field(max_length=80)
    summary: str = Field(max_length=300)
    item_keys: list[str] = Field(min_length=1)
    owners: list[str] = []
    confidence: float = Field(ge=0, le=1)
    needs_review: bool = False

    @field_validator("page")
    @classmethod
    def _safe_page(cls, v: str) -> str:
        if ".." in v or v.startswith("/") or not _PAGE_RE.match(v):
            raise ValueError(f"허용되지 않는 page 경로: {v!r}")
        return v


class ClassifierOutput(BaseModel):
    wiki_entries: list[WikiEntry]
