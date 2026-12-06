"""FTS 쿼리 빌더 + LIKE 폴백 (SPEC §11.7)."""

from __future__ import annotations

import sqlite3
from typing import Any

MIN_FTS_CHARS = 3


def escape_like(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def fts_phrase(q: str) -> str:
    """사용자 입력을 FTS5 문법으로 넘기지 않는다 — 큰따옴표 구문으로 감싼다."""
    return '"' + q.replace('"', '""') + '"'


def uses_fts(q: str) -> bool:
    return len("".join(q.split())) >= MIN_FTS_CHARS


def search(
    conn: sqlite3.Connection,
    q: str,
    *,
    limit: int = 20,
    source: str | None = None,
    container: str | None = None,
    since: str | None = None,
) -> list[dict[str, Any]]:
    q = q.strip()
    if not q:
        return []
    filters = (
        " AND (?2 IS NULL OR i.source = ?2) AND (?3 IS NULL OR i.container_id = ?3 OR i.container_name = ?3)"
        " AND (?4 IS NULL OR COALESCE(i.updated_at, i.created_at) >= ?4)"
    )
    if uses_fts(q):
        sql = (
            "SELECT i.item_key, i.source, i.kind, i.title, i.permalink, i.updated_at, "
            "snippet(items_fts, 1, '«', '»', '…', 12) AS snip "
            "FROM items_fts JOIN items i ON i.item_id = items_fts.rowid "
            "WHERE items_fts MATCH ?1" + filters + " ORDER BY bm25(items_fts, 3.0, 1.0) LIMIT ?5"
        )
        params: tuple[Any, ...] = (fts_phrase(q), source, container, since, limit)
    else:
        sql = (
            "SELECT i.item_key, i.source, i.kind, i.title, i.permalink, i.updated_at, "
            "substr(i.body_text, 1, 80) AS snip FROM items i "
            "WHERE (i.body_text LIKE ?1 ESCAPE '\\' OR i.title LIKE ?1 ESCAPE '\\')"
            + filters
            + " ORDER BY COALESCE(i.updated_at, i.created_at) DESC LIMIT ?5"
        )
        params = (f"%{escape_like(q)}%", source, container, since, limit)
    return [dict(r) for r in conn.execute(sql, params).fetchall()]
