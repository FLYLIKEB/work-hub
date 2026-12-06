"""`hub serve`: 127.0.0.1 전용 로컬 서버. 화면 + '지금 실행' 버튼.

- 바인딩은 127.0.0.1만 (외부 노출 없음). Host 헤더도 localhost만 허용(DNS rebinding 방지).
- 실행 요청(POST)은 서버 기동 시 만든 토큰이 헤더에 있어야 한다(다른 사이트의 CSRF 방지).
- 실행은 `hub run-daily` 하위 프로세스: launchd와 같은 락(data/.lock)을 쓰므로 동시 실행되지 않는다.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from hub import db
from hub.config import Settings
from hub.view import render_view

ALLOWED_HOSTS = ("127.0.0.1", "localhost")
LOG_TAIL = 4000


def _local_host(host: str | None) -> bool:
    return (host or "").rsplit(":", 1)[0] in ALLOWED_HOSTS


def authorized(host: str | None, sent_token: str | None, token: str) -> bool:
    """POST 허용 조건: localhost Host + 일치하는 토큰."""
    return _local_host(host) and bool(sent_token) and secrets.compare_digest(sent_token or "", token)


class Runner:
    """한 번에 하나의 run-daily만. 상태는 메모리에만 둔다."""

    def __init__(self, cmd: list[str], env: dict[str, str]) -> None:
        self.cmd, self.env = cmd, env
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.state: dict[str, Any] = {"running": False, "last": None}

    def start(self) -> bool:
        with self.lock:
            if self.state["running"]:
                return False
            self.state["running"] = True
            self.state["started_at"] = _now()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return True

    def _run(self) -> None:
        try:
            p = subprocess.run(self.cmd, env=self.env, capture_output=True, text=True, check=False)  # noqa: S603
            code, output = p.returncode, (p.stdout + p.stderr)[-LOG_TAIL:]
        except OSError as e:
            code, output = 1, str(e)
        with self.lock:
            self.state = {
                "running": False,
                "last": {
                    "started_at": self.state.get("started_at"),
                    "ended_at": _now(),
                    "exit": code,
                    "output": output,
                },
            }

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.state)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def run_daily_cmd(offline: bool) -> list[str]:
    return [sys.executable, "-m", "hub.cli", "run-daily", *(["--offline"] if offline else [])]


def make_server(settings: Settings, port: int, *, offline: bool = False) -> ThreadingHTTPServer:
    release = os.environ.get("HUB_RELEASE", "")
    token = secrets.token_urlsafe(24)
    runner = Runner(run_daily_cmd(offline), {**os.environ, "HUB_ROOT": str(settings.root)})

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # 접근 로그는 남기지 않는다(stderr 소음)
            return

        def _send(self, status: int, body: str, ctype: str = "application/json; charset=utf-8") -> None:
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            if len(release) == 40 and all(c in "0123456789abcdef" for c in release):
                self.send_header("X-Hub-Revision", release)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if not _local_host(self.headers.get("Host")):
                return self._send(HTTPStatus.FORBIDDEN, '{"error":"host"}')
            if self.path == "/api/status":
                return self._send(HTTPStatus.OK, json.dumps(runner.snapshot(), ensure_ascii=False))
            if self.path in ("/", "/index.html"):
                conn = db.connect(settings.db_path)
                try:
                    page = render_view(conn, settings, serve={"token": token})
                finally:
                    conn.close()
                return self._send(HTTPStatus.OK, page, "text/html; charset=utf-8")
            return self._send(HTTPStatus.NOT_FOUND, '{"error":"not found"}')

        def do_POST(self) -> None:  # noqa: N802
            if not authorized(self.headers.get("Host"), self.headers.get("X-Hub-Token"), token):
                return self._send(HTTPStatus.FORBIDDEN, '{"error":"forbidden"}')
            if self.path != "/api/run":
                return self._send(HTTPStatus.NOT_FOUND, '{"error":"not found"}')
            if not runner.start():
                return self._send(HTTPStatus.CONFLICT, '{"error":"already running"}')
            return self._send(HTTPStatus.ACCEPTED, '{"started":true}')

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.runner = runner  # type: ignore[attr-defined]
    return server
