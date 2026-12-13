# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the planning half of the workflow graph."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from super_bee import prompts
from super_bee.claims import ClaimRecord
from super_bee.errors import InputError
from super_bee.github import Issue
from super_bee.gitops import WorktreeRef
from super_bee.nodes._common import issue_from_state
from super_bee.nodes.brainstorm import brainstorm_issue
from super_bee.nodes.claim import claim_issue
from super_bee.nodes.design import write_design
from super_bee.nodes.design_check import check_design, route_after_design_check
from super_bee.nodes.name import name_branch
from super_bee.nodes.plan import write_plan
from super_bee.nodes.prepare import prepare_worktree, route_after_prepare
from super_bee.nodes.resolve import resolve_issue
from super_bee.schemas import (
    BuilderAnswer,
    BuilderCheckResult,
    Decision,
    NameResult,
    Question,
)
from super_bee.state import initial_state

REPO = "acme/widgets"
ISSUE_NUMBER = 7
ISSUE_SLUG = "fix-oauth-redirect-callback"


def _issue() -> Issue:
    return Issue(
        number=ISSUE_NUMBER,
        title="Add Postgres support",
        body="We need a database backend.",
        url="https://example.test/issues/7",
        state="OPEN",
        labels=("agent:ready",),
        comments=(),
    )


def test_initial_state_sets_the_documented_defaults():
    state = initial_state(
        "https://github.com/acme/widgets/issues/7", "acme/widgets", "explicit"
    )

    assert state["claim_source"] == "explicit"
    assert state["review_round"] == 0
    assert state["decisions"] == []
    assert state["open_questions"] == []
    assert state["builder_check"] == {}
    assert state["implementation_report"] == {}
    assert state["verified_head"] == ""
    assert state["pr_url"] is None
    assert state["comment_url"] is None
    assert state["outcome"] is None
    assert state["error"] is None


def test_resolve_extracts_answers_and_prior_questions(fakes, state):
    out = resolve_issue(fakes.services, state)

    assert out["human_answers"][0]["body"] == "Use Postgres"
    assert out["previous_questions"].startswith("Which DB")
    assert out["issue"]["number"] == 7
    assert out["issue"]["state"] == "OPEN"
    assert out["human_answers"] == [
        {
            "author": "alice",
            "body": "Use Postgres",
            "url": "https://github.com/acme/widgets/issues/7#issuecomment-2",
            "created_at": "2026-11-02T00:00:00Z",
        }
    ]


def test_resolve_rejects_a_closed_issue(fakes, state):
    fakes.github.issue = replace(fakes.github.issue, state="CLOSED")

    with pytest.raises(InputError, match="not open"):
        resolve_issue(fakes.services, state)


def test_resolve_rejects_a_repository_target(fakes, state):
    state["issue_url"] = "https://github.com/acme/widgets"

    with pytest.raises(InputError, match="must point at an issue"):
        resolve_issue(fakes.services, state)


def test_claim_writes_sidecar(fakes, state):
    claim_issue(fakes.services, state)

    record = fakes.claims.read("acme/widgets", 7)
    assert record is not None
    assert record.source == "queue"
    assert record.branch == ""
    assert record.worktree == ""
    assert fakes.github.claimed == [7]


def test_claim_honors_an_explicit_source(fakes, state):
    state["claim_source"] = "explicit"

    claim_issue(fakes.services, state)

    assert fakes.claims.read("acme/widgets", 7).source == "explicit"


def test_claim_preserves_a_published_record(fakes, state):
    fakes.claims.write(
        "acme/widgets",
        ClaimRecord(7, "queue", "fix/callback", "/w/issue-7", "https://x/pull/1"),
    )

    claim_issue(fakes.services, state)

    record = fakes.claims.read("acme/widgets", 7)
    assert record is not None
    assert (record.branch, record.worktree, record.pr_url) == (
        "fix/callback",
        "/w/issue-7",
        "https://x/pull/1",
    )


def test_prepare_starts_a_detached_worktree(fakes, state):
    result = prepare_worktree(fakes.services, state)

    assert result["branch"] == ""
    assert result["worktree_path"].endswith(f"issue-{ISSUE_NUMBER}-{ISSUE_SLUG}")
    assert fakes.git.worktrees[-1].branch is None
    assert route_after_prepare(result) == "name"


def test_prepare_resolves_the_base_from_origin(fakes, state):
    fakes.git.base_shas.append("fresh-sha")

    out = prepare_worktree(fakes.services, state)

    assert out["worktree_base_sha"] == "fresh-sha"
    assert fakes.git.resolved_bases == ["main"]
    assert fakes.git.heads == []


def test_prepare_reuses_a_published_record(fakes, state):
    fakes.claims.write(
        REPO,
        ClaimRecord(ISSUE_NUMBER, "queue", "fix/callback", "", "https://x/pull/1"),
    )
    fakes.github.pr_url = "https://x/pull/1"

    result = prepare_worktree(fakes.services, state)

    assert result == {"branch": "fix/callback", "existing_pr_url": "https://x/pull/1"}


def test_prepare_reuses_a_recorded_branch_with_an_open_pr(fakes, state):
    fakes.claims.write(REPO, ClaimRecord(ISSUE_NUMBER, "queue", "fix/callback", "", ""))
    fakes.github.pr_url = "https://x/pull/1"

    result = prepare_worktree(fakes.services, state)

    assert result == {"branch": "fix/callback", "existing_pr_url": "https://x/pull/1"}


def test_prepare_never_removes_the_registered_main_checkout(fakes, state):
    main = fakes.services.git.repo_dir
    main.mkdir(parents=True, exist_ok=True)
    link = fakes.services.worktree_root.parent / f"issue-{ISSUE_NUMBER}-main"
    link.symlink_to(main)
    fakes.git.worktrees.append(WorktreeRef(link, "main"))

    prepare_worktree(fakes.services, state)

    assert link not in fakes.git.removed
    assert link.exists()


def test_prepare_starts_fresh_when_the_recorded_pr_is_gone(fakes, state):
    fakes.claims.write(
        REPO,
        ClaimRecord(ISSUE_NUMBER, "queue", "fix/callback", "", "https://x/pull/1"),
    )
    fakes.github.pr_url = None

    result = prepare_worktree(fakes.services, state)

    assert result["branch"] == ""
    assert result["existing_pr_url"] is None


def test_prepare_removes_a_crashed_run_and_starts_detached(fakes, state):
    stale = fakes.services.worktree_root / f"issue-{ISSUE_NUMBER}-old"
    fakes.git.worktrees.append(WorktreeRef(stale, "fix/old"))
    fakes.git.branches.add("fix/old")
    fakes.claims.write(
        REPO, ClaimRecord(ISSUE_NUMBER, "queue", "fix/old", str(stale), "")
    )
    fakes.github.pr_url = None

    result = prepare_worktree(fakes.services, state)

    assert stale in fakes.git.removed
    assert "fix/old" not in fakes.git.branches
    assert result["branch"] == ""


def test_name_creates_the_agent_branch_and_records_it(fakes, state):
    state["branch"] = ""
    out = name_branch(fakes.services, state)

    assert out == {"branch": "fix/oauth-redirect-callback"}
    assert "fix/oauth-redirect-callback" in fakes.git.branches
    record = fakes.claims.read(REPO, ISSUE_NUMBER)
    assert record is not None
    assert record.branch == "fix/oauth-redirect-callback"
    assert record.worktree == state["worktree_path"]


def test_name_retries_with_the_rejection_reason(fakes, state):
    state["branch"] = ""
    fakes.git.remote_branches.add("fix/taken")
    fakes.agents.name_result = NameResult(branch="fix/taken", rationale="first")
    calls = []

    def name(ctx, previous="", reason=""):
        calls.append((previous, reason))
        if len(calls) == 1:
            return NameResult(branch="fix/taken", rationale="first")
        return NameResult(branch="fix/callback", rationale="second")

    fakes.agents.name = name

    out = name_branch(fakes.services, state)

    assert out == {"branch": "fix/callback"}
    assert calls[1][0] == "fix/taken"
    assert "already exists" in calls[1][1]


def test_name_falls_back_after_two_rejections(fakes, state):
    state["branch"] = ""
    fakes.agents.name_result = NameResult(branch="", rationale="bad")

    out = name_branch(fakes.services, state)

    assert out == {"branch": f"agent/issue-{ISSUE_NUMBER}-{ISSUE_SLUG}"}


def test_name_falls_back_past_a_remote_collision(fakes, state):
    state["branch"] = ""
    fakes.agents.name_result = NameResult(branch="", rationale="bad")
    fakes.git.remote_branches.add(f"agent/issue-{ISSUE_NUMBER}-{ISSUE_SLUG}")

    out = name_branch(fakes.services, state)

    assert out == {"branch": f"agent/issue-{ISSUE_NUMBER}-{ISSUE_SLUG}-2"}
    assert out["branch"] in fakes.git.branches


def test_blocking_question_routes_to_input(fakes, state):
    out = brainstorm_issue(fakes.services, state)

    assert out["open_questions"][0]["has_clear_best_candidate"] is False


def test_brainstorm_forwards_context_and_records_the_model_dump(fakes, state):
    out = brainstorm_issue(fakes.services, state)

    assert out["brainstorm"]["approach"].startswith("Persist the OAuth state")
    assert out["decisions"][0]["chosen"] == "Postgres"
    assert out["open_questions"][0]["question"].startswith("Which DB")

    _, ctx = fakes.agents.calls[-1]
    assert ctx.issue.number == 7
    assert [answer.body for answer in ctx.human_answers] == ["Use Postgres"]
    assert ctx.previous_questions.startswith("Which DB")
    assert ctx.instructions == fakes.services.config.instructions
    assert ctx.worktree == Path(state["worktree_path"])


def test_brainstorm_forwards_issue_discussion_comments(fakes, state):
    state.update(resolve_issue(fakes.services, state))

    bodies = [comment.body for comment in issue_from_state(state).comments]
    assert "The callback fails only in production." in bodies
    assert any("<!-- super-bee:needs-input -->" in body for body in bodies)
    assert "Use Postgres" in bodies

    brainstorm_issue(fakes.services, state)

    _, ctx = fakes.agents.calls[-1]
    assert [comment.body for comment in ctx.issue.comments] == bodies


def test_design_agent_writes_the_file_and_the_graph_commits_it(fakes, state):
    out = write_design(fakes.services, state)
    assert Path(out["design_path"]).read_text() == fakes.agents.design_document
    assert fakes.git.commits == ["docs: add design for issue #7"]
    assert fakes.agents.design_paths[-1] == Path(out["design_path"])
    assert fakes.git.file_commits == [
        (Path(out["design_path"]), "docs: add design for issue #7")
    ]


def test_design_retries_once_when_the_agent_writes_nothing(fakes, state):
    fakes.agents.design_writes_file = False
    with pytest.raises(Exception, match="design"):
        write_design(fakes.services, state)
    assert len(fakes.agents.design_calls) == 2


def test_design_retry_carries_the_corrective_error_and_commits_nothing(fakes, state):
    fakes.agents.design_writes_file = False
    with pytest.raises(Exception, match="design"):
        write_design(fakes.services, state)
    first, second = fakes.agents.design_calls
    assert first[-1] == ""
    assert "missing or empty" in second[-1]
    assert fakes.git.commits == []


def test_design_treats_an_empty_document_as_missing(fakes, state):
    fakes.agents.design_document = "   \n"
    with pytest.raises(Exception, match="design"):
        write_design(fakes.services, state)
    assert len(fakes.agents.design_calls) == 2


def test_plan_agent_writes_the_file_and_reads_the_design(fakes, state):
    state.update(write_design(fakes.services, state))
    out = write_plan(fakes.services, state)
    assert Path(out["plan_path"]).read_text() == fakes.agents.plan_document
    assert fakes.agents.calls[-1][-1] == Path(state["design_path"]).read_text()
    assert fakes.git.file_commits[-1] == (
        Path(out["plan_path"]),
        "docs: add plan for issue #7",
    )


def test_plan_retries_once_when_the_agent_writes_nothing(fakes, state):
    state.update(write_design(fakes.services, state))
    fakes.agents.plan_writes_file = False
    with pytest.raises(Exception, match="plan"):
        write_plan(fakes.services, state)
    assert len(fakes.agents.plan_calls) == 2


def test_plan_retry_carries_the_corrective_error_and_commits_nothing(fakes, state):
    state.update(write_design(fakes.services, state))
    fakes.git.commits.clear()
    fakes.agents.plan_writes_file = False
    with pytest.raises(Exception, match="plan"):
        write_plan(fakes.services, state)
    first, second = fakes.agents.plan_calls
    assert first[-1] == ""
    assert "missing or empty" in second[-1]
    assert fakes.git.commits == []


def test_document_paths_follow_the_skill_layout(fakes, state):
    day = datetime.now(UTC).date().isoformat()
    worktree = Path(state["worktree_path"])

    design = Path(write_design(fakes.services, state)["design_path"])
    state.update(write_plan(fakes.services, state))
    plan = Path(state["plan_path"])

    assert design == (
        worktree
        / "docs"
        / "superpowers"
        / "specs"
        / f"{day}-fix-oauth-redirect-callback-design.md"
    )
    assert plan == (
        worktree
        / "docs"
        / "superpowers"
        / "plans"
        / f"{day}-fix-oauth-redirect-callback-plan.md"
    )


def test_builder_check_appends_answers_and_commits(fakes, state):
    fakes.agents.builder_check_result = BuilderCheckResult(
        answered=[
            BuilderAnswer(
                question="Which DB?", answer="Postgres", location="Constraints"
            )
        ],
        minor_decisions=[
            Decision(
                topic="Table name", chosen="oauth_state", rationale="Matches the repo."
            )
        ],
    )
    out = check_design(fakes.services, state)
    text = Path(state["design_path"]).read_text()
    assert "## Builder check" in text
    assert "Which DB?" in text and "Postgres" in text
    assert any(d["topic"] == "Table name" for d in out["decisions"])
    assert fakes.git.commits == ["docs: address builder check for issue #7"]
    assert route_after_design_check({**state, **out}) == "plan"


def test_builder_check_blocking_question_routes_to_input(fakes, state):
    fakes.agents.builder_check_result = BuilderCheckResult(
        blocking_questions=[
            Question(
                question="Which tenant model?",
                context="It changes the schema.",
                options=["shared", "per-tenant"],
                has_clear_best_candidate=False,
            )
        ]
    )
    out = check_design(fakes.services, state)
    assert out["open_questions"][0]["question"] == "Which tenant model?"
    assert route_after_design_check({**state, **out}) == "request_input"


def test_builder_check_blocking_pile_wins_over_a_mis_flagged_question(fakes, state):
    fakes.agents.builder_check_result = BuilderCheckResult(
        answered=[BuilderAnswer(question="Which DB?", answer="Postgres")],
        minor_decisions=[
            Decision(topic="Table name", chosen="oauth_state", rationale="Matches.")
        ],
        blocking_questions=[
            Question(
                question="Which tenant model?",
                context="It changes the schema.",
                options=["shared", "per-tenant"],
                has_clear_best_candidate=True,
            )
        ],
    )

    out = check_design(fakes.services, state)

    assert [q["question"] for q in out["open_questions"]] == ["Which tenant model?"]
    assert out["open_questions"][0]["has_clear_best_candidate"] is False
    assert route_after_design_check({**state, **out}) == "request_input"


def test_builder_check_prompt_wraps_the_pinned_prompt():
    prompt = prompts.builder_check_prompt(_issue(), Path("/w/design.md"))
    assert "builder-check-prompt" in prompt
    assert "answered" in prompt and "minor" in prompt and "theirs" in prompt


def test_builder_check_with_nothing_to_fold_commits_nothing(fakes, state):
    original = Path(state["design_path"]).read_text()
    out = check_design(fakes.services, state)
    assert Path(state["design_path"]).read_text() == original
    assert fakes.git.commits == []
    assert out == {
        "builder_check": BuilderCheckResult().model_dump(),
        "decisions": state["decisions"],
        "open_questions": [],
    }
