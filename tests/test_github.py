import os
import shutil
import subprocess
from types import SimpleNamespace
from typing import get_args

import pytest
from fastcore.foundation import L

import super_bee.github as github_module
from super_bee.config import LABEL_STYLES, LabelKey, LabelSet
from super_bee.errors import SuperBeeError
from super_bee.github import (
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


def _issue_payload(**overrides):
    payload = {
        "number": 7,
        "title": "Fix the thing",
        "body": "Details",
        "html_url": "https://github.com/acme/widgets/issues/7",
        "state": "open",
        "labels": [{"name": "agent:ready"}],
    }
    payload.update(overrides)
    return payload


def _page(pages, page):
    return pages[page - 1] if 1 <= page <= len(pages) else []


class FakeEndpoint:
    """Records one endpoint call and delegates to the fake API's state."""

    def __init__(self, name, api):
        self.name = name
        self.api = api

    def __call__(self, *args, **kwargs):
        self.api.calls.append((self.name, args, kwargs))
        if self.api.failure is not None:
            raise self.api.failure
        return self.api.handle(self.name, *args, **kwargs)


class FakeGhApi:
    """A stateful, REST-shaped fake of the ``ghapi`` groups super-bee uses."""

    def __init__(self):
        self.calls = []
        self.failure = None
        self.issue = _issue_payload()
        self.issue_list = []
        self.comment_pages = [[]]
        self.label_pages = [[]]
        self.issue_labels = [{"name": "agent:ready"}]
        self.pull_list = []
        self.authenticated_login = "super-bee"
        self.created_comments = []
        self.updated_comments = []
        self.created_labels = []
        self.updated_labels = []
        self.set_label_calls = []
        self.added_labels = []
        self.assigned = []
        self.created_pulls = []
        self._next_comment_id = 100

        self.issues = SimpleNamespace(
            get=FakeEndpoint("issues.get", self),
            list_for_repo=FakeEndpoint("issues.list_for_repo", self),
            list_comments=FakeEndpoint("issues.list_comments", self),
            list_labels_for_repo=FakeEndpoint("issues.list_labels_for_repo", self),
            list_labels_on_issue=FakeEndpoint("issues.list_labels_on_issue", self),
            create_label=FakeEndpoint("issues.create_label", self),
            update_label=FakeEndpoint("issues.update_label", self),
            set_labels=FakeEndpoint("issues.set_labels", self),
            add_labels=FakeEndpoint("issues.add_labels", self),
            add_assignees=FakeEndpoint("issues.add_assignees", self),
            create_comment=FakeEndpoint("issues.create_comment", self),
            update_comment=FakeEndpoint("issues.update_comment", self),
        )
        self.pulls = SimpleNamespace(
            list=FakeEndpoint("pulls.list", self),
            create=FakeEndpoint("pulls.create", self),
        )
        self.users = SimpleNamespace(
            get_authenticated=FakeEndpoint("users.get_authenticated", self)
        )

    def handle(self, endpoint, *args, **kwargs):
        page = kwargs.get("page", 1)
        name = endpoint
        if name == "issues.get":
            return self.issue
        if name == "issues.list_for_repo":
            return self.issue_list
        if name == "issues.list_comments":
            return _page(self.comment_pages, page)
        if name == "issues.list_labels_for_repo":
            return _page(self.label_pages, page)
        if name == "issues.list_labels_on_issue":
            return self.issue_labels if page == 1 else []
        if name == "issues.create_label":
            label = {
                "name": kwargs["name"],
                "color": kwargs.get("color"),
                "description": kwargs.get("description"),
            }
            self.created_labels.append(label)
            return label
        if name == "issues.update_label":
            label = {
                "name": kwargs["name"],
                "color": kwargs.get("color"),
                "description": kwargs.get("description"),
            }
            self.updated_labels.append(label)
            return label
        if name == "issues.set_labels":
            labels = list(kwargs["labels"])
            self.set_label_calls.append((kwargs["issue_number"], labels))
            self.issue_labels = [{"name": label} for label in labels]
            return self.issue_labels
        if name == "issues.add_labels":
            labels = tuple(kwargs["labels"])
            self.added_labels.append((kwargs["issue_number"], labels))
            existing = {label["name"] for label in self.issue_labels}
            self.issue_labels += [
                {"name": label} for label in labels if label not in existing
            ]
            return self.issue_labels
        if name == "issues.add_assignees":
            self.assigned.append((kwargs["issue_number"], tuple(kwargs["assignees"])))
            return self.issue
        if name == "issues.create_comment":
            comment = _comment_payload(
                comment_id=self._next_comment_id,
                body=kwargs["body"],
                url=f"https://example.test/comment-{self._next_comment_id}",
            )
            self._next_comment_id += 1
            self.created_comments.append(comment)
            if self.comment_pages:
                self.comment_pages[-1].append(comment)
            else:
                self.comment_pages = [[comment]]
            return comment
        if name == "issues.update_comment":
            comment = _comment_payload(
                comment_id=kwargs["comment_id"],
                body=kwargs["body"],
                url=f"https://example.test/comment-{kwargs['comment_id']}",
            )
            self.updated_comments.append(comment)
            return comment
        if name == "pulls.list":
            return self.pull_list
        if name == "pulls.create":
            number = 12 + len(self.created_pulls)
            pull = {
                "number": number,
                "title": kwargs["title"],
                "body": kwargs["body"],
                "head": kwargs["head"],
                "base": kwargs["base"],
                "html_url": f"https://github.com/acme/widgets/pull/{number}",
            }
            self.created_pulls.append(pull)
            return pull
        if name == "users.get_authenticated":
            return {"login": self.authenticated_login}
        raise AssertionError(f"unexpected endpoint: {name}")


def _github(api=None):
    return GitHub("acme/widgets", api or FakeGhApi())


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
        Comment("bot", "failed marker <!-- super-bee:failed -->", "u2", "t2"),
        Comment("bot", "partial marker <!-- super-bee:partial -->", "u3", "t3"),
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


def test_view_issue_maps_rest_issue_and_comments():
    api = FakeGhApi()
    api.issue = _issue_payload()
    api.comment_pages = [[_comment_payload(login="alice", body="hello")]]

    issue = _github(api).view_issue(7)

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
    assert ("issues.get", (), {"issue_number": 7}) in api.calls


def test_view_issue_flattens_paginated_comment_pages():
    api = FakeGhApi()
    api.comment_pages = [
        [_comment_payload(login="a", body="first", comment_id=1)],
        [_comment_payload(login="b", body="second", comment_id=2)],
        [_comment_payload(login="c", body="third", comment_id=3)],
    ]

    issue = _github(api).view_issue(7)

    assert [comment.body for comment in issue.comments] == [
        "first",
        "second",
        "third",
    ]
    comment_pages = [
        call[2]["page"] for call in api.calls if call[0] == "issues.list_comments"
    ]
    assert comment_pages == [1, 2, 3, 4]


def test_view_issue_tolerates_missing_body_and_empty_lists():
    api = FakeGhApi()
    api.issue = _issue_payload(body=None, labels=[])
    api.comment_pages = [[]]

    issue = _github(api).view_issue(7)

    assert issue.body == ""
    assert issue.labels == ()
    assert issue.comments == ()


def test_client_failure_is_wrapped_as_a_github_error():
    api = FakeGhApi()
    api.failure = RuntimeError("api boom")

    with pytest.raises(GitHubError, match="api boom"):
        _github(api).view_issue(7)


def test_malformed_issue_payload_is_a_github_error():
    api = FakeGhApi()
    api.issue = "not an object"

    with pytest.raises(GitHubError, match="expected a JSON object"):
        _github(api).view_issue(7)


def test_github_error_is_a_super_bee_error():
    assert issubclass(GitHubError, SuperBeeError)


# --- listing ---------------------------------------------------------------


def test_list_ready_sorts_by_created_at_and_drops_pull_requests():
    api = FakeGhApi()
    api.issue_list = [
        {
            "number": 9,
            "title": "Later",
            "html_url": "https://example.test/9",
            "created_at": "2026-11-25T12:00:00Z",
        },
        {
            "number": 3,
            "title": "Earlier",
            "html_url": "https://example.test/3",
            "created_at": "2026-11-24T08:00:00Z",
        },
        {
            "number": 4,
            "title": "A pull request",
            "html_url": "https://example.test/4",
            "created_at": "2026-11-23T08:00:00Z",
            "pull_request": {
                "url": "https://api.github.com/repos/acme/widgets/pulls/4"
            },
        },
    ]

    ready = _github(api).list_ready("queue")

    assert ready == [
        IssueSummary(3, "Earlier", "https://example.test/3", "2026-11-24T08:00:00Z"),
        IssueSummary(9, "Later", "https://example.test/9", "2026-11-25T12:00:00Z"),
    ]
    name, _, kwargs = api.calls[0]
    assert name == "issues.list_for_repo"
    assert kwargs["labels"] == "queue"
    assert kwargs["state"] == "open"


def test_list_in_progress_returns_sorted_numbers_and_drops_pull_requests():
    api = FakeGhApi()
    api.issue_list = [
        {"number": 9},
        {"number": 3},
        {"number": 4, "pull_request": {"url": "https://example.test/pull/4"}},
    ]

    assert _github(api).list_in_progress("doing") == [3, 9]
    name, _, kwargs = api.calls[0]
    assert name == "issues.list_for_repo"
    assert kwargs["labels"] == "doing"


# --- labels ----------------------------------------------------------------


def test_ensure_labels_creates_missing_labels_with_their_style():
    api = FakeGhApi()
    api.label_pages = [
        [
            {
                "name": "agent:ready",
                "color": "0e8a16",
                "description": "Queued for super-bee repository mode.",
            }
        ]
    ]

    _github(api).ensure_labels(LabelSet())

    assert api.created_labels == [
        {
            "name": "agent:in-progress",
            "color": "fbca04",
            "description": (
                "Claimed by a super-bee run and assigned to the authenticated account."
            ),
        },
        {
            "name": "agent:needs-input",
            "color": "d93f0b",
            "description": (
                "Paused by super-bee until a human answers the open question."
            ),
        },
        {
            "name": "agent:review",
            "color": "1d76db",
            "description": (
                "super-bee opened a pull request and is waiting for human review."
            ),
        },
        {
            "name": "agent:failed",
            "color": "b60205",
            "description": "A super-bee run failed and needs attention.",
        },
        {
            "name": "agent:generated",
            "color": "5319e7",
            "description": (
                "Applied to pull requests created by super-bee; "
                "excluded from style examples."
            ),
        },
    ]
    assert api.updated_labels == []


def test_ensure_labels_creates_and_updates_nothing_when_all_match():
    api = FakeGhApi()
    labels = LabelSet()
    api.label_pages = [
        [
            {
                "name": getattr(labels, key),
                "color": style.color,
                "description": style.description,
            }
            for key, style in LABEL_STYLES.items()
        ]
    ]

    _github(api).ensure_labels(labels)

    assert api.created_labels == []
    assert api.updated_labels == []


def test_ensure_labels_updates_labels_with_stale_metadata():
    api = FakeGhApi()
    labels = LabelSet()
    api.label_pages = [
        [
            {"name": getattr(labels, key), "color": "ededed", "description": None}
            for key in LABEL_STYLES
        ]
    ]

    _github(api).ensure_labels(labels)

    assert api.created_labels == []
    assert api.updated_labels == [
        {
            "name": getattr(labels, key),
            "color": style.color,
            "description": style.description,
        }
        for key, style in LABEL_STYLES.items()
    ]


def test_ensure_labels_updates_only_labels_that_differ():
    api = FakeGhApi()
    labels = LabelSet()
    api.label_pages = [
        [
            {
                "name": getattr(labels, key),
                "color": style.color,
                "description": "" if key == "review" else style.description,
            }
            for key, style in LABEL_STYLES.items()
        ]
    ]

    _github(api).ensure_labels(labels)

    assert api.updated_labels == [
        {
            "name": "agent:review",
            "color": "1d76db",
            "description": (
                "super-bee opened a pull request and is waiting for human review."
            ),
        }
    ]


def test_ensure_labels_deduplicates_repeated_label_values():
    api = FakeGhApi()
    labels = LabelSet(
        ready="agent:todo",
        in_progress="agent:todo",
        needs_input="agent:todo",
        review="agent:todo",
        failed="agent:todo",
        generated="agent:todo",
    )

    _github(api).ensure_labels(labels)

    assert api.created_labels == [
        {
            "name": "agent:todo",
            "color": "0e8a16",
            "description": "Queued for super-bee repository mode.",
        }
    ]


def test_every_label_key_has_a_style():
    assert set(LABEL_STYLES) == set(get_args(LabelKey))


# --- label transitions -----------------------------------------------------


def test_claim_uses_labels_and_assigns_the_authenticated_user():
    api = FakeGhApi()
    api.issue_labels = [
        {"name": "agent:ready"},
        {"name": "agent:needs-input"},
        {"name": "agent:failed"},
        {"name": "agent:review"},
        {"name": "bug"},
    ]

    _github(api).claim(7, LabelSet())

    assert api.set_label_calls[-1][0] == 7
    assert set(api.set_label_calls[-1][1]) == {"agent:in-progress", "bug"}
    assert api.assigned == [(7, ("super-bee",))]


def test_claim_uses_configured_labels():
    api = FakeGhApi()
    api.issue_labels = [{"name": "queue"}, {"name": "ask"}, {"name": "broken"}]
    labels = LabelSet(
        ready="queue", in_progress="doing", needs_input="ask", failed="broken"
    )

    _github(api).claim(7, labels)

    assert set(api.set_label_calls[-1][1]) == {"doing"}


def test_release_requeue_adds_ready():
    api = FakeGhApi()
    api.issue_labels = [{"name": "agent:in-progress"}]

    _github(api).release(7, LabelSet(), requeue=True)

    assert set(api.set_label_calls[-1][1]) == {"agent:ready"}


def test_release_without_requeue_only_removes_in_progress():
    api = FakeGhApi()
    api.issue_labels = [{"name": "agent:in-progress"}, {"name": "bug"}]

    _github(api).release(7, LabelSet(), requeue=False)

    assert set(api.set_label_calls[-1][1]) == {"bug"}


def test_mark_needs_input_adds_needs_input_and_clears_active_labels():
    api = FakeGhApi()
    api.issue_labels = [
        {"name": "agent:in-progress"},
        {"name": "agent:ready"},
        {"name": "bug"},
    ]

    _github(api).mark_needs_input(7, LabelSet())

    assert set(api.set_label_calls[-1][1]) == {"agent:needs-input", "bug"}


def test_mark_review_adds_review_and_clears_active_labels():
    api = FakeGhApi()
    api.issue_labels = [
        {"name": "agent:in-progress"},
        {"name": "agent:ready"},
        {"name": "bug"},
    ]

    _github(api).mark_review(7, LabelSet())

    assert set(api.set_label_calls[-1][1]) == {"agent:review", "bug"}


def test_mark_failed_adds_failed_and_clears_in_progress():
    api = FakeGhApi()
    api.issue_labels = [{"name": "agent:in-progress"}, {"name": "bug"}]

    _github(api).mark_failed(7, LabelSet())

    assert set(api.set_label_calls[-1][1]) == {"agent:failed", "bug"}


# --- issue comment upsert --------------------------------------------------


def test_upsert_issue_comment_creates_when_marker_absent():
    api = FakeGhApi()
    api.comment_pages = [[_comment_payload(body="plain")]]

    url = _github(api).upsert_issue_comment(
        7, f"question {NEEDS_INPUT_MARKER}", NEEDS_INPUT_MARKER
    )

    assert url == "https://example.test/comment-100"
    assert api.created_comments[-1]["body"] == f"question {NEEDS_INPUT_MARKER}"
    assert api.updated_comments == []


def test_upsert_issue_comment_patches_the_last_marker_comment():
    api = FakeGhApi()
    api.comment_pages = [
        [
            _comment_payload(body=f"old {NEEDS_INPUT_MARKER}", comment_id=11),
            _comment_payload(body="answer"),
            _comment_payload(body=f"newer {NEEDS_INPUT_MARKER}", comment_id=22),
        ]
    ]

    url = _github(api).upsert_issue_comment(
        7, f"replacement {NEEDS_INPUT_MARKER}", NEEDS_INPUT_MARKER
    )

    assert url == "https://example.test/comment-22"
    assert api.updated_comments[-1]["id"] == 22
    assert api.updated_comments[-1]["body"] == f"replacement {NEEDS_INPUT_MARKER}"
    assert api.created_comments == []


def test_upsert_issue_comment_matches_only_the_requested_marker():
    api = FakeGhApi()
    api.comment_pages = [
        [_comment_payload(body=f"decisions {DECISIONS_MARKER}", comment_id=5)]
    ]

    _github(api).upsert_issue_comment(
        7, f"question {NEEDS_INPUT_MARKER}", NEEDS_INPUT_MARKER
    )

    assert api.updated_comments == []
    assert api.created_comments[-1]["body"] == f"question {NEEDS_INPUT_MARKER}"


def test_upsert_issue_comment_requires_a_numeric_rest_id_for_patching():
    api = FakeGhApi()
    api.comment_pages = [[{"body": f"question {NEEDS_INPUT_MARKER}"}]]

    with pytest.raises(GitHubError):
        _github(api).upsert_issue_comment(
            7, f"question {NEEDS_INPUT_MARKER}", NEEDS_INPUT_MARKER
        )


def test_upsert_issue_comment_rejects_graphql_node_ids():
    api = FakeGhApi()
    api.comment_pages = [
        [{"id": "IC_kwDODKw3uc7tpgEC", "body": f"question {NEEDS_INPUT_MARKER}"}]
    ]

    with pytest.raises(GitHubError):
        _github(api).upsert_issue_comment(
            7, f"question {NEEDS_INPUT_MARKER}", NEEDS_INPUT_MARKER
        )


# --- pull requests ---------------------------------------------------------


def test_pr_for_branch_returns_open_pr_url():
    api = FakeGhApi()
    api.pull_list = [{"html_url": "https://github.com/acme/widgets/pull/9"}]

    assert (
        _github(api).pr_for_branch("agent/issue-7-fix")
        == "https://github.com/acme/widgets/pull/9"
    )
    name, _, kwargs = api.calls[0]
    assert name == "pulls.list"
    assert kwargs["head"] == "acme:agent/issue-7-fix"
    assert kwargs["state"] == "open"


def test_pr_for_branch_prefixes_the_repository_owner():
    api = FakeGhApi()
    api.pull_list = [{"html_url": "https://github.com/other/widgets/pull/4"}]

    assert (
        GitHub("other/widgets", api).pr_for_branch("fix/x")
        == "https://github.com/other/widgets/pull/4"
    )
    _, _, kwargs = api.calls[0]
    assert kwargs["head"] == "other:fix/x"


def test_pr_for_branch_returns_none_without_a_pr():
    assert _github(FakeGhApi()).pr_for_branch("b") is None


def test_create_pr_sends_body_and_returns_url():
    api = FakeGhApi()

    url = _github(api).create_pr(
        title="Fix the thing",
        body="Closes #7",
        branch="agent/issue-7-fix",
        base="main",
    )

    assert url == "https://github.com/acme/widgets/pull/12"
    assert api.created_pulls[0]["title"] == "Fix the thing"
    assert api.created_pulls[0]["head"] == "agent/issue-7-fix"
    assert api.created_pulls[0]["base"] == "main"
    assert api.created_pulls[0]["body"] == "Closes #7"


def test_create_pr_passes_labels():
    api = FakeGhApi()

    url = _github(api).create_pr(
        title="fix: callback",
        body="body",
        branch="fix/callback",
        base="main",
        labels=("agent:generated",),
    )

    assert url == "https://github.com/acme/widgets/pull/12"
    assert api.added_labels == [(12, ("agent:generated",))]


def test_recent_merged_pulls_excludes_generated_and_overfetches():
    api = FakeGhApi()
    api.pull_list = [
        {
            "number": 9,
            "title": "own",
            "body": "b",
            "labels": [{"name": "agent:generated"}],
            "merged_at": "2026-11-25T10:00:00Z",
        },
        {
            "number": 8,
            "title": "human",
            "body": "b2",
            "labels": [],
            "merged_at": "2026-11-24T10:00:00Z",
        },
        {
            "number": 7,
            "title": "human 2",
            "body": "b3",
            "labels": [],
            "merged_at": "2026-11-23T10:00:00Z",
        },
    ]

    pulls = _github(api).recent_merged_pulls(2, exclude_labels=("agent:generated",))

    assert [pull.number for pull in pulls] == [8, 7]
    name, _, kwargs = api.calls[0]
    assert name == "pulls.list"
    assert kwargs["state"] == "closed"
    assert kwargs["sort"] == "created"
    assert kwargs["direction"] == "desc"
    assert kwargs["per_page"] == 8


def test_recent_merged_pulls_skips_unmerged_malformed_and_truncates_bodies():
    api = FakeGhApi()
    api.pull_list = [
        {
            "number": 10,
            "title": "unmerged",
            "body": "",
            "labels": [],
            "merged_at": None,
        },
        {
            "number": "9",
            "title": "bad number",
            "body": "",
            "labels": [],
            "merged_at": "2026-11-24T10:00:00Z",
        },
        {
            "number": 8,
            "title": "bad labels",
            "body": "",
            "labels": "oops",
            "merged_at": "2026-11-24T10:00:00Z",
        },
        {
            "number": 7,
            "title": "long",
            "body": "x" * 4001,
            "labels": [],
            "merged_at": "2026-11-23T10:00:00Z",
        },
    ]

    pulls = _github(api).recent_merged_pulls(5)

    assert [pull.number for pull in pulls] == [7]
    assert len(pulls[0].body) == 4000


def test_recent_merged_pulls_degrades_to_empty_on_failure():
    api = FakeGhApi()
    api.failure = RuntimeError("gh failed")

    assert _github(api).recent_merged_pulls(3) == []


def test_upsert_pr_comment_creates_when_marker_absent():
    api = FakeGhApi()

    url = _github(api).upsert_pr_comment(
        "https://github.com/acme/widgets/pull/9",
        f"log {DECISIONS_MARKER}",
        DECISIONS_MARKER,
    )

    assert url == "https://example.test/comment-100"
    assert api.created_comments[-1]["body"] == f"log {DECISIONS_MARKER}"
    name, _, kwargs = api.calls[-1]
    assert name == "issues.create_comment"
    assert kwargs["issue_number"] == 9


def test_upsert_pr_comment_patches_the_last_marker_comment():
    api = FakeGhApi()
    api.comment_pages = [
        [_comment_payload(body=f"log {DECISIONS_MARKER}", comment_id=42)]
    ]

    url = _github(api).upsert_pr_comment(
        "https://github.com/acme/widgets/pull/9",
        f"new log {DECISIONS_MARKER}",
        DECISIONS_MARKER,
    )

    assert url == "https://example.test/comment-42"
    assert api.updated_comments[-1]["id"] == 42


def test_upsert_pr_comment_rejects_a_url_from_another_repository():
    with pytest.raises(GitHubError):
        _github().upsert_pr_comment(
            "https://github.com/other/repo/pull/9", "body", DECISIONS_MARKER
        )


def test_upsert_pr_comment_rejects_a_non_pr_url():
    with pytest.raises(GitHubError):
        _github().upsert_pr_comment(
            "https://github.com/acme/widgets/issues/9", "body", DECISIONS_MARKER
        )


# --- fastcore collection compatibility -------------------------------------


def test_object_list_accepts_fastcore_lists_and_tuples():
    assert github_module._object_list(L([{"name": "x"}]), "test") == [{"name": "x"}]
    assert github_module._object_list(({"name": "x"},), "test") == [{"name": "x"}]


@pytest.mark.parametrize("value", ["abc", b"abc", {"a": 1}, 5, [1]])
def test_object_list_rejects_non_object_collections(value):
    with pytest.raises(GitHubError, match="expected a JSON array of objects"):
        github_module._object_list(value, "test")


def test_view_issue_accepts_fastcore_lists():
    api = FakeGhApi()
    api.issue = _issue_payload(labels=L([{"name": "agent:ready"}]))
    api.comment_pages = [L([_comment_payload(login="alice", body="hello")])]

    issue = _github(api).view_issue(7)

    assert issue.labels == ("agent:ready",)
    assert [comment.body for comment in issue.comments] == ["hello"]


def test_issue_listings_accept_fastcore_lists():
    api = FakeGhApi()
    api.issue_list = L(
        [
            {
                "number": 3,
                "title": "Earlier",
                "html_url": "https://example.test/3",
                "created_at": "2026-11-24T08:00:00Z",
            }
        ]
    )

    assert [summary.number for summary in _github(api).list_ready("queue")] == [3]
    assert _github(api).list_in_progress("doing") == [3]


def test_ensure_labels_accepts_fastcore_pages():
    api = FakeGhApi()
    api.label_pages = [L([{"name": "agent:ready"}])]

    _github(api).ensure_labels(LabelSet())

    assert [label["name"] for label in api.created_labels] == [
        "agent:in-progress",
        "agent:needs-input",
        "agent:review",
        "agent:failed",
        "agent:generated",
    ]


def test_label_edits_accept_fastcore_labels():
    api = FakeGhApi()
    api.issue_labels = L([{"name": "agent:in-progress"}, {"name": "bug"}])

    _github(api).release(7, LabelSet(), requeue=False)

    assert set(api.set_label_calls[-1][1]) == {"bug"}


def test_recent_merged_pulls_accepts_fastcore_lists():
    api = FakeGhApi()
    api.pull_list = L(
        [
            {
                "number": 9,
                "title": "own",
                "body": "b",
                "labels": L([{"name": "agent:generated"}]),
                "merged_at": "2026-11-25T10:00:00Z",
            },
            {
                "number": 8,
                "title": "human",
                "body": "b2",
                "labels": L([]),
                "merged_at": "2026-11-24T10:00:00Z",
            },
        ]
    )

    pulls = _github(api).recent_merged_pulls(2, exclude_labels=("agent:generated",))

    assert [pull.number for pull in pulls] == [8]


# --- default client --------------------------------------------------------


def test_missing_gh_becomes_a_github_error(monkeypatch):
    def boom(*args, **kwargs):
        raise FileNotFoundError("gh")

    monkeypatch.setattr(github_module.subprocess, "run", boom)

    with pytest.raises(GitHubError, match="cannot run gh"):
        github_module._default_client("acme/widgets")


def test_failed_gh_auth_token_becomes_a_github_error(monkeypatch):
    class Result:
        returncode = 1
        stdout = ""
        stderr = "not logged in"

    monkeypatch.setattr(github_module.subprocess, "run", lambda *a, **k: Result())

    with pytest.raises(GitHubError, match="not logged in"):
        github_module._default_client("acme/widgets")


# --- optional live smoke test ----------------------------------------------


def test_gh_contract_smoke_read_only():
    repo = os.environ.get("SUPER_BEE_GH_SMOKE_REPO")
    if not repo:
        pytest.skip("set SUPER_BEE_GH_SMOKE_REPO to run the gh contract smoke test")
    if shutil.which("gh") is None:
        pytest.skip("gh is not installed")
    if (
        subprocess.run(
            ["gh", "auth", "status"], capture_output=True, check=False
        ).returncode
        != 0
    ):
        pytest.skip("gh is not authenticated")

    number = int(os.environ.get("SUPER_BEE_GH_SMOKE_ISSUE", "1"))
    issue = GitHub(repo).view_issue(number)

    assert issue.number == number
    assert isinstance(issue.labels, tuple)
    assert all(comment.created_at and comment.url for comment in issue.comments)
