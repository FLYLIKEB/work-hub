"""신규 페이지 템플릿 (SPEC §9.1~9.2)."""

from __future__ import annotations

from pathlib import Path

from hub.constants import MARKER_BEGIN, MARKER_END, SECTION_TITLES, SECTIONS

TEMPLATE_NAME = "page.md"
_TEMPLATE_PATH = Path("_templates") / TEMPLATE_NAME


def default_template() -> str:
    parts = [
        "---",
        "hub_id: {{hub_id}}",
        "title: {{title}}",
        "updated_at: {{updated_at}}",
        "sources: []",
        "---",
        "",
        "# {{title}}",
        "",
    ]
    for s in SECTIONS:
        parts += [f"## {SECTION_TITLES[s]}", MARKER_BEGIN.format(section=s), MARKER_END, ""]
    parts += ["## 메모", "(사람이 자유롭게 작성 — 기계가 건드리지 않음)", ""]
    return "\n".join(parts)


def ensure_template(wiki_dir: Path) -> Path:
    path = wiki_dir / _TEMPLATE_PATH
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(default_template(), encoding="utf-8")
    return path


def page_title(page: str) -> str:
    folder, _, name = page.partition("/")
    if folder == "04_Decisions":
        return f"결정 {name}"
    if folder == "00_Inbox":
        return "Inbox"
    return name.replace("_", " ")


def render_new_page(wiki_dir: Path, page: str, updated_at: str, *, dry_run: bool = False) -> str:
    path = wiki_dir / _TEMPLATE_PATH if dry_run else ensure_template(wiki_dir)
    tpl = path.read_text(encoding="utf-8") if path.exists() else default_template()
    return tpl.replace("{{hub_id}}", page).replace("{{title}}", page_title(page)).replace("{{updated_at}}", updated_at)
