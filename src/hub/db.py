"""SQLite 연결·PRAGMA·마이그레이션·이름 있는 쿼리 (SPEC §7). 커넥터는 SQL을 직접 쓰지 않는다."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from hub.constants import SCHEMA_VERSION
from hub.models import Record
from hub.redaction import Redactor
from hub.timeutil import to_iso

ChangeKind = Literal["new", "changed", "unchanged"]


class FtsUnavailable(RuntimeError):
    pass


_V1 = """
CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS items (
  item_id            INTEGER PRIMARY KEY,
  item_key           TEXT    NOT NULL UNIQUE,
  source             TEXT    NOT NULL CHECK (source IN ('clickup','github','slack','gworkspace')),
  kind               TEXT    NOT NULL,
  native_id          TEXT    NOT NULL,
  parent_key         TEXT,
  container_id       TEXT,
  container_name     TEXT,
  title              TEXT    NOT NULL DEFAULT '',
  author_id          TEXT,
  author_name        TEXT,
  body               TEXT    NOT NULL DEFAULT '',
  body_text          TEXT    NOT NULL DEFAULT '',
  body_format        TEXT    NOT NULL DEFAULT 'text',
  permalink          TEXT,
  permalink_verified INTEGER NOT NULL DEFAULT 0,
  url_origin         TEXT,
  assignee_ids       TEXT    NOT NULL DEFAULT '[]',
  source_state       TEXT,
  created_at         TEXT,
  updated_at         TEXT,
  first_seen_at      TEXT    NOT NULL,
  fetched_at         TEXT    NOT NULL,
  raw_json           TEXT,
  content_hash       TEXT    NOT NULL,
  compiled_hash      TEXT,
  compile_status     TEXT    NOT NULL DEFAULT 'pending',
  compiled_at        TEXT,
  UNIQUE (source, kind, native_id)
);

CREATE INDEX IF NOT EXISTS idx_items_source_updated ON items(source, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_items_container      ON items(container_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_items_parent         ON items(parent_key);
CREATE INDEX IF NOT EXISTS idx_items_created        ON items(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_items_pending        ON items(compile_status, compiled_hash);

CREATE TABLE IF NOT EXISTS sync_cursors (
  source       TEXT NOT NULL,
  scope        TEXT NOT NULL,
  cursor_kind  TEXT NOT NULL,
  cursor_value TEXT,
  state        TEXT NOT NULL DEFAULT '{}',
  last_run_id  TEXT,
  last_run_at  TEXT,
  last_status  TEXT,
  last_error   TEXT,
  PRIMARY KEY (source, scope, cursor_kind)
);

CREATE TABLE IF NOT EXISTS wiki_updates (
  update_id    INTEGER PRIMARY KEY,
  run_id       TEXT NOT NULL,
  page_path    TEXT NOT NULL,
  section_id   TEXT NOT NULL,
  entry_id     TEXT NOT NULL,
  action       TEXT NOT NULL,
  item_keys    TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  applied_at   TEXT NOT NULL,
  UNIQUE (page_path, section_id, entry_id)
);

CREATE VIEW IF NOT EXISTS v_items_pending_compile AS
SELECT *
FROM items
WHERE compile_status IN ('pending','failed')
   OR compiled_hash IS NULL
   OR compiled_hash <> content_hash;
"""

# 순번 리스트: 추가만 한다 (SPEC §7.1). FTS 가상 테이블은 토크나이저 설정에 따라 별도 생성.
MIGRATIONS: list[str] = [_V1]

_FTS_DDL = {
    "trigram": "CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5("
    "title, body_text, content='items', content_rowid='item_id', tokenize='trigram')",
    "unicode61": "CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5("
    "title, body_text, content='items', content_rowid='item_id', tokenize='unicode61')",
}


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None)  # 트랜잭션은 명시적으로 관리
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


class transaction:
    """with transaction(conn): ... — BEGIN IMMEDIATE / COMMIT / ROLLBACK."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def __enter__(self) -> sqlite3.Connection:
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type: object, *_: object) -> None:
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")


def check_fts(conn: sqlite3.Connection, tokenizer: str) -> None:
    try:
        conn.execute(f"CREATE VIRTUAL TABLE temp._fts_probe USING fts5(x, tokenize='{tokenizer}')")
        conn.execute("DROP TABLE temp._fts_probe")
    except sqlite3.OperationalError as e:
        raise FtsUnavailable(
            f"SQLite {sqlite3.sqlite_version}에서 FTS5 tokenize='{tokenizer}'를 쓸 수 없습니다 ({e}). "
            'config.toml [general] search_tokenizer = "unicode61" 로 바꾸세요.'
        ) from e


def schema_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row[0]) if row else 0


def migrate(conn: sqlite3.Connection, tokenizer: str = "trigram") -> bool:
    """필요한 마이그레이션 적용. 적용했으면 True."""
    current = schema_version(conn)
    if current >= len(MIGRATIONS):
        return False
    check_fts(conn, tokenizer)
    with transaction(conn):
        for sql in MIGRATIONS[current:]:
            for stmt in sql.split(";"):
                if stmt.strip():
                    conn.execute(stmt)
        conn.execute(_FTS_DDL[tokenizer])
        meta_set(conn, "schema_version", str(len(MIGRATIONS)))
        meta_set(conn, "fts_tokenizer", tokenizer)
    assert len(MIGRATIONS) == SCHEMA_VERSION
    return True


def meta_get(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM schema_meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


# ---------------------------------------------------------------- items

_WS = re.compile(r"[ \t]+")


def normalize_text(s: str) -> str:
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = "\n".join(_WS.sub(" ", line).strip() for line in s.split("\n"))
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def content_hash(source: str, kind: str, native_id: str, title: str, body_text: str) -> str:
    payload = "|".join((source, kind, native_id, normalize_text(title), normalize_text(body_text)))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def prepare_row(rec: Record, *, now: datetime, redactor: Redactor) -> dict[str, Any]:
    """Record → items 행. 레드액션은 여기서 1회 적용 (S-8)."""
    title = redactor.text(rec.title)
    body = redactor.text(rec.body)
    body_text = normalize_text(redactor.text(rec.body_text or rec.body))
    raw = redactor.obj(rec.raw)
    if (title, body, body_text) != (rec.title, rec.body, normalize_text(rec.body_text or rec.body)) or (raw != rec.raw):
        raw = {**raw, "_redacted": True}
    ts = to_iso(now)
    return {
        "item_key": rec.item_key,
        "source": rec.source,
        "kind": rec.kind,
        "native_id": rec.native_id,
        "parent_key": rec.parent_key,
        "container_id": rec.container_id,
        "container_name": rec.container_name,
        "title": title,
        "author_id": rec.author_id,
        "author_name": rec.author_name,
        "body": body,
        "body_text": body_text,
        "body_format": rec.body_format,
        "permalink": rec.permalink or None,
        "permalink_verified": 1 if rec.url_origin == "api" else 0,
        "url_origin": rec.url_origin,
        "assignee_ids": json.dumps(rec.assignee_ids),
        "source_state": rec.source_state,
        "created_at": to_iso(rec.created_at) if rec.created_at else None,
        "updated_at": to_iso(rec.updated_at) if rec.updated_at else None,
        "first_seen_at": ts,
        "fetched_at": ts,
        "raw_json": json.dumps(raw, ensure_ascii=False, default=str),
        "content_hash": content_hash(rec.source, rec.kind, rec.native_id, title, body_text),
    }


def item_change(conn: sqlite3.Connection, row: dict[str, Any]) -> ChangeKind:
    old = conn.execute(
        "SELECT content_hash FROM items WHERE source=? AND kind=? AND native_id=?",
        (row["source"], row["kind"], row["native_id"]),
    ).fetchone()
    if old is None:
        return "new"
    return "unchanged" if old[0] == row["content_hash"] else "changed"


_UPSERT = """
INSERT INTO items (
  item_key, source, kind, native_id, parent_key, container_id, container_name, title,
  author_id, author_name, body, body_text, body_format, permalink, permalink_verified,
  url_origin, assignee_ids, source_state, created_at, updated_at, first_seen_at, fetched_at,
  raw_json, content_hash
) VALUES (
  :item_key, :source, :kind, :native_id, :parent_key, :container_id, :container_name, :title,
  :author_id, :author_name, :body, :body_text, :body_format, :permalink, :permalink_verified,
  :url_origin, :assignee_ids, :source_state, :created_at, :updated_at, :first_seen_at, :fetched_at,
  :raw_json, :content_hash
)
ON CONFLICT(source, kind, native_id) DO UPDATE SET
  title=excluded.title, body=excluded.body, body_text=excluded.body_text,
  parent_key=COALESCE(excluded.parent_key, items.parent_key),
  container_name=COALESCE(excluded.container_name, items.container_name),
  author_name=COALESCE(excluded.author_name, items.author_name),
  permalink=COALESCE(excluded.permalink, items.permalink),
  permalink_verified=CASE WHEN excluded.permalink IS NULL THEN items.permalink_verified
                          ELSE excluded.permalink_verified END,
  url_origin=CASE WHEN excluded.permalink IS NULL THEN items.url_origin ELSE excluded.url_origin END,
  assignee_ids=excluded.assignee_ids, source_state=excluded.source_state,
  created_at=COALESCE(items.created_at, excluded.created_at),
  updated_at=excluded.updated_at, fetched_at=excluded.fetched_at,
  raw_json=excluded.raw_json,
  compile_status=CASE WHEN items.content_hash <> excluded.content_hash THEN 'pending'
                      ELSE items.compile_status END,
  content_hash=excluded.content_hash
"""


def upsert_item(conn: sqlite3.Connection, row: dict[str, Any]) -> ChangeKind:
    change = item_change(conn, row)
    upsert_items(conn, [row])
    return change


def upsert_items(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    conn.executemany(_UPSERT, rows)


def count_items(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]


def items_by_keys(conn: sqlite3.Connection, keys: list[str]) -> dict[str, sqlite3.Row]:
    if not keys:
        return {}
    batch_size = max(1, conn.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER))
    found = {}
    for start in range(0, len(keys), batch_size):
        batch = keys[start : start + batch_size]
        marks = ",".join("?" for _ in batch)
        rows = conn.execute(f"SELECT * FROM items WHERE item_key IN ({marks})", batch)
        found.update((row["item_key"], row) for row in rows)
    return found


def pending_items(conn: sqlite3.Connection, limit: int, since: str | None = None) -> list[sqlite3.Row]:
    """컴파일 대상: permalink 있는 미컴파일 항목, 오래된 순 (SPEC §9.7)."""
    return conn.execute(
        "SELECT * FROM v_items_pending_compile "
        "WHERE permalink IS NOT NULL AND permalink <> '' AND compile_status <> 'review' "
        "AND (? IS NULL OR COALESCE(updated_at, created_at) >= ?) "
        "ORDER BY COALESCE(updated_at, created_at) ASC, item_id ASC LIMIT ?",
        (since, since, limit),
    ).fetchall()


def review_items(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM items WHERE compile_status='review' AND permalink IS NOT NULL "
        "ORDER BY COALESCE(updated_at, created_at) ASC LIMIT ?",
        (limit,),
    ).fetchall()


def count_pending(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM v_items_pending_compile WHERE permalink IS NOT NULL AND permalink <> '' "
        "AND compile_status <> 'review'"
    ).fetchone()[0]


def mark_skipped_without_permalink(conn: sqlite3.Connection) -> int:
    """V4: 퍼머링크 없는 항목은 컴파일하지 않는다."""
    return conn.execute(
        "UPDATE items SET compile_status='skipped' "
        "WHERE (permalink IS NULL OR permalink = '') AND compile_status <> 'skipped'"
    ).rowcount


def set_compile_status(conn: sqlite3.Connection, keys: list[str], status: str, now: datetime) -> None:
    if not keys:
        return
    if status in ("ok", "skipped"):
        compiled_at = to_iso(now)
        conn.executemany(
            "UPDATE items SET compile_status=?, compiled_hash=content_hash, compiled_at=? WHERE item_key=?",
            ((status, compiled_at, key) for key in keys),
        )
    else:
        conn.executemany("UPDATE items SET compile_status=? WHERE item_key=?", ((status, key) for key in keys))


def rebuild_fts(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO items_fts(items_fts) VALUES('rebuild')")


# ---------------------------------------------------------------- cursors


def cursor_get(conn: sqlite3.Connection, source: str, scope: str, kind: str = "watermark") -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM sync_cursors WHERE source=? AND scope=? AND cursor_kind=?",
        (source, scope, kind),
    ).fetchone()


def cursor_save(
    conn: sqlite3.Connection,
    *,
    source: str,
    scope: str,
    value: str | None,
    state: dict[str, Any],
    run_id: str,
    now: datetime,
    status: str,
    error: str | None = None,
    kind: str = "watermark",
) -> None:
    conn.execute(
        "INSERT INTO sync_cursors (source, scope, cursor_kind, cursor_value, state, last_run_id, "
        "last_run_at, last_status, last_error) VALUES (?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(source, scope, cursor_kind) DO UPDATE SET "
        "cursor_value=COALESCE(excluded.cursor_value, sync_cursors.cursor_value), state=excluded.state, "
        "last_run_id=excluded.last_run_id, last_run_at=excluded.last_run_at, "
        "last_status=excluded.last_status, last_error=excluded.last_error",
        (source, scope, kind, value, json.dumps(state), run_id, to_iso(now), status, error),
    )


def all_cursors(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM sync_cursors ORDER BY source, scope").fetchall()


# ---------------------------------------------------------------- wiki_updates


def wiki_update_exists(conn: sqlite3.Connection, page_path: str, section_id: str, entry_id: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM wiki_updates WHERE page_path=? AND section_id=? AND entry_id=?",
            (page_path, section_id, entry_id),
        ).fetchone()
        is not None
    )


def wiki_update_for_items(
    conn: sqlite3.Connection, page_path: str, section_id: str, item_keys_json: str
) -> sqlite3.Row | None:
    """같은 item_keys로 이미 반영된 최신 엔트리 (update_entry 판정용)."""
    return conn.execute(
        "SELECT * FROM wiki_updates WHERE page_path=? AND section_id=? AND item_keys=? "
        "AND action IN ('append_entry','update_entry') ORDER BY update_id DESC LIMIT 1",
        (page_path, section_id, item_keys_json),
    ).fetchone()


def record_wiki_update(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    page_path: str,
    section_id: str,
    entry_id: str,
    action: str,
    item_keys: list[str],
    content_hash: str,
    now: datetime,
) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO wiki_updates (run_id, page_path, section_id, entry_id, action, item_keys, "
        "content_hash, applied_at) VALUES (?,?,?,?,?,?,?,?)",
        (run_id, page_path, section_id, entry_id, action, json.dumps(sorted(item_keys)), content_hash, to_iso(now)),
    )


def wiki_updates_since(conn: sqlite3.Connection, since: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM wiki_updates WHERE applied_at >= ? ORDER BY applied_at", (since,)).fetchall()


# ---------------------------------------------------------------- 유지보수


def backup_to(conn: sqlite3.Connection, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    conn.execute("VACUUM INTO ?", (str(out),))


_PURGE_FILTER = "WHERE COALESCE(updated_at, created_at, fetched_at) < ? AND (? IS NULL OR source = ?)"


def purge_candidates(conn: sqlite3.Connection, before_iso: str, source: str | None) -> int:
    return conn.execute(
        f"SELECT COUNT(*) FROM items {_PURGE_FILTER}",
        (before_iso, source, source),
    ).fetchone()[0]


def purge_items(conn: sqlite3.Connection, before_iso: str, source: str | None) -> int:
    return conn.execute(
        f"DELETE FROM items {_PURGE_FILTER}",
        (before_iso, source, source),
    ).rowcount


def quick_check(conn: sqlite3.Connection) -> str:
    return conn.execute("PRAGMA quick_check").fetchone()[0]
