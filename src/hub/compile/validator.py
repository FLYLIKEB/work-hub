"""출처 검증 V1~V3 (SPEC §9.4). 실패한 후보는 격리하고 대상 페이지는 건드리지 않는다."""

from __future__ import annotations

import re
import sqlite3

from hub.constants import SOURCE_LABELS
from hub.models import WikiEntry
from hub.timeutil import from_iso, to_kst

_URLISH = re.compile(r"https?://|\]\(")
_LINK = re.compile(r"\]\((https?://[^)\s]+)\)")
MAX_LINKS = 3


def check_entry(entry: WikiEntry, known: dict[str, sqlite3.Row]) -> str | None:
    """V1·V2. 문제 없으면 None, 있으면 reason 코드."""
    if not entry.item_keys or any(k not in known for k in entry.item_keys):
        return "unknown_item_key"
    if _URLISH.search(entry.headline) or _URLISH.search(entry.summary):
        return "model_emitted_url"
    if not allowed_links(entry, known):
        return "link_mismatch"
    return None


def allowed_links(entry: WikiEntry, known: dict[str, sqlite3.Row]) -> list[tuple[str, str]]:
    """item_keys의 permalink만 (label, url). 중복 제거, 최대 3개."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for k in entry.item_keys:
        row = known[k]
        url = row["permalink"]
        if url and url not in seen:
            seen.add(url)
            source: str = row["source"]
            out.append((SOURCE_LABELS.get(source, source), url))
    return out[:MAX_LINKS]


def entry_date(entry: WikiEntry, known: dict[str, sqlite3.Row]) -> str:
    stamps = [known[k]["updated_at"] or known[k]["created_at"] for k in entry.item_keys]
    stamps = [s for s in stamps if s]
    return to_kst(from_iso(max(stamps))).strftime("%Y-%m-%d") if stamps else "0000-00-00"


def _md_escape(s: str) -> str:
    return s.replace("[", "［").replace("]", "］").replace("\n", " ").strip()


def render_line(entry: WikiEntry, known: dict[str, sqlite3.Row]) -> str:
    links = ", ".join(f"[{label}]({url})" for label, url in allowed_links(entry, known))
    head = f"- {entry_date(entry, known)} · **{_md_escape(entry.headline)}**"
    summary = _md_escape(entry.summary)
    return f"{head} — {summary} ({links})" if summary else f"{head} ({links})"


def check_line(line: str, allowed_urls: set[str]) -> bool:
    """V3: 링크 1개 이상, 모든 링크가 허용 permalink 집합 안."""
    urls = _LINK.findall(line)
    return bool(urls) and all(u in allowed_urls for u in urls)
