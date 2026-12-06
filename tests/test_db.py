from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from hub import db
from hub.config import RedactionCfg
from hub.models import Record
from hub.redaction import Redactor

NOW = datetime(2026, 12, 6, tzinfo=UTC)
RED = Redactor(RedactionCfg().patterns)


def _rec(**kw: object) -> Record:
    base = dict(source="slack", kind="message", native_id="C1:1.0", title="", body="본문", permalink="https://x.test/1")
    return Record(**{**base, **kw})


def _upsert(conn: sqlite3.Connection, rec: Record) -> str:
    return db.upsert_item(conn, db.prepare_row(rec, now=NOW, redactor=RED))


def test_migrate_creates_all_objects(conn: sqlite3.Connection) -> None:
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {"items", "sync_cursors", "wiki_updates", "items_fts", "schema_meta", "v_items_pending_compile"} <= names


def test_migrate_second_run_is_noop(conn: sqlite3.Connection) -> None:
    assert db.migrate(conn) is False


def test_upsert_twice_same_content_is_unchanged(conn: sqlite3.Connection) -> None:
    assert _upsert(conn, _rec()) == "new"
    assert _upsert(conn, _rec()) == "unchanged"
    assert db.count_items(conn) == 1


def test_upsert_changed_content_resets_pending(conn: sqlite3.Connection) -> None:
    _upsert(conn, _rec())
    db.set_compile_status(conn, ["slack:message:C1:1.0"], "ok", NOW)
    assert _upsert(conn, _rec(body="수정된 본문")) == "changed"
    row = conn.execute("SELECT compile_status, compiled_hash <> content_hash FROM items").fetchone()
    assert tuple(row) == ("pending", 1)


def test_prepare_row_redacts_secret_and_marks_raw() -> None:
    row = db.prepare_row(_rec(body="토큰 xoxb-1234567890-abcdef 노출"), now=NOW, redactor=RED)
    assert "xoxb-" not in row["body"] and "[REDACTED]" in row["body_text"]
    assert json.loads(row["raw_json"])["_redacted"] is True


def test_content_hash_normalizes_whitespace() -> None:
    assert db.content_hash("s", "k", "1", "t", "a  b\r\n") == db.content_hash("s", "k", "1", "t", "a b")


def test_backup_restores_same_count(conn: sqlite3.Connection, tmp_path) -> None:  # noqa: ANN001
    _upsert(conn, _rec())
    out = tmp_path / "b.db"
    db.backup_to(conn, out)
    assert sqlite3.connect(out).execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


def test_purge_preview_matches_deletion_at_cutoff(conn: sqlite3.Connection) -> None:
    for source in ("slack", "github"):
        _upsert(conn, _rec(source=source, updated_at=NOW))
    _upsert(conn, _rec(native_id="newer", updated_at=NOW.replace(day=7)))
    cutoff = "2026-12-07T00:00:00Z"
    for source in ("slack", None):
        assert db.purge_candidates(conn, cutoff, source) == db.purge_items(conn, cutoff, source) == 1
    assert conn.execute("SELECT native_id FROM items").fetchone()[0] == "newer"


def test_lookup_spans_sqlite_parameter_limit(conn: sqlite3.Connection) -> None:
    records = [_rec(native_id=str(index)) for index in range(4)]
    for record in records:
        _upsert(conn, record)
    keys = [record.item_key for record in records]
    conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 2)
    assert set(db.items_by_keys(conn, [*keys, keys[0], "missing"])) == set(keys)
