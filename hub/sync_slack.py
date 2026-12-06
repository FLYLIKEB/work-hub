"""Slack 증분 수집 — 정식 발급 User Token(xoxp-)이 있을 때만 (읽기 전용)."""
import os
import urllib.parse

from .common import epoch_from_iso, http_json, iso_from_epoch, now_iso, set_cursor, since, upsert

API = "https://slack.com/api/"


def call(token, method, **params):
    d = http_json(f"{API}{method}?{urllib.parse.urlencode(params)}",
                  {"Authorization": f"Bearer {token}"})
    if not d.get("ok"):
        raise RuntimeError(f"slack {method}: {d.get('error')}")
    return d


def paged(token, method, key, **params):
    cursor = ""
    while True:
        d = call(token, method, limit=200, cursor=cursor, **params)
        yield from d.get(key, [])
        cursor = (d.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return


def sync(conn):
    token = os.environ.get("SLACK_TOKEN")
    if not token:
        return False
    started = now_iso()
    oldest = str(epoch_from_iso(since(conn, "slack")))
    auth = call(token, "auth.test")
    me, base = auth["user_id"], auth["url"]
    names = {u["id"]: u.get("real_name") or u["name"] for u in paged(token, "users.list", "members")}

    def save(ch, m, thread_ts=None):
        link = f"{base}archives/{ch['id']}/p{m['ts'].replace('.', '')}"
        if thread_ts:
            link += f"?thread_ts={thread_ts}&cid={ch['id']}"
        upsert(conn, {
            "id": f"slack:{ch['id']}:{m['ts']}", "source": "slack",
            "kind": "thread_reply" if thread_ts else "message",
            "parent_id": f"slack:{ch['id']}:{thread_ts}" if thread_ts else None,
            "container": f"#{ch.get('name', ch['id'])}",
            "author": names.get(m.get("user"), m.get("user") or m.get("username")),
            "body": m.get("text"), "url": link,
            "mentions_me": f"<@{me}>" in (m.get("text") or ""),
            "created_at": iso_from_epoch(m["ts"]),
            "updated_at": iso_from_epoch((m.get("edited") or {}).get("ts", m["ts"])),
        })

    # 내가 멤버인 공개/비공개 채널만. DM 제외.
    for ch in paged(token, "users.conversations", "channels",
                    types="public_channel,private_channel", exclude_archived="true"):
        for m in paged(token, "conversations.history", "messages", channel=ch["id"], oldest=oldest):
            save(ch, m)
            # ponytail: 부모가 oldest 이전인 오래된 스레드의 새 답글은 놓침. 필요하면 search.messages로 보강
            if m.get("reply_count"):
                for r in paged(token, "conversations.replies", "messages",
                               channel=ch["id"], ts=m["ts"], oldest=oldest):
                    if r["ts"] != m["ts"]:
                        save(ch, r, thread_ts=m["ts"])

    set_cursor(conn, "slack", started)
    return True
