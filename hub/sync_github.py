"""GitHub 증분 수집 — 로그인된 `gh` CLI 사용 (읽기 전용)."""
import json
import os
import subprocess

from .common import now_iso, set_cursor, since, upsert


def gh(path, paginate=True):
    args = ["gh", "api", path] + (["--paginate", "--slurp"] if paginate else [])
    data = json.loads(subprocess.run(args, capture_output=True, text=True, check=True).stdout)
    return [x for page in data for x in page] if paginate else data


def sync(conn):
    repos = [r.strip() for r in os.environ.get("GITHUB_REPOS", "").split(",") if r.strip()]
    if not repos:
        return False
    started = now_iso()
    s = since(conn, "github")
    me = gh("user", paginate=False)["login"]
    mention = f"@{me}".lower()

    for repo in repos:
        for i in gh(f"repos/{repo}/issues?state=all&since={s}&per_page=100"):
            upsert(conn, {
                "id": f"github:{repo}#{i['number']}", "source": "github",
                "kind": "pr" if "pull_request" in i else "issue",
                "container": repo, "author": i["user"]["login"],
                "title": f"#{i['number']} {i['title']}", "body": i.get("body"),
                "url": i["html_url"], "status": i["state"],
                "assignee_me": any(a["login"] == me for a in i.get("assignees") or []),
                "mentions_me": mention in (i.get("body") or "").lower(),
                "created_at": i["created_at"], "updated_at": i["updated_at"],
            })
        # 이슈/PR 대화 코멘트 + PR 리뷰(코드라인) 코멘트
        for path, parent_key in ((f"repos/{repo}/issues/comments", "issue_url"),
                                 (f"repos/{repo}/pulls/comments", "pull_request_url")):
            for c in gh(f"{path}?since={s}&per_page=100"):
                num = c[parent_key].rsplit("/", 1)[-1]
                upsert(conn, {
                    "id": f"github:{repo}:c{c['id']}", "source": "github", "kind": "comment",
                    "parent_id": f"github:{repo}#{num}", "container": repo,
                    "author": c["user"]["login"], "title": f"#{num} 코멘트", "body": c.get("body"),
                    "url": c["html_url"], "mentions_me": mention in (c.get("body") or "").lower(),
                    "created_at": c["created_at"], "updated_at": c["updated_at"],
                })

    set_cursor(conn, "github", started)
    return True
