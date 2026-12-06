"""LLM 없이 동작하는 추출형 컴파일러 (SPEC §9.6). 창작이 없으므로 환각 0."""

from __future__ import annotations

import re
import sqlite3

from hub.constants import INBOX_PAGE
from hub.models import WikiEntry, WikiKind, WikiSection
from hub.timeutil import from_iso, to_kst

SECTION_RULES: list[tuple[WikiSection, re.Pattern[str]]] = [
    ("decisions", re.compile(r"결정|확정|하기로|로 변경")),
    ("questions", re.compile(r"\?|질문|확인 필요|미정")),
    ("risks", re.compile(r"장애|에러|실패|리스크")),
    ("tasks", re.compile(r"TODO|할 일|까지")),
]
KIND_FOR_SECTION: dict[WikiSection, WikiKind] = {
    "decisions": "decision",
    "questions": "question",
    "risks": "risk",
    "tasks": "task",
    "status": "update",
    "notes": "fact",
}

COMMENT_KINDS = {"comment", "issue_comment", "review_comment", "reply"}

_MD_LINK = re.compile(r"\[([^\]]*)\]\((?:https?://)[^)]*\)")
_URL = re.compile(r"https?://\S+")
_SENTENCE_END = re.compile(r"(?<=[.!?。])\s|\n")


def strip_links(s: str) -> str:
    """요약문에는 URL을 두지 않는다 — 링크는 퍼머링크로만 붙는다 (V2/V3)."""
    s = _MD_LINK.sub(r"\1", s)
    s = _URL.sub("", s)
    s = s.replace("](", "] (").replace("**", "").replace("`", "")
    return re.sub(r"\s+", " ", s).strip()


def first_sentence(s: str) -> str:
    return _SENTENCE_END.split(s.strip(), maxsplit=1)[0].strip()


def clip_sentence(s: str, n: int) -> str:
    """n자 이내, 가능하면 문장 경계에서 자른다."""
    if len(s) <= n:
        return s
    cut = s[:n]
    idx = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    if idx >= n // 2:
        return cut[: idx + 1].strip()
    return cut[: n - 1].rstrip() + "…"


def assign_page(row: sqlite3.Row, projects: dict[str, list[str]]) -> str:
    hay = " ".join(x for x in (row["container_name"], row["title"], row["body_text"]) if x).lower()
    for page, keywords in projects.items():
        if any(k.lower() in hay for k in keywords):
            return page
    return INBOX_PAGE


def assign_section(text: str) -> WikiSection:
    for section, pattern in SECTION_RULES:
        if pattern.search(text):
            return section
    return "status"


def headline_and_summary(row: sqlite3.Row) -> tuple[str, str]:
    title = strip_links(row["title"] or "")
    body = strip_links(row["body_text"] or "")
    if title:
        headline = clip_sentence(title, 80)
        summary = clip_sentence(body, 300)
    else:
        first = first_sentence(body)
        headline = clip_sentence(first or body, 80)
        rest = body[len(first) :].strip()
        summary = clip_sentence(rest, 300)
    return headline or "(내용 없음)", summary


def extract(rows: list[sqlite3.Row], projects: dict[str, list[str]]) -> list[WikiEntry]:
    entries: list[WikiEntry] = []
    for row in rows:
        headline, summary = headline_and_summary(row)
        # 댓글·답글의 title은 부모에서 온 합성값 → 섹션은 본문으로만 판정
        basis = row["body_text"] if row["kind"] in COMMENT_KINDS else f"{row['title']} {row['body_text']}"
        section = assign_section(basis)
        page = assign_page(row, projects)
        if page == INBOX_PAGE:
            section = "notes"
        owners = [row["author_name"]] if row["author_name"] else []
        common = {
            "headline": headline,
            "summary": summary,
            "item_keys": [row["item_key"]],
            "owners": owners,
            "confidence": 0.5,
            "needs_review": False,
        }
        entries.append(WikiEntry(page=page, section=section, kind=KIND_FOR_SECTION[section], **common))
        if section == "decisions":
            ts = row["updated_at"] or row["created_at"]
            month = to_kst(from_iso(ts)).strftime("%Y-%m") if ts else "unknown"
            entries.append(WikiEntry(page=f"04_Decisions/{month}", section="decisions", kind="decision", **common))
    return entries
