"""유일한 엔트리포인트: argparse 서브커맨드 (SPEC §11). 비즈니스 로직은 각 모듈에 둔다."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import date
from importlib import resources
from pathlib import Path

from hub import db, maintenance
from hub.compile.llm import LlmError, make_llm
from hub.compile.pipeline import run_compile
from hub.compile.templates import ensure_template
from hub.config import Settings, load_settings
from hub.constants import (
    EXIT_DOCTOR,
    EXIT_FATAL,
    EXIT_INTERRUPTED,
    EXIT_OK,
    EXIT_PARTIAL,
    SOURCES,
    WIKI_FOLDERS,
)
from hub.digest import run_digest
from hub.doctor import FAIL, format_checks, run_doctor
from hub.logging import get_logger, new_run_id, setup_logging
from hub.redaction import Redactor
from hub.search import search, uses_fts
from hub.serve import make_server
from hub.sync import build_sources, exit_code, format_result, rebuild_index, reconcile_source, sync_source
from hub.timeutil import SystemClock, from_iso, parse_duration, to_iso
from hub.view import write_view

GITIGNORE_REQUIRED = (".env", "data/", "wiki/", "logs/")


def out(s: str = "") -> None:
    sys.stdout.write(s + "\n")


def err(s: str) -> None:
    sys.stderr.write(s + "\n")


class Ctx:
    """명령 실행 컨텍스트: 설정·로깅·DB·시계."""

    def __init__(self, args: argparse.Namespace) -> None:
        if getattr(args, "offline", False):
            os.environ["HUB_OFFLINE"] = "1"
        self.settings: Settings = load_settings()
        self.run_id = new_run_id()
        self.clock = SystemClock()
        self.redactor = Redactor(
            self.settings.redaction.patterns,
            self.settings.redaction.replacement,
            self.settings.redaction.enabled,
        )
        setup_logging(self.settings.log_dir, self.settings.secrets.hub_log_level, self.redactor)
        self.log = get_logger("hub.cli", run_id=self.run_id)
        self._conn: sqlite3.Connection | None = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            if not self.settings.db_path.exists():
                raise SystemExit(_fatal("DB가 없습니다. 먼저 `hub init`을 실행하세요."))
            self._conn = db.connect(self.settings.db_path)
            db.migrate(self._conn, self.settings.general.search_tokenizer)
        return self._conn


def _fatal(msg: str) -> int:
    err(f"error: {msg}")
    return EXIT_FATAL


# ------------------------------------------------------------------ 명령


def cmd_init(args: argparse.Namespace) -> int:
    root = Path(os.environ.get("HUB_ROOT", Path.cwd())).resolve()
    cfg = root / "config.toml"
    wrote_config = False
    if args.force_config or not cfg.exists():
        cfg.write_text(resources.files("hub").joinpath("default_config.toml").read_text(encoding="utf-8"))
        wrote_config = True
    ctx = Ctx(args)
    s = ctx.settings
    created_dirs = [d for d in (s.data_dir, s.wiki_dir, s.log_dir) if not d.exists()]
    for d in (s.data_dir, s.log_dir, *(s.wiki_dir / f for f in WIKI_FOLDERS)):
        d.mkdir(parents=True, exist_ok=True)
    ensure_template(s.wiki_dir)

    db_existed = s.db_path.exists()
    conn = db.connect(s.db_path)
    try:
        migrated = db.migrate(conn, s.general.search_tokenizer)
    except db.FtsUnavailable as e:
        return _fatal(str(e))

    gi = s.root / ".gitignore"
    entries = gi.read_text().split() if gi.exists() else []
    missing = [x for x in GITIGNORE_REQUIRED if x not in entries]
    if missing:
        err(f"warn: .gitignore에 {missing} 없음 — 커밋 전에 추가하세요 (SPEC §5.1)")

    if db_existed and not migrated and not created_dirs and not wrote_config:
        out("already initialized")
    else:
        out(f"initialized: {s.db_path.relative_to(s.root)} · wiki/ · logs/ (schema v{db.schema_version(conn)})")
    return EXIT_OK


def _source_names(arg: str) -> list[str]:
    return list(SOURCES) if arg == "all" else [arg]


def cmd_sync(args: argparse.Namespace, ctx: Ctx | None = None) -> int:
    ctx = ctx or Ctx(args)
    since = parse_duration(args.since) if args.since and args.since[-1] in "dhm" else None
    if args.since and since is None:
        since = ctx.clock.now() - from_iso(args.since)
    results = []
    for src in build_sources(ctx.settings, _source_names(args.source), clock=ctx.clock, run_id=ctx.run_id):
        try:
            results.append(
                sync_source(
                    ctx.conn,
                    src,
                    ctx.settings,
                    run_id=ctx.run_id,
                    clock=ctx.clock,
                    redactor=ctx.redactor,
                    dry_run=args.dry_run,
                    since=since,
                    full=args.full,
                    limit=args.limit,
                    scope_filter=args.scope,
                )
            )
        finally:
            src.client.close()
    for r in results:
        for line in format_result(r):
            out(line)
    if args.dry_run:
        out("dry-run: 0 rows written, cursor unchanged")
    elif any(r.scopes for r in results):
        rebuild_index(ctx.conn)
    return exit_code(results)


def _llm(ctx: Ctx):  # noqa: ANN202
    try:
        return make_llm(ctx.settings)
    except LlmError as e:
        raise SystemExit(_fatal(str(e))) from e


def cmd_compile(args: argparse.Namespace, ctx: Ctx | None = None) -> int:
    ctx = ctx or Ctx(args)
    since = to_iso(from_iso(args.since + "T00:00:00+09:00")) if args.since else None
    rep = run_compile(
        ctx.conn,
        ctx.settings,
        run_id=ctx.run_id,
        now=ctx.clock.now(),
        llm=_llm(ctx),
        dry_run=args.dry_run,
        max_batches=args.max_batches,
        since=since,
        only_section=args.only,
        review=args.review,
    )
    out(rep.summary())
    if rep.pages:
        out("pages touched: " + ", ".join(sorted(rep.pages)))
    if rep.remaining:
        out(f"남은 항목 {rep.remaining} (다음 실행에서 계속)")
    if args.dry_run:
        path = ctx.settings.log_dir / f"compile-preview-{ctx.run_id}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n\n".join(rep.preview) or "(변경 없음)", encoding="utf-8")
        out(f"dry-run: preview → {path.relative_to(ctx.settings.root)} (wiki/·DB 불변)")
    return EXIT_PARTIAL if rep.quarantined else EXIT_OK


def cmd_digest(args: argparse.Namespace, ctx: Ctx | None = None) -> int:
    ctx = ctx or Ctx(args)
    day = date.fromisoformat(args.date) if args.date else None
    path, block = run_digest(ctx.conn, ctx.settings, now=ctx.clock.now(), day=day, dry_run=args.dry_run or args.stdout)
    if args.stdout or args.dry_run:
        out(block)
    else:
        out(f"digest → {path.relative_to(ctx.settings.root)}")
    return EXIT_OK


@contextlib.contextmanager
def _lock(path: Path) -> Iterator[bool]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def cmd_run_daily(args: argparse.Namespace) -> int:
    ctx = Ctx(args)
    with _lock(ctx.settings.data_dir / ".lock") as acquired:
        if not acquired:
            ctx.log.info("run.skipped", extra={"reason": "locked"})
            err("다른 실행이 진행 중 — 건너뜀")
            return EXIT_OK
        ns = argparse.Namespace
        code_sync = cmd_sync(
            ns(source=args.source, scope=None, since=None, full=False, dry_run=args.dry_run, limit=None), ctx
        )
        code_compile = cmd_compile(ns(since=None, only=None, max_batches=None, dry_run=args.dry_run, review=False), ctx)
        code_digest = cmd_digest(ns(date=None, stdout=False, dry_run=args.dry_run), ctx)
        if not args.dry_run:
            write_view(ctx.conn, ctx.settings)
        report = maintenance.status(ctx.conn, ctx.settings, ctx.clock.now())
        err(maintenance.format_status(report, ctx.clock.now()))
        code = max(code_sync, code_compile, code_digest)
        ctx.log.info("run.daily.end", extra={"exit": code})
        return code


def cmd_view(args: argparse.Namespace) -> int:
    ctx = Ctx(args)
    path = write_view(ctx.conn, ctx.settings)
    out(f"view → {path.relative_to(ctx.settings.root)}")
    if args.open:
        subprocess.run(["open", str(path)], check=False)  # noqa: S603,S607 - 로컬 파일을 기본 브라우저로
    return EXIT_OK


def cmd_serve(args: argparse.Namespace) -> int:
    ctx = Ctx(args)
    ctx.conn  # noqa: B018 - DB 존재 확인(없으면 init 안내)
    server = make_server(ctx.settings, args.port, offline=args.offline)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    out(f"업무 허브 화면: {url}  (이 컴퓨터에서만 열림 · 끄려면 Ctrl+C)")
    if args.open:
        subprocess.run(["open", url], check=False)  # noqa: S603,S607
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return EXIT_OK


def cmd_search(args: argparse.Namespace) -> int:
    ctx = Ctx(args)
    since = to_iso(from_iso(args.since + "T00:00:00+09:00")) if args.since else None
    rows = search(ctx.conn, args.query, limit=args.limit, source=args.source, container=args.container, since=since)
    if args.json:
        out(json.dumps(rows, ensure_ascii=False))
    else:
        for r in rows:
            snip = " ".join(f"{r['title'] or ''} {r['snip'] or ''}".split())
            out(f"{(r['updated_at'] or '')[:10]} [{r['source']}/{r['kind']}] {snip}")
            out(f"    {r['permalink'] or '(링크 없음)'}")
    if not rows:
        hint = "" if uses_fts(args.query) else " (3자 미만 질의는 부분일치 검색으로 처리했습니다)"
        err(f"결과 없음{hint}")
    elif not uses_fts(args.query):
        err("2자 질의는 부분일치 검색으로 처리했습니다")
    return EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    ctx = Ctx(args)
    now = ctx.clock.now()
    report = maintenance.status(ctx.conn, ctx.settings, now)
    out(json.dumps(report, ensure_ascii=False) if args.json else maintenance.format_status(report, now))
    if args.assert_fresh and not maintenance.is_fresh(report, parse_duration(args.assert_fresh), now):
        err(f"stale: 활성 소스 중 {args.assert_fresh} 안에 성공하지 못한 것이 있습니다")
        return EXIT_FATAL
    return EXIT_OK


def cmd_doctor(args: argparse.Namespace) -> int:
    ctx = Ctx(args)
    conn = ctx.conn if ctx.settings.db_path.exists() else None
    checks = run_doctor(conn, ctx.settings, fix_permissions=args.fix_permissions, check_tokens=not ctx.settings.offline)
    out(format_checks(checks))
    return EXIT_DOCTOR if any(c.level == FAIL for c in checks) else EXIT_OK


def cmd_backup(args: argparse.Namespace) -> int:
    ctx = Ctx(args)
    path = maintenance.backup(ctx.conn, ctx.settings, ctx.clock.now(), Path(args.out) if args.out else None)
    out(f"backup → {path}")
    return EXIT_OK


def cmd_purge(args: argparse.Namespace) -> int:
    ctx = Ctx(args)
    older = parse_duration(args.older_than or f"{ctx.settings.general.retention_days}d")
    if older.days == 0:
        out("retention_days=0 (무제한) — 삭제하지 않음")
        return EXIT_OK
    res = maintenance.purge(
        ctx.conn,
        ctx.settings,
        now=ctx.clock.now(),
        older_than=older,
        source=args.source,
        dry_run=args.dry_run,
        yes=args.yes,
    )
    if res.deleted:
        out(f"deleted {res.deleted} (backup → {res.backup_path})")
    else:
        out(f"삭제 대상 {res.candidates}건 — {'dry-run' if args.dry_run else '--yes 없이는 삭제하지 않음'}")
    return EXIT_OK


def cmd_reindex(args: argparse.Namespace) -> int:
    ctx = Ctx(args)
    maintenance.reindex(ctx.conn)
    out("FTS rebuild 완료")
    return EXIT_OK


def cmd_reconcile(args: argparse.Namespace) -> int:
    ctx = Ctx(args)
    code = EXIT_OK
    for src in build_sources(ctx.settings, _source_names(args.source), clock=ctx.clock, run_id=ctx.run_id):
        if not src.enabled():
            out(f"[{src.name}] skipped ({src.disabled_reason()})")
            continue
        try:
            checked, missing = reconcile_source(ctx.conn, src, clock=ctx.clock, dry_run=args.dry_run)
            out(f"[{src.name}] checked {checked}  missing {missing}{' (dry-run)' if args.dry_run else ''}")
        except Exception as e:  # noqa: BLE001 - 소스별 격리 후 보고
            ctx.log.error("reconcile.error", extra={"source": src.name, "error": str(e)})
            err(f"[{src.name}] error: {e}")
            code = EXIT_PARTIAL
        finally:
            src.client.close()
    return code


# ------------------------------------------------------------------ 파서


def _add(
    sub: argparse._SubParsersAction, name: str, help_: str, example: str, fn: Callable[..., int]
) -> argparse.ArgumentParser:
    p = sub.add_parser(
        name,
        help=help_,
        description=help_,
        epilog=f"예시: {example}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.set_defaults(fn=fn)
    return p


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hub", description="로컬 퍼스트 사내 위키 허브 (읽기 전용 수집 → SQLite → 위키)"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    src_choices = ["all", *SOURCES]

    p = _add(sub, "init", "디렉터리·DB·.gitignore 확인·FTS 점검", "hub init", cmd_init)
    p.add_argument("--force-config", action="store_true", help="config.toml을 기본값으로 다시 쓴다")

    p = _add(sub, "sync", "소스 증분 수집 (읽기 전용)", "hub sync --source clickup --dry-run", cmd_sync)
    p.add_argument("--source", choices=src_choices, default="all")
    p.add_argument("--scope", help="scope id 또는 라벨 하나만")
    p.add_argument("--since", help="ISO 시각 또는 7d/26h (워터마크 무시)")
    p.add_argument("--full", action="store_true", help="워터마크 무시하고 backfill 기간 전체 재스캔")
    p.add_argument("--dry-run", action="store_true", help="읽기만, DB 0 변경")
    p.add_argument("--limit", type=int, help="소스당 최대 레코드 수")
    p.add_argument("--offline", action="store_true", help="tests/fixtures 재생 (테스트 전용)")

    p = _add(sub, "compile", "미컴파일 항목을 위키에 반영", "hub compile --dry-run", cmd_compile)
    p.add_argument("--since", help="YYYY-MM-DD 이후 항목만")
    p.add_argument("--only", choices=["status", "decisions", "questions", "risks", "tasks", "notes"])
    p.add_argument("--max-batches", type=int)
    p.add_argument("--dry-run", action="store_true", help="diff를 logs/compile-preview-*.md로만")
    p.add_argument("--review", action="store_true", help="격리된 항목만 다시 시도")
    p.add_argument("--offline", action="store_true")

    p = _add(sub, "digest", "날짜별 다이제스트 생성", "hub digest --stdout", cmd_digest)
    p.add_argument("--date", help="YYYY-MM-DD (KST)")
    p.add_argument("--stdout", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--offline", action="store_true")

    p = _add(sub, "run-daily", "sync → compile → digest → status", "hub run-daily", cmd_run_daily)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--source", choices=src_choices, default="all")
    p.add_argument("--offline", action="store_true")

    p = _add(sub, "view", "브리핑+전체 글 화면(data/view.html) 생성", "hub view --open", cmd_view)
    p.add_argument("--open", action="store_true", help="생성 후 기본 브라우저로 연다")

    p = _add(sub, "serve", "로컬 화면 서버(127.0.0.1) + '지금 업데이트' 버튼", "hub serve --open", cmd_serve)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--open", action="store_true", help="기본 브라우저로 연다")
    p.add_argument("--offline", action="store_true", help="버튼 실행 시 픽스처 재생 (데모·테스트용)")

    p = _add(sub, "search", "로컬 전문검색 (3자 미만은 LIKE)", 'hub search "결제"', cmd_search)
    p.add_argument("query")
    p.add_argument("--source", choices=list(SOURCES))
    p.add_argument("--container")
    p.add_argument("--since", help="YYYY-MM-DD")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--json", action="store_true")

    p = _add(sub, "status", "소스별 마지막 성공·미컴파일·격리 요약", "hub status --assert-fresh 26h", cmd_status)
    p.add_argument("--json", action="store_true")
    p.add_argument("--assert-fresh", help="예: 26h — 넘으면 exit 1")

    p = _add(sub, "doctor", "환경·권한·시크릿·FTS 점검", "hub doctor --fix-permissions", cmd_doctor)
    p.add_argument("--fix-permissions", action="store_true", help=".env 권한을 600으로")
    p.add_argument("--offline", action="store_true", help="토큰 유효성(네트워크) 점검 생략")

    p = _add(sub, "backup", "VACUUM INTO 백업", "hub backup --out /tmp/hub.db", cmd_backup)
    p.add_argument("--out")

    p = _add(sub, "purge", "보존 기간 초과 항목 삭제 (--yes 필수)", "hub purge --older-than 365d --dry-run", cmd_purge)
    p.add_argument("--older-than", help="예: 365d (기본: retention_days)")
    p.add_argument("--source", choices=list(SOURCES))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--yes", action="store_true")

    _add(sub, "reindex", "FTS 인덱스 rebuild", "hub reindex", cmd_reindex)

    p = _add(
        sub,
        "reconcile",
        "소스에 없는 항목을 missing으로 표시(삭제 안 함)",
        "hub reconcile --source slack --dry-run",
        cmd_reconcile,
    )
    p.add_argument("--source", choices=src_choices, default="all")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--offline", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.fn(args))
    except KeyboardInterrupt:
        err("중단됨")
        return EXIT_INTERRUPTED
    except SystemExit as e:
        return int(e.code or 0)


if __name__ == "__main__":
    sys.exit(main())
