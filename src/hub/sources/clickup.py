"""ClickUp 커넥터 (SPEC §8.3). 인증: Authorization: {pk_token} — Bearer 접두사 없음."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import httpx

from hub.config import Settings
from hub.http import ReadOnlyClient, SourceError
from hub.models import Record, Scope
from hub.sources.base import check_page_progress, pick_transport
from hub.timeutil import Clock, SystemClock, Window, from_ms, to_ms

API = "https://api.clickup.com/api/v2"
COMMENT_PAGE = 25  # ClickUp은 댓글을 25개씩 반환


class ClickUpSource:
    name = "clickup"

    def __init__(
        self,
        settings: Settings,
        *,
        clock: Clock | None = None,
        run_id: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.cfg = settings.clickup
        self.backfill_days = self.cfg.backfill_days
        self.clock = clock or SystemClock()
        self._token = settings.token("clickup_api_token")
        self._offline = settings.offline or transport is not None
        self.client = ReadOnlyClient(
            source=self.name,
            headers={"Authorization": self._token or ""},
            min_interval_s=self.cfg.min_interval_s,
            clock=self.clock,
            transport=pick_transport(settings, self.name, transport),
            run_id=run_id,
        )

    def enabled(self) -> bool:
        return self.cfg.enabled and (bool(self._token) or self._offline)

    def disabled_reason(self) -> str:
        return "clickup.enabled=false" if not self.cfg.enabled else "CLICKUP_API_TOKEN 없음"

    def _get(self, path: str, **params: Any) -> Any:
        return self.client.get_json(f"{API}{path}", params=params or None)

    def scopes(self) -> list[Scope]:
        if self.cfg.list_ids:
            return [Scope(source=self.name, scope_id=f"list:{i}", label=i) for i in self.cfg.list_ids]
        team_ids = self.cfg.team_ids or [str(t["id"]) for t in self._get("/team")["teams"]]
        scopes: list[Scope] = []
        for team_id in team_ids:
            for space in self._get(f"/team/{team_id}/space", archived="false")["spaces"]:
                lists = list(self._get(f"/space/{space['id']}/list", archived="false")["lists"])
                for folder in self._get(f"/space/{space['id']}/folder", archived="false")["folders"]:
                    lists += self._get(f"/folder/{folder['id']}/list", archived="false")["lists"]
                for lst in lists:
                    scopes.append(
                        Scope(
                            source=self.name,
                            scope_id=f"list:{lst['id']}",
                            label=f"{space['name']}/{lst['name']}",
                            meta={"list_name": lst["name"]},
                        )
                    )
        return scopes

    def iter_records(self, scope: Scope, window: Window, state: dict[str, Any]) -> Iterator[Record]:
        list_id = scope.scope_id.split(":", 1)[1]
        comments_since = self.clock.now() - timedelta(days=self.cfg.comments_for_days)
        seen: set[str] = set()
        page = 0
        while True:
            data = self._get(
                f"/list/{list_id}/task",
                date_updated_gt=to_ms(window.start),
                include_closed=str(self.cfg.include_closed).lower(),
                subtasks="true",
                include_markdown_description="true",
                order_by="updated",
                reverse="true",
                page=page,
            )
            tasks = data.get("tasks")
            if not isinstance(tasks, list):
                raise SourceError("ClickUp 응답에 tasks 배열이 없음", transient=False)
            last_page = data.get("last_page", len(tasks) < self.cfg.page_size)
            if not last_page:
                if not tasks:
                    raise SourceError("ClickUp 다음 페이지의 기준 태스크가 없음", transient=True)
                check_page_progress(seen, tasks[-1]["id"], "ClickUp 태스크")
            for t in tasks:
                task = normalize_task(t, scope)
                yield task
                if task.updated_at and task.updated_at >= comments_since:
                    yield from self._comments(t, scope)
            if last_page:
                return
            page += 1

    def _comments(self, task: dict[str, Any], scope: Scope) -> Iterator[Record]:
        params: dict[str, Any] = {}
        seen: set[tuple[str, str]] = set()
        while True:
            comments = self._get(f"/task/{task['id']}/comment", **params).get("comments", [])
            if len(comments) >= COMMENT_PAGE:
                cursor = (comments[-1]["date"], comments[-1]["id"])
                check_page_progress(seen, cursor, "ClickUp 댓글")
                params = {"start": cursor[0], "start_id": cursor[1]}
            for c in comments:
                yield normalize_comment(c, task, scope)
            if len(comments) < COMMENT_PAGE:
                return


def normalize_task(t: dict[str, Any], scope: Scope) -> Record:
    body = t.get("markdown_description") or t.get("description") or ""
    return Record(
        source="clickup",
        kind="task",
        native_id=str(t["id"]),
        parent_key=f"clickup:task:{t['parent']}" if t.get("parent") else None,
        container_id=str((t.get("list") or {}).get("id") or scope.scope_id.split(":", 1)[1]),
        container_name=(t.get("list") or {}).get("name") or scope.meta.get("list_name") or scope.label,
        title=t.get("name") or "",
        author_id=str((t.get("creator") or {}).get("id") or "") or None,
        author_name=(t.get("creator") or {}).get("username"),
        body=body,
        body_text=t.get("text_content") or body,
        body_format="markdown",
        permalink=t.get("url"),
        url_origin="api" if t.get("url") else "constructed",
        assignee_ids=[str(a["id"]) for a in t.get("assignees") or []],
        source_state=(t.get("status") or {}).get("status"),
        created_at=from_ms(t["date_created"]) if t.get("date_created") else None,
        updated_at=from_ms(t["date_updated"]) if t.get("date_updated") else None,
        raw={k: t.get(k) for k in ("id", "name", "status", "due_date", "priority", "url")},
    )


def normalize_comment(c: dict[str, Any], task: dict[str, Any], scope: Scope) -> Record:
    task_url = task.get("url")
    return Record(
        source="clickup",
        kind="comment",
        native_id=str(c["id"]),
        parent_key=f"clickup:task:{task['id']}",
        container_id=str((task.get("list") or {}).get("id") or scope.scope_id.split(":", 1)[1]),
        container_name=(task.get("list") or {}).get("name") or scope.label,
        title=f"{task.get('name', '')} — 댓글",
        author_id=str((c.get("user") or {}).get("id") or "") or None,
        author_name=(c.get("user") or {}).get("username"),
        body=c.get("comment_text") or "",
        body_text=c.get("comment_text") or "",
        permalink=f"{task_url}?comment={c['id']}" if task_url else None,
        url_origin="constructed",
        assignee_ids=[str((c.get("assignee") or {}).get("id"))] if c.get("assignee") else [],
        created_at=from_ms(c["date"]) if c.get("date") else None,
        updated_at=from_ms(c["date"]) if c.get("date") else None,
        raw={"id": c.get("id"), "resolved": c.get("resolved")},
    )
