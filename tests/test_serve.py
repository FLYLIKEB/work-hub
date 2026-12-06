"""hub serve: 실행 요청 인가 규칙과 단일 실행 보장 (소켓 없이)."""

from __future__ import annotations

import sys

import pytest

from hub.serve import Runner, authorized, run_daily_cmd

TOKEN = "t0ken"


@pytest.mark.parametrize(
    ("host", "sent", "ok"),
    [
        ("127.0.0.1:8765", TOKEN, True),
        ("localhost:8765", TOKEN, True),
        ("127.0.0.1:8765", None, False),
        ("127.0.0.1:8765", "wrong", False),
        ("evil.example.com:8765", TOKEN, False),
        (None, TOKEN, False),
    ],
)
def test_authorized_requires_localhost_host_and_token(host: str | None, sent: str | None, ok: bool) -> None:
    assert authorized(host, sent, TOKEN) is ok


def test_runner_refuses_second_start_while_running() -> None:
    r = Runner([sys.executable, "-c", "import sys; sys.stdin.read()"], {})
    assert r.start() is True
    assert r.start() is False
    r.thread.join(timeout=10)  # stdin 없음 → 즉시 EOF로 종료


def test_runner_records_exit_code_and_output() -> None:
    r = Runner([sys.executable, "-c", "import sys; sys.stderr.write('boom'); sys.exit(2)"], {})
    r.start()
    r.thread.join(timeout=10)
    last = r.snapshot()["last"]
    assert r.snapshot()["running"] is False and last["exit"] == 2 and "boom" in last["output"]


def test_run_daily_cmd_passes_offline_flag() -> None:
    assert run_daily_cmd(True)[-2:] == ["run-daily", "--offline"]
