"""AC-6: 쓰기 API 호출 코드가 존재하지 않는다. 라이브러리 코드에 print( 없음."""

from __future__ import annotations

import ast
from pathlib import Path

from hub.http import ReadOnlyClient

SRC = Path(__file__).resolve().parents[1] / "src"
WRITE_METHODS = {"post", "put", "patch", "delete", "request"}
FORBIDDEN_STRINGS = ("chat.postMessage", "chat:write", "files:write")


def _py_files() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def test_readonly_client_defines_no_write_methods() -> None:
    assert not WRITE_METHODS & set(dir(ReadOnlyClient))


def test_src_has_no_write_method_calls() -> None:
    hits = []
    for f in _py_files():
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in WRITE_METHODS:
                    hits.append(f"{f.name}:{node.lineno} .{node.func.attr}(")
    assert hits == []


def test_src_has_no_forbidden_write_api_names() -> None:
    for f in _py_files():
        text = f.read_text(encoding="utf-8")
        assert not any(s in text for s in FORBIDDEN_STRINGS), f.name


def test_src_has_no_print_calls() -> None:
    for f in _py_files():
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id != "print", f"{f.name}:{node.lineno}"
