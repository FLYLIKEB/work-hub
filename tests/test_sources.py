"""커넥터 정규화·스코프 열거 (오프라인 픽스처)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from hub.config import Settings
from hub.models import Scope
from hub.sources.clickup import ClickUpSource, normalize_task
from hub.sources.github import GitHubSource, normalize_commit, normalize_issue
from hub.sources.slack import SlackSource, mrkdwn_to_text
from hub.timeutil import FakeClock, Window

SCOPE = Scope(source="clickup", scope_id="list:301", label="제품/결제 스프린트")


def _window(clock: FakeClock) -> Window:
    return Window(start=clock.now() - timedelta(days=30), end=clock.now())


# ---------------------------------------------------------------- ClickUp

TASK = {
    "id": "t9",
    "name": "이름",
    "description": "설명",
    "status": {"status": "open"},
    "assignees": [{"id": 7}],
    "creator": {"id": 8, "username": "u"},
    "list": {"id": "301", "name": "L"},
    "url": "https://app.clickup.com/t/t9",
    "date_created": "1765000000000",
    "date_updated": "1765000100000",
}


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("kind", "task"),
        ("native_id", "t9"),
        ("container_id", "301"),
        ("title", "이름"),
        ("body", "설명"),
        ("permalink", "https://app.clickup.com/t/t9"),
        ("url_origin", "api"),
        ("source_state", "open"),
        ("assignee_ids", ["7"]),
    ],
)
def test_clickup_task_mapping(field: str, expected: object) -> None:
    assert getattr(normalize_task(TASK, SCOPE), field) == expected


def test_clickup_scopes_walk_team_space_folder_list(settings: Settings, clock: FakeClock) -> None:
    src = ClickUpSource(settings, clock=clock)
    assert [s.scope_id for s in src.scopes()] == ["list:301", "list:302"]


def test_clickup_comment_permalink_is_constructed(settings: Settings, clock: FakeClock) -> None:
    recs = list(ClickUpSource(settings, clock=clock).iter_records(SCOPE, _window(clock), {}))
    comment = next(r for r in recs if r.kind == "comment")
    assert comment.permalink == "https://app.clickup.com/t/t1?comment=c1"
    assert comment.url_origin == "constructed" and comment.parent_key == "clickup:task:t1"


def test_clickup_disabled_without_token(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUB_OFFLINE", "0")
    from hub.config import load_settings

    assert ClickUpSource(load_settings(settings.root)).enabled() is False


# ---------------------------------------------------------------- GitHub


def test_github_pull_request_key_sets_kind_pr() -> None:
    issue = {"number": 1, "title": "t", "pull_request": {}, "html_url": "https://github.com/o/r/pull/1"}
    assert normalize_issue(issue, "o/r").kind == "pr"


def test_github_issue_without_pr_key_is_issue() -> None:
    assert normalize_issue({"number": 2, "title": "t"}, "o/r").kind == "issue"


def test_github_commit_title_is_first_line() -> None:
    c = {"sha": "s", "html_url": "u", "commit": {"message": "첫 줄\n\n본문"}}
    assert normalize_commit(c, "o/r").title == "첫 줄"


def test_github_iter_records_includes_comments_and_commits(settings: Settings, clock: FakeClock) -> None:
    src = GitHubSource(settings, clock=clock)
    kinds = sorted(r.kind for r in src.iter_records(src.scopes()[0], _window(clock), {}))
    assert kinds == ["commit", "issue", "issue_comment", "pr", "review_comment"]


def test_github_review_comments_stop_at_window_start(settings: Settings, clock: FakeClock) -> None:
    src = GitHubSource(settings, clock=clock)
    narrow = Window(start=clock.now(), end=clock.now())  # 모든 리뷰 코멘트가 window 이전
    kinds = [r.kind for r in src.iter_records(src.scopes()[0], narrow, {})]
    assert "review_comment" not in kinds


# ---------------------------------------------------------------- Slack


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("<@U1> 안녕", "@홍 안녕"),
        ("<#C1|일반> 공지", "#일반 공지"),
        ("<https://x.test|라벨>", "[라벨](https://x.test)"),
        ("*굵게* 와 _기울임_ ~취소~", "굵게 와 기울임 취소"),
        ("a\n\n\n\nb", "a\n\nb"),
        ("*토스페이먼츠*로 확정", "토스페이먼츠로 확정"),
        ("&lt;태그&gt; &amp;", "<태그> &"),
        ("<!here> 확인", "@here 확인"),
    ],
)
def test_mrkdwn_to_text(raw: str, expected: str) -> None:
    assert mrkdwn_to_text(raw, {"U1": "홍"}) == expected


def test_slack_records_skip_ignored_subtypes_and_fetch_replies(settings: Settings, clock: FakeClock) -> None:
    src = SlackSource(settings, clock=clock)
    scope = src.scopes()[0]
    recs = list(src.iter_records(scope, _window(clock), {}))
    assert [r.kind for r in recs] == ["message", "message", "reply"]
    assert recs[2].parent_key == "slack:message:C0000000001:1796450000.000100"


def test_slack_permalink_with_thread(settings: Settings, clock: FakeClock) -> None:
    url, origin = SlackSource(settings, clock=clock).permalink("C1", "1796450050.000300", "1796450000.000100")
    assert url == "https://example.slack.com/archives/C1/p1796450050000300?thread_ts=1796450000.000100&cid=C1"
    assert origin == "constructed"


def test_slack_thread_budget_defers_rest_to_state(settings: Settings, clock: FakeClock) -> None:
    src = SlackSource(settings, clock=clock)
    src._thread_budget = 0
    state: dict = {}
    list(src.iter_records(src.scopes()[0], _window(clock), state))
    assert state["threads_pending"] == ["1796450000.000100"]


def test_slack_disabled_by_default_config(root, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    (root / "config.toml").write_text("[slack]\nenabled = false\n", encoding="utf-8")
    from hub.config import load_settings

    assert SlackSource(load_settings(root)).enabled() is False


def test_slack_thread_budget_keeps_unique_pending_order(settings: Settings, clock: FakeClock) -> None:
    src = SlackSource(settings, clock=clock)
    src._thread_budget = 1
    state = {"threads_pending": ["1796450000.000100", "second", "second", "third"]}
    list(src.iter_records(src.scopes()[0], _window(clock), state))
    assert state["threads_pending"] == ["second", "third"]
