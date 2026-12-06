"""JSONL 구조화 로깅 + run_id (SPEC §13.1). 본문·토큰·헤더는 남기지 않는다(S-10)."""

from __future__ import annotations

import json
import logging
import sys
import uuid
from collections.abc import MutableMapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hub.redaction import Redactor

ROOT_LOGGER = "hub"
_STD_ATTRS = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}
_redactor: Redactor | None = None
_file_handler: logging.FileHandler | None = None


class JsonlFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        d: dict[str, Any] = {
            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        d.update({k: v for k, v in record.__dict__.items() if k not in _STD_ATTRS})
        if record.exc_info:
            d["exc"] = self.formatException(record.exc_info)[-2000:]
        line = json.dumps(d, ensure_ascii=False, default=str)
        return _redactor.text(line) if _redactor else line


class HumanFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = " ".join(f"{k}={v}" for k, v in record.__dict__.items() if k not in _STD_ATTRS and k != "run_id")
        line = f"{record.levelname.lower()}: {record.getMessage()} {fields}".rstrip()
        return _redactor.text(line) if _redactor else line


class RunAdapter(logging.LoggerAdapter):
    """extra를 덮어쓰지 않고 병합한다."""

    def process(self, msg: Any, kwargs: MutableMapping[str, Any]) -> tuple[Any, MutableMapping[str, Any]]:
        kwargs["extra"] = {**(self.extra or {}), **kwargs.get("extra", {})}
        return msg, kwargs


def new_run_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]


def setup_logging(log_dir: Path | None, level: str = "INFO", redactor: Redactor | None = None) -> None:
    global _redactor, _file_handler
    _redactor = redactor
    logger = logging.getLogger(ROOT_LOGGER)
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
    if _file_handler is not None:
        _file_handler.close()
        _file_handler = None
    logger.setLevel(level.upper())
    logger.propagate = False

    err = logging.StreamHandler(sys.stderr)
    err.setLevel(logging.WARNING)
    err.setFormatter(HumanFormatter())
    logger.addHandler(err)

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        _rotate(log_dir, keep_days=14)
        _file_handler = logging.FileHandler(log_dir / f"hub-{datetime.now(UTC):%Y-%m-%d}.jsonl", encoding="utf-8")
        _file_handler.setFormatter(JsonlFormatter())
        logger.addHandler(_file_handler)


def _rotate(log_dir: Path, keep_days: int) -> None:
    cutoff = datetime.now(UTC) - timedelta(days=keep_days)
    for p in log_dir.glob("hub-*.jsonl"):
        if datetime.fromtimestamp(p.stat().st_mtime, UTC) < cutoff:
            p.unlink()


def get_logger(name: str, run_id: str | None = None, **fields: Any) -> RunAdapter:
    base = logging.getLogger(name if name.startswith(ROOT_LOGGER) else f"{ROOT_LOGGER}.{name}")
    return RunAdapter(base, {"run_id": run_id, **fields})
