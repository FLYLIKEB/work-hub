"""배치 구성 · LLM 분류 · JSON 파싱/1회 복구 · 결과 캐시 (SPEC §9.3)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path

from pydantic import ValidationError

from hub.compile.llm import LlmClient, LlmError
from hub.models import ClassifierOutput, WikiEntry

SYSTEM_PROMPT = """너는 사내 업무 기록을 위키 항목으로 분류하는 도구다. 아래 규칙을 반드시 지킨다.
1. URL을 절대 쓰지 않는다. 출처는 item_keys로만 표시한다. (링크는 프로그램이 붙인다.)
2. 입력에 없는 사실·수치·날짜·이름을 만들지 않는다. 불확실하면 needs_review=true.
3. summary는 입력 텍스트의 표현을 유지하고, 해석이 필요하면 "~로 보임"처럼 단정하지 않는다.
4. headline은 한 줄, 80자 이내, 한국어. summary는 300자 이내.
5. 어느 페이지에도 속하지 않으면 page="00_Inbox/inbox", section="notes".
6. 사람에 대한 평가·감정·평판은 쓰지 않는다.

출력은 JSON 객체 하나만. 다른 텍스트·코드펜스 금지. 형식:
{"wiki_entries":[{"page":"01_Projects/payments","section":"decisions","kind":"decision",
"headline":"...","summary":"...","item_keys":["..."],"owners":["..."],"confidence":0.8,"needs_review":false}]}
section ∈ status|decisions|questions|risks|tasks|notes, kind ∈ decision|task|risk|fact|question|update.
허용 page 목록: {pages}
결정 사항은 해당 프로젝트 page와 함께 "04_Decisions/YYYY-MM"(항목 날짜 기준)에도 한 번 더 기록할 수 있다."""

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"\b0\d{1,2}[- ]?\d{3,4}[- ]?\d{4}\b")
ITEM_TEXT_MAX = 2000


class ClassifyFailed(Exception):
    def __init__(self, message: str, raw: str) -> None:
        super().__init__(message)
        self.raw = raw


def scrub(s: str) -> str:
    """LLM 전송 전 이메일·전화번호 제거 (S-5). 토큰류는 저장 시 이미 레드액션됨."""
    return _PHONE.sub("[PHONE]", _EMAIL.sub("[EMAIL]", s))


def item_payload(row: sqlite3.Row) -> dict[str, str]:
    text = scrub(" ".join(x for x in (row["title"], row["body_text"]) if x))
    return {
        "key": row["item_key"],
        "source": row["source"],
        "kind": row["kind"],
        "container": row["container_name"] or "",
        "author": row["author_name"] or "",
        "updated_at": row["updated_at"] or row["created_at"] or "",
        "text": text[:ITEM_TEXT_MAX],
    }


def build_batches(rows: list[sqlite3.Row], batch_items: int, max_chars: int) -> list[list[sqlite3.Row]]:
    """항목 단위로 나눈다(문장 중간 절단 금지)."""
    batches: list[list[sqlite3.Row]] = []
    cur: list[sqlite3.Row] = []
    size = 0
    for row in rows:
        n = len(json.dumps(item_payload(row), ensure_ascii=False))
        if cur and (len(cur) >= batch_items or size + n > max_chars):
            batches.append(cur)
            cur, size = [], 0
        cur.append(row)
        size += n
    if cur:
        batches.append(cur)
    return batches


def parse_output(raw: str) -> list[WikiEntry]:
    s = raw.strip()
    if s.startswith("```"):
        s = s.strip("`").removeprefix("json").strip()
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end < start:
        raise ValueError("JSON 객체 없음")
    return ClassifierOutput.model_validate_json(s[start : end + 1]).wiki_entries


def classify(
    llm: LlmClient,
    batch: list[sqlite3.Row],
    *,
    pages: list[str],
    cache_dir: Path,
) -> list[WikiEntry]:
    system = SYSTEM_PROMPT.replace("{pages}", ", ".join(pages) or "(없음)")
    user = json.dumps({"entries": [item_payload(r) for r in batch]}, ensure_ascii=False, sort_keys=True)
    key = hashlib.sha256(f"{system}\n{user}".encode()).hexdigest()
    cache = cache_dir / f"{key}.json"
    if cache.exists():
        return parse_output(cache.read_text(encoding="utf-8"))

    try:
        raw = llm.complete(system, user)
    except LlmError as e:
        raise ClassifyFailed(str(e), "") from e
    try:
        entries = parse_output(raw)
    except (ValueError, ValidationError) as first:
        repair = (
            f"{user}\n\n이전 출력이 형식 오류였다: {str(first)[:500]}\n이전 출력:\n{raw[:4000]}\n"
            "규칙과 형식을 지켜 JSON 객체 하나만 다시 출력하라."
        )
        try:
            raw = llm.complete(system, repair)
            entries = parse_output(raw)
        except (ValueError, ValidationError, LlmError) as second:
            raise ClassifyFailed(f"파싱 2회 실패: {str(second)[:200]}", raw) from second

    cache_dir.mkdir(parents=True, exist_ok=True)
    cache.write_text(raw, encoding="utf-8")
    return entries
