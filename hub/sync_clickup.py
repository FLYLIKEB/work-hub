"""ClickUp 증분 수집 (읽기 전용)."""
import os
import urllib.parse

from .common import epoch_from_iso, http_json, iso_from_epoch, now_iso, set_cursor, since, upsert

API = "https://api.clickup.com/api/v2"


def sync(conn):
    token, team = os.environ.get("CLICKUP_TOKEN"), os.environ.get("CLICKUP_TEAM_ID")
    if not (token and team):
        return False
    h = {"Authorization": token}
    started = now_iso()
    since_ms = int(epoch_from_iso(since(conn, "clickup")) * 1000)
    me = http_json(f"{API}/user", h)["user"]["id"]

    page = 0
    while True:
        q = urllib.parse.urlencode({"date_updated_gt": since_ms, "include_closed": "true",
                                    "subtasks": "true", "page": page})
        tasks = http_json(f"{API}/team/{team}/task?{q}", h)["tasks"]
        for t in tasks:
            tid = f"clickup:{t['id']}"
            upsert(conn, {
                "id": tid, "source": "clickup", "kind": "task",
                "parent_id": f"clickup:{t['parent']}" if t.get("parent") else None,
                "container": (t.get("list") or {}).get("name"),
                "author": (t.get("creator") or {}).get("username"),
                "title": t.get("name"), "body": t.get("text_content"),
                "url": t["url"], "status": (t.get("status") or {}).get("status"),
                "assignee_me": any(a.get("id") == me for a in t.get("assignees", [])),
                "created_at": iso_from_epoch(int(t["date_created"]) / 1000),
                "updated_at": iso_from_epoch(int(t["date_updated"]) / 1000),
            })
            # ponytail: 태스크당 최신 코멘트 25개만. 더 필요하면 start/start_id 페이징 추가
            for c in http_json(f"{API}/task/{t['id']}/comment", h).get("comments", []):
                ts = iso_from_epoch(int(c["date"]) / 1000)
                upsert(conn, {
                    "id": f"clickup:c{c['id']}", "source": "clickup", "kind": "comment",
                    "parent_id": tid, "container": (t.get("list") or {}).get("name"),
                    "author": (c.get("user") or {}).get("username"),
                    "title": f"{t.get('name')} 코멘트", "body": c.get("comment_text"),
                    "url": t["url"], "created_at": ts, "updated_at": ts,
                })
        if len(tasks) < 100:
            break
        page += 1

    set_cursor(conn, "clickup", started)
    return True
