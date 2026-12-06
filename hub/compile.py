"""DB 변경분(compiled_at IS NULL) → wiki/*.md 에 append + 일일 다이제스트.

규칙 기반(키워드) 분류 + 원문 발췌. LLM 요약은 사내 허용 확인 후 추가.
모든 bullet은 출처 링크로 끝나야 하며, 아니면 버린다.
"""
import json
import os
import pathlib
import re
from collections import defaultdict
from datetime import datetime

from .common import ROOT, now_iso

LINK_RE = re.compile(r"\(\[link\]\(https?://\S+\)\)$")


def wiki_dir():
    return pathlib.Path(os.environ.get("HUB_WIKI") or ROOT / "wiki")


def load_config():
    p = os.environ.get("HUB_CONFIG")
    p = pathlib.Path(p) if p else (ROOT / "config.json" if (ROOT / "config.json").exists()
                                    else ROOT / "config.example.json")
    return json.loads(p.read_text())


def bullet(r):
    date = (r["updated_at"] or r["created_at"] or "")[:10]
    text = " ".join(x for x in (r["title"], r["body"]) if x)
    text = re.sub(r"\s+", " ", text).strip()[:160]
    return f"- {date} [{r['source']} {r['container'] or ''}] {r['author'] or '?'}: {text} ([link]({r['url']}))"


def append(path, lines):
    lines = [l for l in lines if LINK_RE.search(l)]  # 출처 없는 줄은 기록하지 않음
    if not lines:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(f"# {path.stem}\n\n## 타임라인\n")
    with path.open("a") as f:
        f.write("\n".join(lines) + "\n")


def section(title, lines, limit=3):
    out = [f"### {title} ({len(lines)})"] + lines[:limit]
    if len(lines) > limit:
        out.append(f"  …외 {len(lines) - limit}건")
    return out


def compile(conn, failures=()):
    rows = conn.execute(
        "SELECT * FROM items WHERE compiled_at IS NULL ORDER BY COALESCE(updated_at, created_at)"
    ).fetchall()
    cfg, wiki = load_config(), wiki_dir()
    today = datetime.now().strftime("%Y-%m-%d")
    buckets, mine, decisions = defaultdict(list), [], []

    for r in rows:
        hay = " ".join(x for x in (r["container"], r["title"], r["body"], r["author"]) if x).lower()
        b, matched = bullet(r), False
        for folder, topics in cfg["folders"].items():
            for topic, kws in topics.items():
                if any(k.lower() in hay for k in kws):
                    buckets[f"{folder}/{topic}.md"].append(b)
                    matched = True
        if any(k.lower() in hay for k in cfg["decision_keywords"]):
            buckets[f"04_Decisions/{b[2:9]}.md"].append(b)
            decisions.append(b)
        if r["assignee_me"] or r["mentions_me"]:
            mine.append(b)
        if not matched:
            buckets[f"00_Inbox/{today}.md"].append(b)

    for rel, lines in buckets.items():
        append(wiki / rel, lines)

    digest = wiki / "05_Daily_Digest" / f"{today}.md"
    digest.parent.mkdir(parents=True, exist_ok=True)
    out = [f"\n## {datetime.now():%H:%M} 브리핑"]
    if failures:
        out.append(f"⚠️ 수집 실패: {', '.join(failures)}")
    out += section("내 담당·멘션", mine) + section("결정 사항", decisions)
    out.append(f"### 전체 변경 {len(rows)}건 (미분류는 00_Inbox)")
    with digest.open("a") as f:
        f.write("\n".join(out) + "\n")

    ts = now_iso()
    conn.executemany("UPDATE items SET compiled_at=? WHERE id=?", [(ts, r["id"]) for r in rows])
    return len(rows)
