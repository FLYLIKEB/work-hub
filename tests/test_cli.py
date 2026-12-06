"""CLI: --help(AC-1) · init(AC-2) · 오프라인 전체 파이프라인(AC-10, AC-4) · 시크릿(AC-8) · plist(AC-11)."""

from __future__ import annotations

import plistlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from hub.cli import build_parser, main
from hub.config import RedactionCfg
from hub.redaction import Redactor

REPO = Path(__file__).resolve().parents[1]
COMMANDS = [
    "init",
    "sync",
    "compile",
    "digest",
    "run-daily",
    "search",
    "status",
    "doctor",
    "backup",
    "purge",
    "reindex",
    "reconcile",
    "view",
    "serve",
]


@pytest.mark.parametrize("cmd", COMMANDS)
def test_every_command_help_has_example(cmd: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as e:
        build_parser().parse_args([cmd, "--help"])
    assert e.value.code == 0 and "예시:" in capsys.readouterr().out


def test_unknown_command_exits_nonzero() -> None:
    with pytest.raises(SystemExit) as e:
        build_parser().parse_args(["nope"])
    assert e.value.code != 0


def test_init_twice_reports_already_initialized(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["init"]) == 0
    capsys.readouterr()
    assert main(["init"]) == 0
    assert capsys.readouterr().out.strip() == "already initialized"


def test_run_daily_offline_builds_wiki_with_links(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    main(["init"])
    assert main(["run-daily", "--offline"]) == 0
    wiki = root / "wiki"
    lines = [
        ln
        for p in wiki.rglob("*.md")
        if "_templates" not in p.parts
        for ln in p.read_text().splitlines()
        if ln.startswith("- ") and ln != "- 없음"
    ]
    assert (wiki / "01_Projects" / "payments.md").exists()
    assert lines and all(re.search(r"\]\(https?://", ln) for ln in lines)

    snapshot = {p: p.read_text() for p in wiki.rglob("*.md") if "05_Daily_Digest" not in p.parts}
    assert main(["run-daily", "--offline"]) == 0  # 2회차: 중복 0
    assert {p: p.read_text() for p in snapshot} == snapshot


def test_sync_dry_run_offline_prints_window(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    main(["init"])
    capsys.readouterr()
    assert main(["sync", "--source", "clickup", "--dry-run", "--offline"]) == 0
    out = capsys.readouterr().out
    assert "window=" in out and "dry-run: 0 rows written, cursor unchanged" in out


def test_status_json_and_backup(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    main(["init"])
    main(["run-daily", "--offline"])
    assert main(["backup"]) == 0
    assert list((root / "data" / "backups").glob("hub-*.db"))
    capsys.readouterr()
    assert main(["status", "--json"]) == 0
    assert '"items"' in capsys.readouterr().out


def test_purge_without_yes_deletes_nothing(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    main(["init"])
    main(["sync", "--offline"])
    capsys.readouterr()
    assert main(["purge", "--older-than", "1d"]) == 0
    assert "--yes 없이는 삭제하지 않음" in capsys.readouterr().out


def test_no_secrets_in_db_wiki_logs(root: Path) -> None:
    main(["init"])
    fixture = REPO / "tests" / "fixtures" / "slack" / "api__conversations.history.json"
    secret = "xoxb-1234567890-SECRETVALUE"
    patched = fixture.read_text().replace("배포는 내일 오전", f"배포는 내일 오전 {secret}")
    alt = root / "fx"
    shutil.copytree(REPO / "tests" / "fixtures", alt / "fixtures")
    (alt / "fixtures" / "slack" / fixture.name).write_text(patched)
    import hub.sources.base as base

    original = base.FIXTURES_DIR
    base.FIXTURES_DIR = alt / "fixtures"
    try:
        main(["run-daily", "--offline"])
    finally:
        base.FIXTURES_DIR = original
    for p in [root / "data" / "hub.db", *(root / "wiki").rglob("*"), *(root / "logs").rglob("*")]:
        if p.is_file():
            assert secret.encode() not in p.read_bytes(), p


def test_doctor_flags_env_permissions(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    main(["init"])
    env = root / ".env"
    env.write_text("SLACK_TOKEN=\n")
    env.chmod(0o644)
    assert main(["doctor", "--offline"]) == 3
    assert main(["doctor", "--offline", "--fix-permissions"]) == 0


# ---------------------------------------------------------------- gitignore / plist / fixtures


def test_gitignore_has_required_entries() -> None:
    entries = (REPO / ".gitignore").read_text().split()
    assert {".env", "data/", "wiki/", "logs/", "!.env.example"} <= set(entries)


@pytest.mark.skipif(shutil.which("git") is None, reason="git 없음")
def test_git_check_ignore_covers_private_paths() -> None:
    paths = [".env", "data/hub.db", "wiki/a.md", "logs/x.jsonl"]
    r = subprocess.run(["git", "check-ignore", *paths], cwd=REPO, capture_output=True, text=True, check=False)
    assert r.stdout.split() == paths


def test_plist_template_valid_with_ten_weekday_slots() -> None:
    data = plistlib.loads((REPO / "scripts" / "com.example.wikihub.daily.plist").read_bytes())
    slots = data["StartCalendarInterval"]
    assert len(slots) == 10 and {s["Weekday"] for s in slots} == {1, 2, 3, 4, 5}
    assert {(s["Hour"], s["Minute"]) for s in slots} == {(9, 30), (19, 30)}


def test_plist_and_scripts_contain_no_secrets() -> None:
    red = Redactor(RedactionCfg().patterns)
    for p in (REPO / "scripts").iterdir():
        assert not red.contains_secret(p.read_text()), p


def test_fixtures_are_scrubbed() -> None:
    red = Redactor(RedactionCfg().patterns)
    email = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
    for p in (REPO / "tests" / "fixtures").rglob("*.json"):
        text = p.read_text()
        assert not red.contains_secret(text) and not email.search(text), p


def test_view_is_self_contained_and_dedupes_brief(root: Path) -> None:
    import json

    main(["init"])
    assert main(["run-daily", "--offline"]) == 0
    html = (root / "data" / "view.html").read_text(encoding="utf-8")
    assert not re.search(r"<(?:script|link|img)[^>]+(?:src|href)=", html), "외부 리소스 로드 금지"
    data = json.loads(re.search(r"const D=(.*);\n", html)[1].replace("<\\/", "</"))
    urls = [r["url"] for b in data["brief"] for r in b["rows"]]
    assert urls and len(urls) == len(set(urls)), "브리핑에서 한 글은 한 칸에만"
    assert sum(b["total"] for b in data["brief"]) == len(urls) + sum(
        len(r["also"]) for b in data["brief"] for r in b["rows"]
    )
    assert data["items"] and all(i["url"].startswith("https://") for i in data["items"])


@pytest.mark.parametrize("entries", [None, ".env\nwiki/\n"])
def test_init_and_doctor_report_same_missing_ignores(
    root: Path, capsys: pytest.CaptureFixture[str], entries: str | None
) -> None:
    path = root / ".gitignore"
    if entries is None:
        path.unlink()
        expected = [".env", "data/", "wiki/", "logs/"]
    else:
        path.write_text(entries)
        expected = ["data/", "logs/"]
    assert main(["init"]) == 0
    assert str(expected) in capsys.readouterr().err
    assert main(["doctor", "--offline"]) == 3
    assert str(expected) in capsys.readouterr().out


def test_disabled_sources_close_clients(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hub.config import load_settings
    from hub.doctor import run_doctor
    from hub.http import ReadOnlyClient

    (root / "config.toml").write_text("[clickup]\nenabled=false\n[github]\nenabled=false\n[slack]\nenabled=false\n")
    closed: list[ReadOnlyClient] = []
    close = ReadOnlyClient.close

    def track_close(client: ReadOnlyClient) -> None:
        close(client)
        closed.append(client)

    monkeypatch.setattr(ReadOnlyClient, "close", track_close)
    assert main(["reconcile", "--offline"]) == 0
    assert len(closed) == 3
    run_doctor(None, load_settings(root))
    assert len(set(closed)) == 6


def test_offline_flag_is_local_to_one_command(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hub.cli import Ctx

    monkeypatch.delenv("HUB_OFFLINE", raising=False)
    args = build_parser()
    assert Ctx(args.parse_args(["sync", "--offline"])).settings.offline
    assert not Ctx(args.parse_args(["sync"])).settings.offline


def test_commands_release_their_db_connections(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    from hub import db

    opened = []
    connect = db.connect

    def capture(path: Path) -> sqlite3.Connection:
        conn = connect(path)
        opened.append(conn)
        return conn

    monkeypatch.setattr(db, "connect", capture)
    for args in (["init"], ["status"], ["run-daily", "--offline"]):
        assert main(args) == 0
        assert len(opened) == 1
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            opened.pop().execute("SELECT 1")
