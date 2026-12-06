"""같은 디렉터리에서 UTF-8 파일을 원자적으로 교체한다."""

from pathlib import Path
from uuid import uuid4


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".hub-{uuid4().hex}.tmp"
    stream = tmp.open("x", encoding="utf-8")
    try:
        with stream:
            stream.write(text)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
