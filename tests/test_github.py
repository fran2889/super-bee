import json
import os
import shutil
import subprocess

import pytest

from coder_bee.commands import CommandResult, SubprocessRunner
from coder_bee.config import LabelSet
from coder_bee.errors import CoderBeeError
from coder_bee.github import (
    DECISIONS_MARKER,
    NEEDS_INPUT_MARKER,
    Comment,
    GitHub,
    GitHubError,
    Issue,
    IssueSummary,
    human_answers,
    latest_question_comment,
)


class FakeRunner:
    def __init__(self, outputs=()):
        self.outputs = list(outputs)
        self.calls = []
        self.inputs = []

    def run(self, argv, **kw):
        self.calls.append(tuple(argv))
        self.inputs.append(kw.get("input"))
        return CommandResult(tuple(argv), 0, self.outputs.pop(0), "")


def _comment_payload(
    *,
    login="user",
    body="body",
    url="https://example.test/c",
    created_at="2026-11-25T10:00:00Z",
    comment_id=3987079426,
):
    """A comment as returned by the REST issue-comments endpoint."""
    return {
        "id": comment_id,
        "user": {"login": login},
        "body": body,
        "html_url": url,
        "created_at": created_at,
    }


def _comments_page(*comments):
    """The slurped ``gh api --paginate --slurp`` shape for one page."""
    return json.dumps([list(comments)])


def _issue_payload(**overrides):
    payload = {
        "number": 7,
        "title": "Fix the thing",
        "body": "Details",
        "url": "https://github.com/acme/widgets/issues/7",
        "state": "OPEN",
        "labels": [{"name": "agent:ready"}],
    }
    payload.update(overrides)
    return json.dumps(payload)


def _assert_never_comments_with_json(calls):
    for call in calls:
        assert not ("--comments" in call and "--json" in call), call


# --- comment answer extraction ---------------------------------------------


def test_only_latest_answer_cycle_counts():
    cs = [
        Comment("a", "body", "u0", "t0"),
        Comment("bot", f"q1 {NEEDS_INPUT_MARKER}", "u1", "t1"),
        Comment("a", "answer1", "u2", "t2"),
        Comment("bot", f"q2 {NEEDS_INPUT_MARKER}", "u3", "t3"),
        Comment("a", "answer2", "u4", "t4"),
    ]
    assert [c.body for c in human_answers(cs)] == ["answer2"]


def test_no_marker_treats_comments_as_discussion_not_answers():
    cs = [Comment("a", "context", "u", "t")]
    assert human_answers(cs) == []


def test_agent_marker_comments_are_never_human_answers():
    cs = [
        Comment("bot", f"question {NEEDS_INPUT_MARKER}", "u0", "t0"),
        Comment("a", "Use Postgres", "u1", "t1"),
        Comment("bot", "failed marker <!-- coder-bee:failed -->", "u2", "t2"),
        Comment("bot", "partial marker <!-- coder-bee:partial -->", "u3", "t3"),
        Comment("a", "Also add tests", "u4", "t4"),
    ]
    assert [c.body for c in human_answers(cs)] == ["Use Postgres", "Also add tests"]


def test_answers_before_the_marker_are_ignored():
    cs = [
        Comment("a", "old context", "u0", "t0"),
        Comment("bot", f"question {NEEDS_INPUT_MARKER}", "u1", "t1"),
        Comment("a", "answer", "u2", "t2"),
    ]
    assert human_answers(cs) == [cs[2]]


def test_no_comments_after_the_marker_returns_empty():
    cs = [Comment("bot", f"question {NEEDS_INPUT_MARKER}", "u", "t")]
    assert human_answers(cs) == []


def test_answers_keep_all_non_marker_comments_after_the_marker():
    cs = [
        Comment("bot", f"question {NEEDS_INPUT_MARKER}", "u0", "t0"),
        Comment("a", "first", "u1", "t1"),
        Comment("b", "second", "u2", "t2"),
    ]
    assert [c.body for c in human_answers(cs)] == ["first", "second"]


def test_latest_question_comment_is_the_last_marker():
    cs = [
        Comment("bot", f"q1 {NEEDS_INPUT_MARKER}", "u0", "t0"),
        Comment("a", "answer", "u1", "t1"),
        Comment("bot", f"q2 {NEEDS_INPUT_MARKER}", "u2", "t2"),
    ]
    assert latest_question_comment(cs) is cs[2]


def test_latest_question_comment_is_none_without_marker():
    assert latest_question_comment([Comment("a", "hi", "u", "t")]) is None


# --- view_issue ------------------------------------------------------------


def test_view_issue_parses_json_and_rest_comments():
    r = FakeRunner(
        [
            _issue_payload(),
            _comments_page(_comment_payload(login="alice", body="hello")),
        ]
    )
    issue = GitHub("acme/widgets", r).view_issue(7)

    assert issue == Issue(
        number=7,
        title="Fix the thing",
        body="Details",
        url="https://github.com/acme/widgets/issues/7",
        state="OPEN",
        labels=("agent:ready",),
        comments=(
            Comment(
                author="alice",
                body="hello",
                url="https://example.test/c",
                created_at="2026-11-25T10:00:00Z",
            ),
        ),
    )
    assert r.calls[0] == (
        "gh",
        "issue",
        "view",
        "7",
        "--repo",
        "acme/widgets",
        "--json",
        "number,title,body,url,state,labels",
    )
    assert r.calls[1] == (
        "gh",
        "api",
        "repos/acme/widgets/issues/7/comments",
        "--paginate",
        "--slurp",
    )
    _assert_never_comments_with_json(r.calls)


def test_view_issue_flattens_paginated_comment_pages():
    pages = json.dumps(
        [
            [_comment_payload(login="a", body="first", comment_id=1)],
            [_comment_payload(login="b", body="second", comment_id=2)],
        ]
    )
    issue = GitHub("acme/widgets", FakeRunner([_issue_payload(), pages])).view_issue(7)
    assert [comment.body for comment in issue.comments] == ["first", "second"]


def test_view_issue_tolerates_missing_body_and_empty_lists():
    payload = _issue_payload(body=None, labels=[])
    issue = GitHub("acme/widgets", FakeRunner([payload, _comments_page()])).view_issue(
        7
    )
    assert issue.body == ""
    assert issue.labels == ()
    assert issue.comments == ()


def test_view_issue_rejects_invalid_json():
    with pytest.raises(GitHubError):
        GitHub("acme/widgets", FakeRunner(["not json"])).view_issue(7)


def test_github_error_is_a_coder_bee_error():
    assert issubclass(GitHubError, CoderBeeError)


# --- listing ---------------------------------------------------------------


def test_list_ready_sorts_by_created_at():
    payload = json.dumps(
        [
            {
                "number": 9,
                "title": "Later",
                "url": "https://example.test/9",
                "createdAt": "2026-11-25T12:00:00Z",
            },
            {
                "number": 3,
                "title": "Earlier",
                "url": "https://example.test/3",
                "createdAt": "2026-11-24T08:00:00Z",
            },
        ]
    )
    r = FakeRunner([payload])
    ready = GitHub("acme/widgets", r).list_ready("queue")

    assert ready == [
        IssueSummary(3, "Earlier", "https://example.test/3", "2026-11-24T08:00:00Z"),
        IssueSummary(9, "Later", "https://example.test/9", "2026-11-25T12:00:00Z"),
    ]
    assert r.calls[0] == (
        "gh",
        "issue",
        "list",
        "--repo",
        "acme/widgets",
        "--state",
        "open",
        "--label",
        "queue",
        "--limit",
        "100",
        "--json",
        "number,title,url,createdAt",
    )


def test_list_in_progress_returns_numbers():
    payload = json.dumps([{"number": 9}, {"number": 3}])
    r = FakeRunner([payload])
    assert GitHub("acme/widgets", r).list_in_progress("doing") == [3, 9]
    assert "--label" in r.calls[0] and "doing" in r.calls[0]
    assert r.calls[0][r.calls[0].index("--json") + 1] == "number"


# --- labels ----------------------------------------------------------------


def test_ensure_labels_creates_only_missing_labels():
    r = FakeRunner([json.dumps([{"name": "agent:ready"}])] + [""] * 5)
    GitHub("acme/widgets", r).ensure_labels(LabelSet())

    assert r.calls[0] == (
        "gh",
        "label",
        "list",
        "--repo",
        "acme/widgets",
        "--json",
        "name",
        "--limit",
        "500",
    )
    assert [call[3] for call in r.calls[1:]] == [
        "agent:in-progress",
        "agent:needs-input",
        "agent:review",
        "agent:failed",
        "agent:generated",
    ]
    for call in r.calls[1:]:
        assert call[:3] == ("gh", "label", "create")
        assert call[call.index("--repo") + 1] == "acme/widgets"


def test_ensure_labels_creates_nothing_when_all_exist():
    names = [
        {"name": "agent:ready"},
        {"name": "agent:in-progress"},
        {"name": "agent:needs-input"},
        {"name": "agent:review"},
        {"name": "agent:failed"},
        {"name": "agent:generated"},
    ]
    r = FakeRunner([json.dumps(names)])
    GitHub("acme/widgets", r).ensure_labels(LabelSet())
    assert len(r.calls) == 1


def test_ensure_labels_deduplicates_repeated_label_values():
    r = FakeRunner([json.dumps([])] + [""] * 6)
    labels = LabelSet(
        ready="agent:todo",
        in_progress="agent:todo",
        needs_input="agent:todo",
        review="agent:todo",
        failed="agent:todo",
        generated="agent:todo",
    )
    GitHub("acme/widgets", r).ensure_labels(labels)
    assert len(r.calls) == 2


# --- label transitions -----------------------------------------------------


def test_claim_uses_labels():
    r = FakeRunner([""])
    GitHub("acme/widgets", r).claim(7, LabelSet())
    assert "--add-label" in r.calls[0] and "agent:in-progress" in r.calls[0]
    assert "agent:ready" in " ".join(r.calls[0])


def test_claim_removes_stale_state_labels_and_assigns_me():
    r = FakeRunner([""])
    GitHub("acme/widgets", r).claim(7, LabelSet())
    call = r.calls[0]

    assert call[:4] == ("gh", "issue", "edit", "7")
    removed = [call[i + 1] for i, token in enumerate(call) if token == "--remove-label"]
    assert removed == [
        "agent:ready",
        "agent:needs-input",
        "agent:failed",
        "agent:review",
    ]
    assert call[call.index("--add-label") + 1] == "agent:in-progress"
    assert call[call.index("--add-assignee") + 1] == "@me"


def test_claim_uses_configured_labels():
    r = FakeRunner([""])
    labels = LabelSet(
        ready="queue", in_progress="doing", needs_input="ask", failed="broken"
    )
    GitHub("acme/widgets", r).claim(7, labels)
    joined = " ".join(r.calls[0])
    assert (
        "doing" in joined
        and "queue" in joined
        and "ask" in joined
        and "broken" in joined
    )


def test_release_requeue_adds_ready():
    r = FakeRunner([""])
    GitHub("acme/widgets", r).release(7, LabelSet(), requeue=True)
    call = r.calls[0]
    assert call[:4] == ("gh", "issue", "edit", "7")
    assert call[call.index("--remove-label") + 1] == "agent:in-progress"
    assert call[call.index("--add-label") + 1] == "agent:ready"


def test_release_without_requeue_only_removes_in_progress():
    r = FakeRunner([""])
    GitHub("acme/widgets", r).release(7, LabelSet(), requeue=False)
    call = r.calls[0]
    assert call[call.index("--remove-label") + 1] == "agent:in-progress"
    assert "--add-label" not in call


def test_mark_needs_input_adds_needs_input_and_clears_active_labels():
    r = FakeRunner([""])
    GitHub("acme/widgets", r).mark_needs_input(7, LabelSet())
    call = r.calls[0]
    assert call[call.index("--add-label") + 1] == "agent:needs-input"
    removed = [call[i + 1] for i, token in enumerate(call) if token == "--remove-label"]
    assert removed == ["agent:in-progress", "agent:ready"]


def test_mark_review_adds_review_and_clears_active_labels():
    r = FakeRunner([""])
    GitHub("acme/widgets", r).mark_review(7, LabelSet())
    call = r.calls[0]
    assert call[call.index("--add-label") + 1] == "agent:review"
    removed = [call[i + 1] for i, token in enumerate(call) if token == "--remove-label"]
    assert removed == ["agent:in-progress", "agent:ready"]


def test_mark_failed_adds_failed_and_clears_in_progress():
    r = FakeRunner([""])
    GitHub("acme/widgets", r).mark_failed(7, LabelSet())
    call = r.calls[0]
    assert call[call.index("--add-label") + 1] == "agent:failed"
    removed = [call[i + 1] for i, token in enumerate(call) if token == "--remove-label"]
    assert removed == ["agent:in-progress"]


# --- issue comment upsert --------------------------------------------------


def test_upsert_issue_comment_creates_when_marker_absent():
    comments = _comments_page(_comment_payload(body="plain"))
    created = "https://github.com/acme/widgets/issues/7#issuecomment-99"
    r = FakeRunner([comments, created])
    url = GitHub("acme/widgets", r).upsert_issue_comment(
        7, f"question {NEEDS_INPUT_MARKER}", NEEDS_INPUT_MARKER
    )

    assert url == created
    assert r.calls[0] == (
        "gh",
        "api",
        "repos/acme/widgets/issues/7/comments",
        "--paginate",
        "--slurp",
    )
    assert r.calls[1] == (
        "gh",
        "issue",
        "comment",
        "7",
        "--repo",
        "acme/widgets",
        "--body-file",
        "-",
    )
    assert r.inputs[1] == f"question {NEEDS_INPUT_MARKER}"
    _assert_never_comments_with_json(r.calls)


def test_upsert_issue_comment_patches_the_last_marker_comment():
    comments = _comments_page(
        _comment_payload(body=f"old {NEEDS_INPUT_MARKER}", comment_id=11),
        _comment_payload(body="answer"),
        _comment_payload(body=f"newer {NEEDS_INPUT_MARKER}", comment_id=22),
    )
    patched = json.dumps({"html_url": "https://example.test/comment-22"})
    r = FakeRunner([comments, patched])
    url = GitHub("acme/widgets", r).upsert_issue_comment(
        7, f"replacement {NEEDS_INPUT_MARKER}", NEEDS_INPUT_MARKER
    )

    assert url == "https://example.test/comment-22"
    assert r.calls[1] == (
        "gh",
        "api",
        "-X",
        "PATCH",
        "repos/acme/widgets/issues/comments/22",
        "-f",
        f"body=replacement {NEEDS_INPUT_MARKER}",
    )
    assert r.inputs[1] is None


def test_upsert_issue_comment_matches_only_the_requested_marker():
    comments = _comments_page(
        _comment_payload(body=f"decisions {DECISIONS_MARKER}", comment_id=5)
    )
    created = "https://example.test/new"
    r = FakeRunner([comments, created])
    GitHub("acme/widgets", r).upsert_issue_comment(
        7, f"question {NEEDS_INPUT_MARKER}", NEEDS_INPUT_MARKER
    )
    assert r.calls[1][2] == "comment"


def test_upsert_issue_comment_requires_a_numeric_rest_id_for_patching():
    comments = _comments_page({"body": f"question {NEEDS_INPUT_MARKER}"})
    with pytest.raises(GitHubError):
        GitHub("acme/widgets", FakeRunner([comments])).upsert_issue_comment(
            7, f"question {NEEDS_INPUT_MARKER}", NEEDS_INPUT_MARKER
        )


def test_upsert_issue_comment_rejects_graphql_node_ids():
    comments = _comments_page(
        {"id": "IC_kwDODKw3uc7tpgEC", "body": f"question {NEEDS_INPUT_MARKER}"}
    )
    with pytest.raises(GitHubError):
        GitHub("acme/widgets", FakeRunner([comments])).upsert_issue_comment(
            7, f"question {NEEDS_INPUT_MARKER}", NEEDS_INPUT_MARKER
        )


# --- pull requests ---------------------------------------------------------


def test_pr_for_branch_returns_open_pr_url():
    r = FakeRunner([json.dumps([{"url": "https://github.com/acme/widgets/pull/9"}])])
    assert (
        GitHub("acme/widgets", r).pr_for_branch("agent/issue-7-fix")
        == "https://github.com/acme/widgets/pull/9"
    )
    assert r.calls[0] == (
        "gh",
        "pr",
        "list",
        "--repo",
        "acme/widgets",
        "--head",
        "agent/issue-7-fix",
        "--state",
        "open",
        "--limit",
        "1",
        "--json",
        "url",
    )


def test_pr_for_branch_returns_none_without_a_pr():
    assert (
        GitHub("acme/widgets", FakeRunner([json.dumps([])])).pr_for_branch("b") is None
    )


def test_create_pr_sends_body_and_returns_url():
    r = FakeRunner(["https://github.com/acme/widgets/pull/12\n"])
    url = GitHub("acme/widgets", r).create_pr(
        title="Fix the thing", body="Closes #7", branch="agent/issue-7-fix", base="main"
    )

    assert url == "https://github.com/acme/widgets/pull/12"
    call = r.calls[0]
    assert call[:3] == ("gh", "pr", "create")
    assert call[call.index("--title") + 1] == "Fix the thing"
    assert call[call.index("--head") + 1] == "agent/issue-7-fix"
    assert call[call.index("--base") + 1] == "main"
    assert call[call.index("--body-file") + 1] == "-"
    assert r.inputs[0] == "Closes #7"


def test_create_pr_passes_labels():
    r = FakeRunner(["https://github.com/acme/widgets/pull/12"])

    url = GitHub("acme/widgets", r).create_pr(
        title="fix: callback",
        body="body",
        branch="fix/callback",
        base="main",
        labels=("agent:generated",),
    )

    assert url == "https://github.com/acme/widgets/pull/12"
    assert r.calls[0][-2:] == ("--label", "agent:generated")


def test_recent_merged_pulls_excludes_generated_and_overfetches():
    payload = json.dumps(
        [
            {
                "number": 9,
                "title": "own",
                "body": "b",
                "labels": [{"name": "agent:generated"}],
            },
            {"number": 8, "title": "human", "body": "b2", "labels": []},
            {"number": 7, "title": "human 2", "body": "b3", "labels": []},
        ]
    )
    r = FakeRunner([payload])

    pulls = GitHub("acme/widgets", r).recent_merged_pulls(
        2, exclude_labels=("agent:generated",)
    )

    assert [pull.number for pull in pulls] == [8, 7]
    assert r.calls[0][:5] == ("gh", "pr", "list", "--repo", "acme/widgets")
    assert "--state" in r.calls[0] and "merged" in r.calls[0]
    assert "--limit" in r.calls[0]


def test_recent_merged_pulls_skips_malformed_items_and_truncates_bodies():
    payload = json.dumps(
        [
            {"number": "9", "title": "bad number", "body": "", "labels": []},
            {"number": 8, "title": "bad labels", "body": "", "labels": "oops"},
            {"number": 7, "title": "long", "body": "x" * 4001, "labels": []},
        ]
    )

    pulls = GitHub("acme/widgets", FakeRunner([payload])).recent_merged_pulls(5)

    assert [pull.number for pull in pulls] == [7]
    assert len(pulls[0].body) == 4000


def test_recent_merged_pulls_degrades_to_empty_on_failure(monkeypatch):
    r = FakeRunner([])

    def boom(*args, **kwargs):
        raise GitHubError("gh failed")

    monkeypatch.setattr(GitHub, "_run", boom)

    assert GitHub("acme/widgets", r).recent_merged_pulls(3) == []


def test_upsert_pr_comment_creates_when_marker_absent():
    comments = _comments_page()
    created = "https://example.test/pr-comment"
    r = FakeRunner([comments, json.dumps({"html_url": created})])
    url = GitHub("acme/widgets", r).upsert_pr_comment(
        "https://github.com/acme/widgets/pull/9",
        f"log {DECISIONS_MARKER}",
        DECISIONS_MARKER,
    )

    assert url == created
    assert r.calls[0] == (
        "gh",
        "api",
        "repos/acme/widgets/issues/9/comments",
        "--paginate",
        "--slurp",
    )
    assert r.calls[1] == (
        "gh",
        "api",
        "-X",
        "POST",
        "repos/acme/widgets/issues/9/comments",
        "-f",
        f"body=log {DECISIONS_MARKER}",
    )
    _assert_never_comments_with_json(r.calls)


def test_upsert_pr_comment_patches_the_last_marker_comment():
    comments = _comments_page(
        _comment_payload(body=f"log {DECISIONS_MARKER}", comment_id=42)
    )
    patched = json.dumps({"html_url": "https://example.test/pr-comment-42"})
    r = FakeRunner([comments, patched])
    url = GitHub("acme/widgets", r).upsert_pr_comment(
        "https://github.com/acme/widgets/pull/9",
        f"new log {DECISIONS_MARKER}",
        DECISIONS_MARKER,
    )

    assert url == "https://example.test/pr-comment-42"
    assert r.calls[1] == (
        "gh",
        "api",
        "-X",
        "PATCH",
        "repos/acme/widgets/issues/comments/42",
        "-f",
        f"body=new log {DECISIONS_MARKER}",
    )


def test_upsert_pr_comment_rejects_a_url_from_another_repository():
    with pytest.raises(GitHubError):
        GitHub("acme/widgets", FakeRunner([])).upsert_pr_comment(
            "https://github.com/other/repo/pull/9", "body", DECISIONS_MARKER
        )


def test_upsert_pr_comment_rejects_a_non_pr_url():
    with pytest.raises(GitHubError):
        GitHub("acme/widgets", FakeRunner([])).upsert_pr_comment(
            "https://github.com/acme/widgets/issues/9", "body", DECISIONS_MARKER
        )


# --- gh CLI contract guards ------------------------------------------------


def test_generated_argv_never_combines_comments_with_json():
    r = FakeRunner(
        [
            _issue_payload(),
            _comments_page(_comment_payload(body=f"q {NEEDS_INPUT_MARKER}")),
            _comments_page(_comment_payload(body=f"q {NEEDS_INPUT_MARKER}")),
            json.dumps({"html_url": "https://example.test/patched"}),
            _comments_page(_comment_payload(body=f"q {NEEDS_INPUT_MARKER}")),
            json.dumps({"html_url": "https://example.test/pr-patched"}),
        ]
    )
    gh = GitHub("acme/widgets", r)
    gh.view_issue(7)
    gh.upsert_issue_comment(7, f"q {NEEDS_INPUT_MARKER}", NEEDS_INPUT_MARKER)
    gh.upsert_pr_comment(
        "https://github.com/acme/widgets/pull/9",
        f"q {NEEDS_INPUT_MARKER}",
        NEEDS_INPUT_MARKER,
    )

    _assert_never_comments_with_json(r.calls)
    assert all("--json" not in call for call in r.calls if call[1] == "api")
    issue_patch = r.calls[3]
    pr_patch = r.calls[5]
    assert issue_patch[2:5] == (
        "-X",
        "PATCH",
        "repos/acme/widgets/issues/comments/3987079426",
    )
    assert pr_patch[2:5] == (
        "-X",
        "PATCH",
        "repos/acme/widgets/issues/comments/3987079426",
    )


def test_gh_contract_smoke_read_only():
    repo = os.environ.get("CODER_BEE_GH_SMOKE_REPO")
    if not repo:
        pytest.skip("set CODER_BEE_GH_SMOKE_REPO to run the gh contract smoke test")
    if shutil.which("gh") is None:
        pytest.skip("gh is not installed")
    if (
        subprocess.run(
            ["gh", "auth", "status"], capture_output=True, check=False
        ).returncode
        != 0
    ):
        pytest.skip("gh is not authenticated")

    number = int(os.environ.get("CODER_BEE_GH_SMOKE_ISSUE", "1"))
    issue = GitHub(repo, SubprocessRunner()).view_issue(number)

    assert issue.number == number
    assert isinstance(issue.labels, tuple)
    assert all(comment.created_at and comment.url for comment in issue.comments)
