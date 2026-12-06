"""공통: .env 로딩, SQLite(스키마/upsert/커서), HTTP."""
import json
import os
import pathlib
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY,
  source TEXT NOT NULL,
  kind TEXT NOT NULL,
  parent_id TEXT,
  container TEXT,
  author TEXT,
  title TEXT,
  body TEXT,
  url TEXT NOT NULL,
  status TEXT,
  assignee_me INTEGER DEFAULT 0,
  mentions_me INTEGER DEFAULT 0,
  created_at TEXT,
  updated_at TEXT,
  compiled_at TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
  title, body, content='items', content_rowid='rowid', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS items_ai AFTER INSERT ON items BEGIN
  INSERT INTO items_fts(rowid, title, body) VALUES (new.rowid, new.title, new.body);
END;
CREATE TRIGGER IF NOT EXISTS items_ad AFTER DELETE ON items BEGIN
  INSERT INTO items_fts(items_fts, rowid, title, body) VALUES ('delete', old.rowid, old.title, old.body);
END;
CREATE TRIGGER IF NOT EXISTS items_au AFTER UPDATE ON items BEGIN
  INSERT INTO items_fts(items_fts, rowid, title, body) VALUES ('delete', old.rowid, old.title, old.body);
  INSERT INTO items_fts(rowid, title, body) VALUES (new.rowid, new.title, new.body);
END;
CREATE TABLE IF NOT EXISTS cursors (source TEXT PRIMARY KEY, last_synced_at TEXT NOT NULL);
"""

COLS = ("id", "source", "kind", "parent_id", "container", "author", "title", "body",
        "url", "status", "assignee_me", "mentions_me", "created_at", "updated_at")


def load_env(path=ROOT / ".env"):
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_from_epoch(sec):
    return datetime.fromtimestamp(float(sec), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch_from_iso(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def connect(path=None):
    path = pathlib.Path(path or os.environ.get("HUB_DB") or ROOT / "data" / "hub.db")
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def upsert(conn, item):
    """updated_at이 바뀌면 compiled_at을 NULL로 되돌려 재컴파일 대상으로 만든다."""
    if not item.get("url"):
        raise ValueError(f"url required (출처 링크 없는 항목은 저장하지 않음): {item.get('id')}")
    row = {c: item.get(c) for c in COLS}
    row["assignee_me"] = int(bool(row["assignee_me"]))
    row["mentions_me"] = int(bool(row["mentions_me"]))
    sets = ", ".join(f"{c}=excluded.{c}" for c in COLS[1:])
    conn.execute(
        f"INSERT INTO items ({', '.join(COLS)}) VALUES ({', '.join(':' + c for c in COLS)}) "
        f"ON CONFLICT(id) DO UPDATE SET {sets}, compiled_at = CASE "
        f"WHEN items.updated_at IS excluded.updated_at THEN items.compiled_at ELSE NULL END",
        row,
    )


def since(conn, source):
    """마지막 동기화 시각. 없으면 BACKFILL_DAYS 전."""
    r = conn.execute("SELECT last_synced_at FROM cursors WHERE source=?", (source,)).fetchone()
    if r:
        return r[0]
    days = int(os.environ.get("BACKFILL_DAYS", "30"))
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def set_cursor(conn, source, ts):
    conn.execute(
        "INSERT INTO cursors VALUES (?, ?) ON CONFLICT(source) DO UPDATE SET last_synced_at=excluded.last_synced_at",
        (source, ts),
    )


def http_json(url, headers=None, retries=5):
    req = urllib.request.Request(url, headers=headers or {})
    for _ in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(int(e.headers.get("Retry-After", "5")))
                continue
            raise
    raise RuntimeError(f"rate limited: {url.split('?')[0]}")
