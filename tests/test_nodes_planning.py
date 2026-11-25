"""Tests for the planning half of the workflow graph."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from coder_bee.claims import ClaimRecord
from coder_bee.errors import InputError
from coder_bee.gitops import WorktreeRef
from coder_bee.nodes._common import issue_from_state
from coder_bee.nodes.brainstorm import brainstorm_issue
from coder_bee.nodes.claim import claim_issue
from coder_bee.nodes.design import write_design
from coder_bee.nodes.plan import write_plan
from coder_bee.nodes.prepare import prepare_worktree
from coder_bee.nodes.resolve import resolve_issue
from coder_bee.state import initial_state


def test_initial_state_sets_the_documented_defaults():
    state = initial_state(
        "https://github.com/acme/widgets/issues/7", "acme/widgets", "explicit"
    )

    assert state["claim_source"] == "explicit"
    assert state["review_round"] == 0
    assert state["decisions"] == []
    assert state["open_questions"] == []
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


def test_prepare_worktree_derives_branch_and_path_from_the_title(fakes, state):
    out = prepare_worktree(fakes.services, state)

    assert out["branch"] == "agent/issue-7-fix-oauth-redirect-callback"
    assert Path(out["worktree_path"]).name == "issue-7-fix-oauth-redirect-callback"
    assert Path(out["worktree_path"]).parent == fakes.services.worktree_root
    assert Path(out["worktree_path"]).is_dir()
    assert out["worktree_base_sha"] == "0123456789abcdef0123456789abcdef01234567"


def test_prepare_worktree_resolves_the_base_from_origin(fakes, state):
    fakes.git.base_shas.append("fresh-sha")

    out = prepare_worktree(fakes.services, state)

    assert out["worktree_base_sha"] == "fresh-sha"
    assert fakes.git.resolved_bases == ["main"]
    assert fakes.git.heads == []


def test_prepare_worktree_replaces_a_stale_worktree_and_branch(fakes, state):
    path = Path(state["worktree_path"])
    fakes.git.worktrees.append(WorktreeRef(path, state["branch"]))
    fakes.git.branches.add(state["branch"])

    out = prepare_worktree(fakes.services, state)

    assert path in fakes.git.removed
    assert out["branch"] == state["branch"]
    assert Path(out["worktree_path"]).is_dir()
    assert [entry.branch for entry in fakes.git.worktrees].count(state["branch"]) == 1


def test_prepare_worktree_reuses_an_existing_pr_without_touching_git(fakes, state):
    pr_url = "https://github.com/acme/widgets/pull/9"
    fakes.github.pr_url = pr_url

    out = prepare_worktree(fakes.services, state)

    assert out["existing_pr_url"] == pr_url
    assert out["branch"] == state["branch"]
    assert fakes.git.worktrees == [WorktreeRef(fakes.git.repo_dir, None)]
    assert fakes.git.removed == []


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
    assert any("<!-- coder-bee:needs-input -->" in body for body in bodies)
    assert "Use Postgres" in bodies

    brainstorm_issue(fakes.services, state)

    _, ctx = fakes.agents.calls[-1]
    assert [comment.body for comment in ctx.issue.comments] == bodies


def test_design_and_plan_write_and_commit(fakes, state):
    out = write_design(fakes.services, state)
    state.update(out)
    design_path = Path(state["design_path"])

    day = datetime.now(UTC).date().isoformat()
    assert design_path == (
        Path(state["worktree_path"])
        / "docs"
        / "superpowers"
        / "specs"
        / f"{day}-fix-oauth-redirect-callback-design.md"
    )
    assert design_path.read_text() == fakes.agents.design_document
    assert fakes.git.commits == ["docs: add design for issue #7"]

    out = write_plan(fakes.services, state)
    state.update(out)
    plan_path = Path(state["plan_path"])

    assert plan_path == (
        Path(state["worktree_path"])
        / "docs"
        / "superpowers"
        / "plans"
        / f"{day}-fix-oauth-redirect-callback-plan.md"
    )
    assert plan_path.read_text() == fakes.agents.plan_document
    assert fakes.git.commits == [
        "docs: add design for issue #7",
        "docs: add plan for issue #7",
    ]


def test_write_plan_passes_the_written_design_to_the_agent(fakes, state):
    state.update(write_design(fakes.services, state))

    written_design = Path(state["design_path"]).read_text()
    write_plan(fakes.services, state)

    _, _, _, design = fakes.agents.calls[-1]
    assert design == written_design
