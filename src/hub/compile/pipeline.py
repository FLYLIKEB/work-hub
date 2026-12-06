"""컴파일 오케스트레이션: 대상 선정 → 분류(LLM/추출형) → 검증 → 패치 → 격리 (SPEC §9)."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from hub import db
from hub.compile import classifier, extractive, validator
from hub.compile.llm import LlmClient
from hub.compile.patcher import Candidate, PageResult, Patcher
from hub.config import Settings
from hub.constants import INBOX_PAGE
from hub.logging import get_logger
from hub.models import WikiEntry
from hub.timeutil import to_kst

EXTRACTIVE_BATCH = 200


@dataclass
class CompileReport:
    batches_done: int = 0
    batches_total: int = 0
    entries: int = 0
    appended: int = 0
    updated: int = 0
    skipped_dup: int = 0
    quarantined: int = 0
    remaining: int = 0
    pages: set[str] = field(default_factory=set)
    preview: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"batches {self.batches_done}/{self.batches_total}  entries {self.entries}  "
            f"appended {self.appended}  updated {self.updated}  skipped {self.skipped_dup} (dup)  "
            f"quarantined {self.quarantined}"
        )


@dataclass
class _Quarantine:
    reason: str
    item_keys: list[str]
    detail: str


def run_compile(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    run_id: str,
    now: datetime,
    llm: LlmClient | None = None,
    dry_run: bool = False,
    max_batches: int | None = None,
    since: str | None = None,
    only_section: str | None = None,
    review: bool = False,
) -> CompileReport:
    log = get_logger("hub.compile", run_id=run_id)
    rep = CompileReport()
    cfg = settings.compile
    if not dry_run:
        with db.transaction(conn):
            db.mark_skipped_without_permalink(conn)

    limit_batches = max_batches or cfg.max_batches_per_run
    if db.meta_get(conn, "first_compile_done") is None:
        limit_batches = min(limit_batches, cfg.backfill_max_batches)
    batch_items = settings.llm.batch_items if llm else EXTRACTIVE_BATCH
    cap = limit_batches * batch_items
    rows = db.review_items(conn, cap) if review else db.pending_items(conn, cap, since)
    batches = classifier.build_batches(rows, batch_items, settings.llm.max_input_chars if llm else 10**9)
    batches = batches[:limit_batches]
    rep.batches_total = len(batches)

    patcher = Patcher(
        conn,
        settings.wiki_dir,
        run_id=run_id,
        now=now,
        allow_new_pages=cfg.allow_new_pages,
        history_keep=cfg.history_keep,
        dry_run=dry_run,
    )
    pages = sorted(set(settings.projects) | {INBOX_PAGE})

    for batch in batches:
        known = {r["item_key"]: r for r in batch}
        quarantine: list[_Quarantine] = []
        try:
            entries = (
                classifier.classify(llm, batch, pages=pages, cache_dir=settings.root / ".cache" / "llm")
                if llm
                else extractive.extract(batch, settings.projects)
            )
        except classifier.ClassifyFailed as e:
            log.warning("compile.batch.fail", extra={"reason": "parse_failed", "count": len(batch)})
            quarantine.append(_Quarantine("parse_failed", list(known), e.raw[:4000]))
            entries = []
        deferred: set[str] = set()
        if only_section:
            deferred = {key for entry in entries if entry.section != only_section for key in entry.item_keys}
            entries = [e for e in entries if e.section == only_section]
        rep.entries += len(entries)

        # 배치 밖 item_key를 참조하면 DB에서 확인 (V1)
        extra = {k for e in entries for k in e.item_keys if k not in known}
        known_all = {**known, **db.items_by_keys(conn, sorted(extra))}

        review_threshold = cfg.review_confidence_below if llm else None
        by_page: dict[str, list[Candidate]] = defaultdict(list)
        for entry in entries:
            candidate = _validate_candidate(entry, known_all, review_threshold)
            if isinstance(candidate, _Quarantine):
                quarantine.append(candidate)
            else:
                by_page[entry.page].append(candidate)

        applied: set[str] = set()
        for page, cands in by_page.items():
            res = patcher.apply_page(page, cands)
            _tally(rep, res)
            if res.malformed:
                log.warning("compile.patch.skip", extra={"page": res.page_path, "reason": "marker_malformed"})
                for c in cands:
                    quarantine.append(_Quarantine("marker_malformed", c.entry.item_keys, c.line))
            applied |= res.applied_keys

        rep.quarantined += len(quarantine)
        q_keys = {k for q in quarantine for k in q.item_keys}
        if not dry_run:
            if quarantine:
                _write_review(settings.wiki_dir, now, quarantine, known_all)
            with db.transaction(conn):
                db.set_compile_status(conn, sorted(q_keys & known.keys()), "review", now)
                db.set_compile_status(conn, sorted((applied & known.keys()) - q_keys - deferred), "ok", now)
                # 어떤 엔트리에도 쓰이지 않은 항목(LLM이 잡음으로 판단) → skipped
                untouched = known.keys() - applied - q_keys - deferred
                db.set_compile_status(conn, sorted(untouched), "skipped" if llm else "ok", now)
        rep.batches_done += 1
        log.info("compile.batch.end", extra={"count": len(batch), "quarantined": len(quarantine)})

    if not dry_run:
        with db.transaction(conn):
            db.meta_set(conn, "first_compile_done", "1")
    rep.remaining = db.count_pending(conn) if not dry_run else max(0, len(rows) - rep.entries)
    return rep


def _validate_candidate(
    entry: WikiEntry, known: dict[str, sqlite3.Row], review_threshold: float | None
) -> Candidate | _Quarantine:
    reason = validator.check_entry(entry, known)
    if reason is None and review_threshold is not None and (entry.needs_review or entry.confidence < review_threshold):
        reason = "low_confidence"
    if reason:
        return _Quarantine(reason, entry.item_keys, entry.model_dump_json())

    line = validator.render_line(entry, known)
    rows = [known[key] for key in entry.item_keys]
    if not validator.check_line(line, {row["permalink"] for row in rows}):
        return _Quarantine("link_mismatch", entry.item_keys, line)
    return Candidate(entry=entry, line=line, sources={row["source"] for row in rows})


def _tally(rep: CompileReport, res: PageResult) -> None:
    rep.appended += res.appended
    rep.updated += res.updated
    rep.skipped_dup += res.skipped
    if res.appended or res.updated:
        rep.pages.add(res.page_path)
        if res.after is not None:
            rep.preview.append(f"### {res.page_path}\n```diff\n{_diff(res.before or '', res.after)}\n```")


def _diff(before: str, after: str) -> str:
    import difflib

    return "\n".join(difflib.unified_diff(before.split("\n"), after.split("\n"), lineterm="", n=1))


def _write_review(wiki_dir: Path, now: datetime, items: list[_Quarantine], known: dict[str, sqlite3.Row]) -> None:
    """격리 기록: wiki/_review/{KST 날짜}.md 에 추가만 한다. 대상 페이지는 변경하지 않는다."""
    path = wiki_dir / "_review" / f"{to_kst(now):%Y-%m-%d}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    out = [] if path.exists() else [f"# 격리 {to_kst(now):%Y-%m-%d}", ""]
    for q in items:
        out.append(f"## {to_kst(now):%H:%M} · {q.reason}")
        out.append(f"- item_keys: {', '.join(q.item_keys)}")
        for k in q.item_keys:
            row = known.get(k)
            if row is not None:
                text = (row["title"] + " " + row["body_text"]).strip().replace("\n", " ")[:200]
                out.append(f"- 원문({k}): {text}")
        out += ["", "```", q.detail, "```", ""]
    with path.open("a", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
