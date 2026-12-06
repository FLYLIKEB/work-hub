"""문자열 상수(섹션명·마커·이벤트명·종료 코드) 단일 출처."""

from __future__ import annotations

SCHEMA_VERSION = 1

SOURCES = ("clickup", "github", "slack")
SOURCE_LABELS = {"clickup": "ClickUp", "github": "GitHub", "slack": "Slack", "gworkspace": "Google"}

SECTIONS = ("status", "decisions", "questions", "risks", "tasks", "notes")
SECTION_TITLES = {
    "status": "현재 상태",
    "decisions": "결정",
    "questions": "열린 질문",
    "risks": "리스크",
    "tasks": "할 일",
    "notes": "메모(자동)",
}

WIKI_FOLDERS = (
    "00_Inbox",
    "01_Projects",
    "02_Systems",
    "03_People_Teams",
    "04_Decisions",
    "05_Daily_Digest",
    "_review",
    "_templates",
    ".hub-history",
)
INBOX_PAGE = "00_Inbox/inbox"

MARKER_BEGIN = "<!-- hub:auto:begin section={section} -->"
MARKER_BEGIN_PREFIX = "<!-- hub:auto:begin section="
MARKER_END = "<!-- hub:auto:end -->"
ENTRY_COMMENT = "<!-- hub:entry id={entry_id} -->"
DIGEST_BEGIN = "<!-- hub:auto:begin digest -->"

# 종료 코드 (SPEC §11.4)
EXIT_OK = 0
EXIT_FATAL = 1
EXIT_PARTIAL = 2
EXIT_DOCTOR = 3
EXIT_INTERRUPTED = 130

# 상태값
STATUS_OK = "ok"
STATUS_PARTIAL = "partial"
STATUS_ERROR = "error"
STATUS_SKIPPED = "skipped"
STATUS_DISABLED = "disabled"
