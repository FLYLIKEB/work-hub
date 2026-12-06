"""managed block 안에만 결정론적으로 반영 (SPEC §9.5). 마커 밖은 절대 수정하지 않는다."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from hub import db
from hub.compile.templates import render_new_page
from hub.constants import ENTRY_COMMENT, MARKER_BEGIN, MARKER_BEGIN_PREFIX, MARKER_END
from hub.models import WikiEntry
from hub.timeutil import to_iso

_ENTRY_RE = re.compile(r"^<!-- hub:entry id=([0-9a-f]+) -->$")
_DATE_RE = re.compile(r"^- (\d{4}-\d{2}-\d{2})")


class MarkerError(Exception):
    pass


@dataclass
class Candidate:
    entry: WikiEntry
    line: str
    sources: set[str]

    @property
    def entry_id(self) -> str:
        return entry_id(self.entry)


@dataclass
class PageResult:
    page_path: str
    appended: int = 0
    updated: int = 0
    skipped: int = 0
    created: bool = False
    malformed: bool = False
    before: str | None = None
    after: str | None = None
    applied_keys: set[str] = field(default_factory=set)


def entry_id(e: WikiEntry) -> str:
    raw = f"{e.page}|{e.section}|{','.join(sorted(e.item_keys))}|{e.headline}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------------------ 텍스트 조작 (순수 함수)


def find_block(lines: list[str], section: str) -> tuple[int, int]:
    """(begin_idx, end_idx). 대상 섹션 마커가 정확히 1쌍이 아니면 MarkerError."""
    begin = MARKER_BEGIN.format(section=section)
    begins = [i for i, line in enumerate(lines) if line.strip() == begin]
    if len(begins) != 1:
        raise MarkerError(f"section={section} begin 마커 {len(begins)}개")
    b = begins[0]
    for j in range(b + 1, len(lines)):
        s = lines[j].strip()
        if s == MARKER_END:
            return b, j
        if s.startswith(MARKER_BEGIN_PREFIX):
            break
    raise MarkerError(f"section={section} end 마커 없음")


def outside_markers(text: str) -> str:
    """front matter와 모든 기계 구역을 뺀 나머지 = 사람 영역. 보존 검증용."""
    lines = text.split("\n")
    if lines and lines[0] == "---":
        try:
            end = lines.index("---", 1)
            lines = lines[end + 1 :]
        except ValueError:
            pass
    out, inside = [], False
    for line in lines:
        s = line.strip()
        if s.startswith(MARKER_BEGIN_PREFIX):
            inside = True
            out.append(s)
            continue
        if s == MARKER_END:
            inside = False
        if not inside:
            out.append(line)
    return "\n".join(out)


def _parse_entries(block: list[str]) -> list[tuple[str | None, list[str]]]:
    """블록 → [(entry_id|None, [줄들])]."""
    entries: list[tuple[str | None, list[str]]] = []
    i = 0
    while i < len(block):
        m = _ENTRY_RE.match(block[i].strip())
        if m and i + 1 < len(block):
            entries.append((m[1], [block[i], block[i + 1]]))
            i += 2
        elif block[i].strip():
            entries.append((None, [block[i]]))
            i += 1
        else:
            i += 1
    return entries


def _sort_key(entry: tuple[str | None, list[str]]) -> str:
    m = _DATE_RE.match(entry[1][-1])
    return m[1] if m else ""


def apply_to_block(block: list[str], eid: str, line: str, replace_id: str | None) -> tuple[list[str], str]:
    """블록에 엔트리 반영. 반환: (새 블록, 'append'|'update')."""
    entries = _parse_entries(block)
    action = "append"
    if replace_id and any(e[0] == replace_id for e in entries):
        entries = [e for e in entries if e[0] != replace_id]
        action = "update"
    entries.append((eid, [ENTRY_COMMENT.format(entry_id=eid), line]))
    entries.sort(key=_sort_key, reverse=True)  # 날짜 내림차순, 같은 날짜는 안정 정렬
    return [ln for _, lines in entries for ln in lines], action


def update_front_matter(text: str, updated_at: str, sources: set[str]) -> str:
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        return text
    try:
        end = lines.index("---", 1)
    except ValueError:
        return text
    fm = lines[1:end]
    existing: set[str] = set()
    for i, line in enumerate(fm):
        if line.startswith("sources:"):
            existing = {s.strip() for s in line.split(":", 1)[1].strip(" []").split(",") if s.strip()}
            fm[i] = f"sources: [{', '.join(sorted(existing | sources))}]"
        elif line.startswith("updated_at:"):
            fm[i] = f"updated_at: {updated_at}"
    if not any(line.startswith("sources:") for line in fm):
        fm.append(f"sources: [{', '.join(sorted(sources))}]")
    if not any(line.startswith("updated_at:") for line in fm):
        fm.append(f"updated_at: {updated_at}")
    return "\n".join(["---", *fm, *lines[end:]])


# ------------------------------------------------------------------ 파일 반영


class Patcher:
    def __init__(
        self,
        conn: sqlite3.Connection,
        wiki_dir: Path,
        *,
        run_id: str,
        now: datetime,
        allow_new_pages: bool = True,
        history_keep: int = 20,
        dry_run: bool = False,
    ) -> None:
        self.conn = conn
        self.wiki_dir = wiki_dir
        self.run_id = run_id
        self.now = now
        self.allow_new_pages = allow_new_pages
        self.history_keep = history_keep
        self.dry_run = dry_run
        self._stamp = now.strftime("%Y%m%dT%H%M%S%fZ")

    def apply_page(self, page: str, candidates: list[Candidate]) -> PageResult:
        rel = f"{page}.md"
        path = self.wiki_dir / rel
        res = PageResult(page_path=rel)
        original = path.read_text(encoding="utf-8") if path.exists() else None
        res.before = original
        if original is None:
            if not self.allow_new_pages:
                res.malformed = True
                return res
            text = render_new_page(self.wiki_dir, page, to_iso(self.now))
            res.created = True
        else:
            text = original

        lines = text.split("\n")
        todo: list[tuple[Candidate, str, str]] = []  # (cand, action, replaced_id)
        sources: set[str] = set()
        unique = list({c.entry_id: c for c in candidates}.values())
        try:
            for cand in unique:
                eid = cand.entry_id
                if db.wiki_update_exists(self.conn, rel, cand.entry.section, eid):
                    res.skipped += 1
                    res.applied_keys.update(cand.entry.item_keys)
                    continue
                prev = db.wiki_update_for_items(
                    self.conn, rel, cand.entry.section, json.dumps(sorted(cand.entry.item_keys))
                )
                b, e = find_block(lines, cand.entry.section)
                block, action = apply_to_block(lines[b + 1 : e], eid, cand.line, prev["entry_id"] if prev else None)
                lines = lines[: b + 1] + block + lines[e:]
                todo.append((cand, action, eid))
                sources |= cand.sources
                res.applied_keys.update(cand.entry.item_keys)
        except MarkerError:
            res.malformed = True
            res.applied_keys.clear()
            return res  # 파일 불변

        if not todo:
            return res
        new_text = update_front_matter("\n".join(lines), to_iso(self.now), sources)
        if original is not None and outside_markers(original) != outside_markers(new_text):
            raise AssertionError(f"사람 영역 변경 감지: {rel}")  # 방어선: 일어나면 버그
        res.after = new_text
        for _, action, _ in todo:
            if action == "update":
                res.updated += 1
            else:
                res.appended += 1
        if self.dry_run:
            return res

        if original is not None:
            self._snapshot(rel, path)
        self._atomic_write(path, new_text)
        with db.transaction(self.conn):
            if res.created:
                db.record_wiki_update(
                    self.conn,
                    run_id=self.run_id,
                    page_path=rel,
                    section_id="_page",
                    entry_id="create",
                    action="create_page",
                    item_keys=[],
                    content_hash=_sha(new_text),
                    now=self.now,
                )
            for cand, action, eid in todo:
                db.record_wiki_update(
                    self.conn,
                    run_id=self.run_id,
                    page_path=rel,
                    section_id=cand.entry.section,
                    entry_id=eid,
                    action="update_entry" if action == "update" else "append_entry",
                    item_keys=cand.entry.item_keys,
                    content_hash=_sha(cand.line),
                    now=self.now,
                )
        return res

    def _atomic_write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    def _snapshot(self, rel: str, path: Path) -> None:
        hist = self.wiki_dir / ".hub-history"
        dest = hist / self._stamp / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        snaps = sorted(p for p in hist.iterdir() if p.is_dir())
        for old in snaps[: max(0, len(snaps) - self.history_keep)]:
            _remove_snapshot(hist, old)


def _remove_snapshot(hist: Path, snap: Path) -> None:
    """history_keep 초과 스냅샷만 삭제. .hub-history 밖은 절대 지우지 않는다."""
    if hist.resolve() not in snap.resolve().parents:
        raise AssertionError(f"history 밖 경로 삭제 시도: {snap}")
    for p in sorted(snap.rglob("*"), key=lambda x: len(x.parts), reverse=True):
        p.unlink() if p.is_file() else p.rmdir()
    snap.rmdir()


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()
