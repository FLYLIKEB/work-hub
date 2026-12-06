"""환경·권한·시크릿·FTS 점검 (SPEC §11.6). fail이 하나라도 있으면 exit 3."""

from __future__ import annotations

import shutil
import sqlite3
import stat
import subprocess
from contextlib import closing, nullcontext
from dataclasses import dataclass
from pathlib import Path

from hub import db
from hub.config import Settings
from hub.http import SourceError
from hub.redaction import Redactor

OK, WARN, FAIL = "ok", "warn", "fail"
SYNC_MARKERS = ("Mobile Documents", "CloudStorage", "Dropbox", "Google Drive", "OneDrive", "iCloud")
TCC_DIRS = ("Documents", "Desktop", "Downloads")
REQUIRED_IGNORES = (".env", "data/", "wiki/", "logs/")
MAX_SCAN_BYTES = 2_000_000


@dataclass
class Check:
    name: str
    level: str
    message: str


def run_doctor(
    conn: sqlite3.Connection | None,
    settings: Settings,
    *,
    fix_permissions: bool = False,
    check_tokens: bool = True,
) -> list[Check]:
    checks: list[Check] = []
    add = checks.append
    redactor = Redactor(settings.redaction.patterns, settings.redaction.replacement)

    # FTS / DB
    with nullcontext(conn) if conn is not None else closing(sqlite3.connect(":memory:")) as probe:
        try:
            db.check_fts(probe, settings.general.search_tokenizer)
            add(
                Check("fts", OK, f"FTS5 tokenize={settings.general.search_tokenizer} (SQLite {sqlite3.sqlite_version})")
            )
        except db.FtsUnavailable as e:
            add(Check("fts", FAIL, str(e)))
    if conn is not None:
        qc = db.quick_check(conn)
        add(Check("db.integrity", OK if qc == "ok" else FAIL, f"PRAGMA quick_check → {qc}"))
    else:
        add(Check("db", WARN, "DB 없음 — `hub init` 실행 필요"))

    # .env 권한
    env = settings.root / ".env"
    if env.exists():
        mode = stat.S_IMODE(env.stat().st_mode)
        if mode != 0o600 and fix_permissions:
            env.chmod(0o600)
            mode = 0o600
        add(Check(".env", OK if mode == 0o600 else FAIL, f"권한 {oct(mode)} (600 필요, --fix-permissions)"))
    else:
        add(Check(".env", WARN, ".env 없음 — 토큰이 없으면 모든 소스가 skip 됩니다"))

    # 시크릿 패턴: config.toml · wiki/ · logs/
    leaked = [str(p.relative_to(settings.root)) for p in _scan_targets(settings) if _has_secret(p, redactor)]
    add(Check("secrets", FAIL if leaked else OK, f"시크릿 패턴 발견: {', '.join(leaked[:5])}" if leaked else "없음"))

    # 위치
    root = str(settings.root)
    if any(m in root for m in SYNC_MARKERS):
        add(Check("location", FAIL, f"외부 동기화 폴더 안에 있음: {root} (S-1)"))
    elif any(str(Path.home() / d) in root for d in TCC_DIRS):
        add(Check("location", WARN, "보호 폴더(Documents/Desktop/Downloads) — launchd가 TCC로 실패할 수 있음 (§5.2)"))
    else:
        add(Check("location", OK, root))

    # .gitignore
    missing = missing_gitignores(settings.root)
    add(Check(".gitignore", FAIL if missing else OK, f"누락: {missing}" if missing else "필수 항목 포함"))

    # plist
    plist = Path.home() / "Library" / "LaunchAgents" / f"{settings.launchd.label}.plist"
    if plist.exists() and shutil.which("plutil"):
        r = subprocess.run(["plutil", "-lint", str(plist)], capture_output=True, text=True, check=False)
        add(Check("launchd", OK if r.returncode == 0 else FAIL, r.stdout.strip() or r.stderr.strip()))
    else:
        add(Check("launchd", WARN, "LaunchAgent 미등록 (README §자동화)"))

    # 설정 안내
    if settings.github.enabled and not settings.github.repos:
        add(Check("github", WARN, "github.repos 비어 있음 — GitHub 커넥터 비활성"))

    # 디스크
    free = shutil.disk_usage(settings.root).free
    add(Check("disk", OK if free > 1_000_000_000 else WARN, f"여유 {free // 1_000_000:,} MB"))

    if check_tokens:
        checks += _token_checks(settings)
    return checks


def missing_gitignores(root: Path) -> list[str]:
    path = root / ".gitignore"
    entries = path.read_text().split() if path.exists() else []
    return [entry for entry in REQUIRED_IGNORES if entry not in entries]


def _scan_targets(settings: Settings) -> list[Path]:
    targets = [settings.root / "config.toml"]
    for d in (settings.wiki_dir, settings.log_dir):
        if d.exists():
            targets += [p for p in d.rglob("*") if p.is_file() and ".hub-history" not in p.parts]
    return [p for p in targets if p.exists()]


def _has_secret(path: Path, redactor: Redactor) -> bool:
    if path.stat().st_size > MAX_SCAN_BYTES:
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return False
    if path.name == "config.toml":  # 패턴 정의 줄 자체는 제외
        text = "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith('"'))
    return redactor.contains_secret(text)


def _token_checks(settings: Settings) -> list[Check]:
    from hub.sources.clickup import API as CLICKUP_API
    from hub.sources.clickup import ClickUpSource
    from hub.sources.github import API as GITHUB_API
    from hub.sources.github import GitHubSource
    from hub.sources.slack import SlackSource

    out: list[Check] = []
    probes = [
        (ClickUpSource(settings), lambda s: s.client.get_json(f"{CLICKUP_API}/user")),
        (GitHubSource(settings), lambda s: s.client.get_json(f"{GITHUB_API}/user")),
        (SlackSource(settings), lambda s: s.call("auth.test")),
    ]
    for src, probe in probes:
        with closing(src.client):
            if not src.enabled():
                out.append(Check(f"token.{src.name}", WARN, f"skip — {src.disabled_reason()}"))
                continue
            try:
                probe(src)
                out.append(Check(f"token.{src.name}", OK, "유효"))
            except SourceError as e:
                out.append(Check(f"token.{src.name}", FAIL if not e.transient else WARN, str(e)))
    return out


def format_checks(checks: list[Check]) -> str:
    icon = {OK: "✓", WARN: "!", FAIL: "✗"}
    return "\n".join(f"{icon[c.level]} {c.name:<16} {c.message}" for c in checks)
