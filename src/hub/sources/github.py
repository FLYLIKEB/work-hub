"""GitHub 커넥터 (SPEC §8.4). GITHUB_TOKEN 우선, 없으면 `gh auth token` 1회."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from itertools import count
from typing import Any

import httpx

from hub.config import Settings
from hub.http import ReadOnlyClient, SourceError
from hub.models import Record, Scope
from hub.sources.base import check_page_progress, pick_transport
from hub.timeutil import Clock, Window, from_iso, to_iso

API = "https://api.github.com"
PER_PAGE = 100


def _gh_cli_token() -> str | None:
    try:
        r = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=False, timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


class GitHubSource:
    name = "github"

    def __init__(
        self,
        settings: Settings,
        *,
        clock: Clock | None = None,
        run_id: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.cfg = settings.github
        self.backfill_days = self.cfg.backfill_days
        offline = settings.offline or transport is not None
        self._token = settings.token("github_token")
        if not self._token and not offline and self.cfg.enabled and self.cfg.repos:
            self._token = _gh_cli_token()
        self._offline = offline
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        self.client = ReadOnlyClient(
            source=self.name,
            headers=headers,
            min_interval_s=self.cfg.min_interval_s,
            clock=clock,
            transport=pick_transport(settings, self.name, transport),
            run_id=run_id,
        )

    def enabled(self) -> bool:
        return self.cfg.enabled and bool(self.cfg.repos) and (bool(self._token) or self._offline)

    def disabled_reason(self) -> str:
        if not self.cfg.enabled:
            return "github.enabled=false"
        if not self.cfg.repos:
            return "github.repos 비어 있음"
        return "GITHUB_TOKEN 없음 (gh auth token도 실패)"

    def scopes(self) -> list[Scope]:
        return [Scope(source=self.name, scope_id=f"repo:{r}", label=r) for r in self.cfg.repos]

    def _pages(self, path: str, **params: Any) -> Iterator[dict[str, Any]]:
        seen_ends: set[int | str] = set()
        for page in count(1):
            data = self.client.get_json(f"{API}{path}", params={**params, "per_page": PER_PAGE, "page": page})
            if not isinstance(data, list):
                raise SourceError(f"GitHub 응답이 배열이 아님: {path}", transient=False)
            if len(data) < PER_PAGE:
                yield from data
                return
            last = data[-1]
            end = last.get("id") or last.get("sha") or last.get("number")
            if end is None:
                raise SourceError(f"GitHub 페이지 진행 확인 실패: {path}", transient=True)
            check_page_progress(seen_ends, end, "GitHub")
            yield from data

    def iter_records(self, scope: Scope, window: Window, state: dict[str, Any]) -> Iterator[Record]:
        repo = scope.scope_id.split(":", 1)[1]
        since = to_iso(window.start)
        for issue in self._pages(f"/repos/{repo}/issues", state="all", sort="updated", direction="asc", since=since):
            rec = normalize_issue(issue, repo)
            yield rec
            if issue.get("comments", 0) > 0:
                for c in self._pages(f"/repos/{repo}/issues/{issue['number']}/comments", since=since):
                    yield normalize_comment(c, repo, rec.item_key, "issue_comment")
            if rec.kind == "pr" and self.cfg.include_pr_comments:
                # since 미지원 → 최신순으로 받아 window 이전이 나오면 중단
                for c in self._pages(
                    f"/repos/{repo}/pulls/{issue['number']}/comments", sort="updated", direction="desc"
                ):
                    if from_iso(c["updated_at"]) < window.start:
                        break
                    yield normalize_comment(c, repo, rec.item_key, "review_comment")
        if self.cfg.include_commits:
            for c in self._pages(f"/repos/{repo}/commits", since=since):
                yield normalize_commit(c, repo)


def normalize_issue(i: dict[str, Any], repo: str) -> Record:
    kind = "pr" if "pull_request" in i else "issue"
    return Record(
        source="github",
        kind=kind,
        native_id=f"{repo}#{i['number']}",
        container_id=repo,
        container_name=repo,
        title=f"#{i['number']} {i.get('title') or ''}",
        author_id=str((i.get("user") or {}).get("id") or "") or None,
        author_name=(i.get("user") or {}).get("login"),
        body=i.get("body") or "",
        body_text=i.get("body") or "",
        body_format="markdown",
        permalink=i.get("html_url"),
        url_origin="api",
        assignee_ids=[a["login"] for a in i.get("assignees") or []],
        source_state=i.get("state"),
        created_at=from_iso(i["created_at"]) if i.get("created_at") else None,
        updated_at=from_iso(i["updated_at"]) if i.get("updated_at") else None,
        raw={k: i.get(k) for k in ("number", "state", "labels", "milestone", "html_url")},
    )


def normalize_comment(c: dict[str, Any], repo: str, parent_key: str, kind: str) -> Record:
    num = parent_key.rsplit("#", 1)[-1]
    return Record(
        source="github",
        kind=kind,
        native_id=f"{repo}:{c['id']}",
        parent_key=parent_key,
        container_id=repo,
        container_name=repo,
        title=f"#{num} 코멘트",
        author_id=str((c.get("user") or {}).get("id") or "") or None,
        author_name=(c.get("user") or {}).get("login"),
        body=c.get("body") or "",
        body_text=c.get("body") or "",
        body_format="markdown",
        permalink=c.get("html_url"),
        url_origin="api",
        created_at=from_iso(c["created_at"]) if c.get("created_at") else None,
        updated_at=from_iso(c["updated_at"]) if c.get("updated_at") else None,
        raw={"id": c.get("id"), "html_url": c.get("html_url")},
    )


def normalize_commit(c: dict[str, Any], repo: str) -> Record:
    commit = c.get("commit") or {}
    message = commit.get("message") or ""
    author = c.get("author") or {}
    return Record(
        source="github",
        kind="commit",
        native_id=f"{repo}@{c['sha']}",
        container_id=repo,
        container_name=repo,
        title=message.split("\n", 1)[0],
        author_id=str(author.get("id") or "") or None,
        author_name=author.get("login") or (commit.get("author") or {}).get("name"),
        body=message,
        body_text=message,
        permalink=c.get("html_url"),
        url_origin="api",
        created_at=from_iso(commit["author"]["date"]) if (commit.get("author") or {}).get("date") else None,
        updated_at=from_iso(commit["committer"]["date"]) if (commit.get("committer") or {}).get("date") else None,
        raw={"sha": c.get("sha"), "html_url": c.get("html_url")},
    )
