"""Slack 커넥터 (SPEC §8.5). 정식 토큰만, 읽기 전용 메서드만.

알려진 한계: 편집된 과거 메시지는 증분으로 오지 않는다(ts 불변) → 주 1회 `hub sync --source slack --full --since 7d`.
부모가 window 이전인 스레드의 새 답글도 증분에서 빠진다 → 같은 주간 재스캔으로 보완.
"""

from __future__ import annotations

import html
import re
from collections import deque
from collections.abc import Iterator
from typing import Any, Literal

import httpx

from hub.config import Settings
from hub.http import ReadOnlyClient, SourceError
from hub.models import Record, Scope
from hub.sources.base import check_page_progress, pick_transport
from hub.timeutil import Clock, Window, from_slack_ts, to_slack_ts

API = "https://slack.com/api/"
PAGE_LIMIT = 200
FATAL_ERRORS = {
    "invalid_auth",
    "not_authed",
    "account_inactive",
    "token_revoked",
    "token_expired",
    "missing_scope",
    "no_permission",
}


class SlackSource:
    name = "slack"

    def __init__(
        self,
        settings: Settings,
        *,
        clock: Clock | None = None,
        run_id: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.cfg = settings.slack
        self.backfill_days = self.cfg.backfill_days
        self._token = settings.token("slack_token")
        self._offline = settings.offline or transport is not None
        self.client = ReadOnlyClient(
            source=self.name,
            headers={"Authorization": f"Bearer {self._token or ''}"},
            min_interval_s=self.cfg.min_interval_s,
            clock=clock,
            transport=pick_transport(settings, self.name, transport),
            run_id=run_id,
        )
        self._users: dict[str, str] | None = None
        self._permalinks: dict[tuple[str, str], str] = {}
        self._thread_budget = self.cfg.max_threads_per_run

    def enabled(self) -> bool:
        return self.cfg.enabled and (bool(self._token) or self._offline)

    def disabled_reason(self) -> str:
        return "ENABLE_SLACK=false" if not self.cfg.enabled else "SLACK_TOKEN 없음"

    # ------------------------------------------------------------ API

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        data = self.client.get_json(f"{API}{method}", params=params)
        if not data.get("ok"):
            err = str(data.get("error", "unknown"))
            raise SourceError(f"slack {method}: {err}", transient=err not in FATAL_ERRORS)
        return data

    def paged(self, method: str, key: str, **params: Any) -> Iterator[dict[str, Any]]:
        cursor = ""
        seen: set[str] = set()
        while True:
            q = {**params, "limit": PAGE_LIMIT}
            if cursor:
                q["cursor"] = cursor
            data = self.call(method, **q)
            yield from data.get(key, [])
            cursor = (data.get("response_metadata") or {}).get("next_cursor") or ""
            if not cursor:
                return
            check_page_progress(seen, cursor, f"Slack {method}")

    def users(self) -> dict[str, str]:
        if self._users is None:
            self._users = {
                u["id"]: (u.get("profile") or {}).get("display_name") or u.get("real_name") or u["name"]
                for u in self.paged("users.list", "members")
            }
        return self._users

    # ------------------------------------------------------------ Source

    def scopes(self) -> list[Scope]:
        if self.cfg.channels:
            out = []
            for cid in self.cfg.channels:
                ch = self.call("conversations.info", channel=cid)["channel"]
                out.append(Scope(source=self.name, scope_id=f"channel:{cid}", label=f"#{ch.get('name', cid)}"))
            return out
        types = "public_channel,private_channel" if self.cfg.include_private else "public_channel"
        return [
            Scope(source=self.name, scope_id=f"channel:{ch['id']}", label=f"#{ch.get('name', ch['id'])}")
            for ch in self.paged("conversations.list", "channels", types=types, exclude_archived="true")
            if ch.get("is_member", True)
        ]

    def iter_records(self, scope: Scope, window: Window, state: dict[str, Any]) -> Iterator[Record]:
        channel = scope.scope_id.split(":", 1)[1]
        oldest, latest = to_slack_ts(window.start), to_slack_ts(window.end)
        threads: list[str] = list(state.get("threads_pending", []))
        for m in self.paged("conversations.history", "messages", channel=channel, oldest=oldest, latest=latest):
            if m.get("subtype") in self.cfg.ignore_subtypes:
                continue
            yield self.normalize(m, channel, scope.label)
            if self.cfg.include_threads and m.get("reply_count") and m.get("thread_ts", m["ts"]) == m["ts"]:
                threads.append(m["ts"])

        pending = deque(dict.fromkeys(threads))
        while pending and self._thread_budget > 0:
            ts = pending.popleft()
            self._thread_budget -= 1
            for r in self.paged("conversations.replies", "messages", channel=channel, ts=ts, oldest=oldest):
                if r["ts"] != ts and r.get("subtype") not in self.cfg.ignore_subtypes:
                    yield self.normalize(r, channel, scope.label, thread_ts=ts)
        state["threads_pending"] = list(pending)

    def permalink(
        self, channel: str, ts: str, thread_ts: str | None
    ) -> tuple[str | None, Literal["api", "constructed"]]:
        if self.cfg.workspace_url:
            base = self.cfg.workspace_url.rstrip("/")
            url = f"{base}/archives/{channel}/p{ts.replace('.', '')}"
            if thread_ts:
                url += f"?thread_ts={thread_ts}&cid={channel}"
            return url, "constructed"
        key = (channel, ts)
        if key not in self._permalinks:
            self._permalinks[key] = self.call("chat.getPermalink", channel=channel, message_ts=ts)["permalink"]
        return self._permalinks[key], "api"

    def normalize(self, m: dict[str, Any], channel: str, label: str, thread_ts: str | None = None) -> Record:
        users = self.users()
        text = m.get("text") or ""
        link, origin = self.permalink(channel, m["ts"], thread_ts)
        edited = (m.get("edited") or {}).get("ts")
        return Record(
            source="slack",
            kind="reply" if thread_ts else "message",
            native_id=f"{channel}:{m['ts']}",
            parent_key=f"slack:message:{channel}:{thread_ts}" if thread_ts else None,
            container_id=channel,
            container_name=label,
            author_id=m.get("user") or m.get("bot_id"),
            author_name=users.get(m.get("user", ""), m.get("username") or m.get("user")),
            body=text,
            body_text=mrkdwn_to_text(text, users),
            body_format="slack_mrkdwn",
            permalink=link,
            url_origin=origin,
            source_state=m.get("subtype"),
            created_at=from_slack_ts(m["ts"]),
            updated_at=from_slack_ts(edited or m["ts"]),
            raw={"ts": m["ts"], "thread_ts": m.get("thread_ts"), "reply_count": m.get("reply_count")},
        )


_USER = re.compile(r"<@([UW][A-Z0-9]+)(?:\|([^>]+))?>")
_CHANNEL = re.compile(r"<#([CG][A-Z0-9]+)(?:\|([^>]*))?>")
_SPECIAL = re.compile(r"<!(here|channel|everyone)(?:\|[^>]*)?>")
_LINK_LABEL = re.compile(r"<(https?://[^|>]+)\|([^>]+)>")
_LINK = re.compile(r"<(https?://[^>]+)>")
_BOLD = re.compile(r"(?<![\w*])\*([^*\n]+)\*(?!\*)")  # 뒤에 한국어 조사가 붙는 경우 허용
_ITALIC = re.compile(r"(?<![\w_])_([^_\n]+)_(?![\w_])")
_STRIKE = re.compile(r"(?<![\w~])~([^~\n]+)~(?!~)")


def mrkdwn_to_text(s: str, users: dict[str, str] | None = None) -> str:
    """Slack mrkdwn → 평문 (순수 함수)."""
    users = users or {}
    s = _USER.sub(lambda m: "@" + (users.get(m[1]) or m[2] or m[1]), s)
    s = _CHANNEL.sub(lambda m: "#" + (m[2] or m[1]), s)
    s = _SPECIAL.sub(lambda m: "@" + m[1], s)
    s = _LINK_LABEL.sub(r"[\2](\1)", s)
    s = _LINK.sub(r"\1", s)
    s = _BOLD.sub(r"\1", s)
    s = _ITALIC.sub(r"\1", s)
    s = _STRIKE.sub(r"\1", s)
    s = html.unescape(s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()
