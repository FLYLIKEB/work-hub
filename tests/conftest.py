"""공통 픽스처: 네트워크 차단, 임시 루트/DB, 주입 시계."""

from __future__ import annotations

import socket
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hub import db
from hub.config import Settings, load_settings
from hub.timeutil import FakeClock

REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 6, 3, 0, tzinfo=UTC)  # 2026-12-06 12:00 KST

TEST_CONFIG = """
[general]
retention_days = 90

[me]
clickup_user_id = 1001
github_login = "me-dev"
slack_user_id = "U0000000001"

[clickup]
min_interval_s = 0

[github]
repos = ["example-org/api"]
min_interval_s = 0

[slack]
enabled = true
workspace_url = "https://example.slack.com"
min_interval_s = 0

[projects]
"01_Projects/payments" = ["결제", "payment", "pg사"]
"01_Projects/launch" = ["런칭"]
"02_Systems/deploy" = ["배포"]
"""


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def guard(*_: object, **__: object) -> None:
        raise RuntimeError("테스트 중 실제 네트워크 연결 시도")

    monkeypatch.setattr(socket.socket, "connect", guard)
    monkeypatch.setattr(socket.socket, "connect_ex", guard)


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "config.toml").write_text(TEST_CONFIG, encoding="utf-8")
    (tmp_path / ".gitignore").write_text((REPO / ".gitignore").read_text(), encoding="utf-8")
    monkeypatch.setenv("HUB_ROOT", str(tmp_path))
    monkeypatch.setenv("HUB_OFFLINE", "1")
    for k in ("CLICKUP_API_TOKEN", "GITHUB_TOKEN", "SLACK_TOKEN", "ENABLE_SLACK", "HUB_LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


@pytest.fixture
def settings(root: Path) -> Settings:
    return load_settings(root)


@pytest.fixture
def conn(settings: Settings) -> sqlite3.Connection:
    c = db.connect(settings.db_path)
    db.migrate(c)
    return c


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)
