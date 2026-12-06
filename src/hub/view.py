"""로컬 HTML 화면 (`hub view`): 오늘 브리핑 대시보드 + 전체 글 한 줄 목록.

외부 리소스를 하나도 불러오지 않는 단일 파일을 data/view.html에 쓴다(data/는 git 제외, 외부 반출 없음).
링크는 위키 줄의 퍼머링크와 items.permalink만 쓴다.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

from hub import maintenance
from hub.compile.extractive import strip_links
from hub.config import Settings

# 다이제스트 섹션 → 화면 이름. 순서 = 우선순위: 한 글은 가장 앞 칸 하나에만 나오고,
# 함께 속한 다른 칸은 그 줄의 태그(also)로 표시한다. 개수(total)는 속한 글 전체.
DIGEST_VIEW = (
    ("오늘 첫 3개", "우선 확인", "priority"),
    ("내게 온 것", "멘션", "mention"),
    ("내 담당 변경", "담당 업무 변경", "owner"),
    ("결정·공지", "의사결정", "decision"),
    ("리스크·질문", "리스크·이슈", "risk"),
)
# 위키 섹션 → 항목 분류(성격). 아이콘·색은 view.html의 CAT에서 같은 이름으로 정한다.
SECTION_VIEW = {
    "현재 상태": "진행 현황",
    "결정": "의사결정",
    "열린 질문": "미해결 질문",
    "리스크": "리스크",
    "할 일": "액션 아이템",
    "메모(자동)": "기타",
}
KIND_VIEW = {
    "task": "태스크",
    "comment": "태스크 코멘트",
    "issue": "이슈",
    "pr": "풀 리퀘스트",
    "commit": "커밋",
    "message": "메시지",
    "reply": "스레드 답글",
    "review_comment": "리뷰 코멘트",
    "issue_comment": "이슈 코멘트",
}
UNSORTED = "미분류"
SOURCE_VIEW = {"slack": "Slack", "clickup": "ClickUp", "github": "GitHub"}

_LINK = re.compile(r"\[[^\]]*\]\((https?://[^)]+)\)")
_LEAD = re.compile(r"^(?:(\d{4}-\d{2}-\d{2}) · |(\d{2}:\d{2}) )")


def parse_lines(text: str) -> list[tuple[str, dict[str, str]]]:
    """위키/다이제스트 마크다운 → (섹션, {when, head, sum, url}). 링크 없는 줄·'없음'·메모는 버린다."""
    out: list[tuple[str, dict[str, str]]] = []
    section = ""
    for line in text.splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        urls = _LINK.findall(line)
        if section == "메모" or not line.startswith("- ") or not urls:
            continue
        body = _LINK.sub("", line[2:]).replace("**", "").strip()
        m = _LEAD.match(body)
        when = (m[1] or m[2]) if m else ""
        body = body[m.end() :] if m else body
        head, _, summary = body.strip(" —(),").partition(" — ")
        out.append((section, {"when": when, "head": head.strip(), "sum": summary.strip(" —(),"), "url": urls[0]}))
    return out


def topic_name(page: Path, projects: dict[str, list[str]]) -> str:
    """페이지 → 사람이 읽는 주제 이름. config [projects]의 첫 키워드가 있으면 그걸 쓴다."""
    rel = page.with_suffix("").as_posix()
    for key, words in projects.items():
        if rel.endswith(key) and words:
            return words[0]
    return UNSORTED if page.parent.name == "00_Inbox" else page.stem


def _wiki_metadata(settings: Settings) -> dict[str, dict[str, str]]:
    wiki = settings.wiki_dir
    by_url: dict[str, dict[str, str]] = {}
    for page in sorted(wiki.rglob("*.md")):
        rel = page.relative_to(wiki)
        if rel.parts[0] in ("05_Daily_Digest", "04_Decisions") or any(p.startswith(("_", ".")) for p in rel.parts):
            continue
        topic = topic_name(rel, settings.projects)
        for section, it in parse_lines(page.read_text(encoding="utf-8")):
            by_url.setdefault(it["url"], {"topic": topic, "sec": SECTION_VIEW.get(section, section)})

    return by_url


def _latest_brief(wiki: Path) -> tuple[str, list[dict]]:
    digests = sorted((wiki / "05_Daily_Digest").glob("*.md"))
    day = digests[-1].stem if digests else ""
    raw: dict[str, list[dict[str, str]]] = {}
    if digests:
        for section, it in parse_lines(digests[-1].read_text(encoding="utf-8")):
            raw.setdefault(section, []).append(it)
    member: dict[str, list[str]] = {}
    for key, name, _ in DIGEST_VIEW:
        for it in raw.get(key, []):
            member.setdefault(it["url"], []).append(name)
    seen: set[str] = set()
    brief = []
    for key, name, icon in DIGEST_VIEW:
        entries = raw.get(key, [])
        rows = [it | {"also": member[it["url"]][1:]} for it in entries if it["url"] not in seen]
        seen.update(it["url"] for it in entries)
        brief.append({"name": name, "icon": icon, "total": len(entries), "rows": rows})

    return day, brief


def collect(conn: sqlite3.Connection, settings: Settings) -> dict:
    by_url = _wiki_metadata(settings)
    day, brief = _latest_brief(settings.wiki_dir)
    items = []
    q = (
        "SELECT source, kind, title, body_text, permalink, updated_at, created_at FROM items"
        " WHERE permalink IS NOT NULL ORDER BY COALESCE(updated_at, created_at) DESC"
    )
    for r in conn.execute(q):
        meta = by_url.get(r["permalink"], {})
        head = strip_links(r["title"] or r["body_text"] or "")[:120]
        items.append(
            {
                "src": SOURCE_VIEW.get(r["source"], r["source"]),
                "kind": KIND_VIEW.get(r["kind"], r["kind"]),
                "at": r["updated_at"] or r["created_at"],
                "head": head,
                "text": " ".join(f"{r['title'] or ''} {r['body_text'] or ''}".split()),
                "url": r["permalink"],
                "topic": meta.get("topic", "—"),
                "sec": meta.get("sec", "—"),
            }
        )
    report = maintenance.status(conn, settings, datetime.now(UTC))
    sources = [
        {"name": SOURCE_VIEW.get(s["source"], s["source"]), "status": s["status"], "last": s["last_success"]}
        for s in report["sources"]
    ]
    nexts = [s["next_run"] for s in report["sources"] if s["next_run"]]
    return {"day": day, "brief": brief, "items": items, "sources": sources, "next_run": min(nexts, default=None)}


def _js(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def render_view(conn: sqlite3.Connection, settings: Settings, *, serve: dict[str, str] | None = None) -> str:
    """serve=None이면 파일 모드(실행 버튼 비활성), dict면 `hub serve` 모드(토큰 포함)."""
    template = resources.files("hub").joinpath("view.html").read_text(encoding="utf-8")
    return template.replace("/*__DATA__*/null", _js(collect(conn, settings))).replace("/*__SERVE__*/null", _js(serve))


def write_view(conn: sqlite3.Connection, settings: Settings) -> Path:
    path = settings.data_dir / "view.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(render_view(conn, settings), encoding="utf-8")
    tmp.replace(path)
    return path
