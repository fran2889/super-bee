# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for execution, review, and publication nodes."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path

from super_bee.claims import ClaimRecord
from super_bee.github import (
    DECISIONS_MARKER,
    REVIEW_MARKER,
    VERIFICATION_MARKER,
    PullRequestSummary,
)
from super_bee.gitops import WorktreeRef
from super_bee.nodes.brainstorm import brainstorm_issue, route_after_brainstorm
from super_bee.nodes.fail import fail_issue
from super_bee.nodes.implement import implement_issue, validate_report
from super_bee.nodes.needs_input import request_input
from super_bee.nodes.publish import publish_issue
from super_bee.nodes.review import (
    blocking_findings,
    minor_findings,
    review_issue,
    route_after_review,
)
from super_bee.nodes.verify import (
    VERIFY_TIMEOUT_SECONDS,
    route_after_verify,
    verify_issue,
)
from super_bee.schemas import (
    CommandEvidence,
    Decision,
    Finding,
    ImplementationReport,
    ReviewResult,
    TaskEvidence,
)
from super_bee.verify import SetupCommand, VerifyCommand


def register_worktree(fakes, state):
    """Make the fixture's worktree and branch visible to the fake git."""
    path = Path(state["worktree_path"])
    fakes.git.worktrees.append(WorktreeRef(path, state["branch"]))
    fakes.git.branches.add(state["branch"])


def test_verify_failure_loops_then_fails(fakes, state):
    fakes.runner.queue_returncodes([1, 1, 1])
    state["verify_failures"] = 0
    out = verify_issue(fakes.services, state)
    state.update(out)
    assert route_after_verify(state, 2) == "implement"
    out = verify_issue(fakes.services, state)
    state.update(out)
    assert route_after_verify(state, 2) == "implement"
    out = verify_issue(fakes.services, state)
    state.update(out)
    assert route_after_verify(state, 2) == "failed"
    assert "max_review_rounds=2" in state["error"]
    assert "exit code 1" in state["error"]


def test_one_round_means_one_verify_fix_attempt(fakes, state):
    fakes.services = replace(
        fakes.services,
        config=fakes.services.config.model_copy(update={"max_review_rounds": 1}),
    )
    fakes.runner.queue_returncodes([1, 0])
    state["verify_failures"] = 0

    first = verify_issue(fakes.services, state)
    state.update(first)
    assert first["verify_failures"] == 1
    assert route_after_verify(state, 1) == "implement"

    second = verify_issue(fakes.services, state)
    state.update(second)
    assert second["test_evidence"]["returncode"] == 0
    assert route_after_verify(state, 1) == "review"


def test_publish_runs_the_agent_with_both_tools(fakes, state):
    register_worktree(fakes, state)

    publish_issue(fakes.services, state)

    assert fakes.git.pushes == [state["branch"]]
    assert len(fakes.agents.publish_tools) == 2


def test_publish_pushes_before_the_agent_runs(fakes, state):
    register_worktree(fakes, state)
    seen = {}

    def publish(ctx, tools, *, branch, base):
        seen["pushes"] = list(fakes.git.pushes)
        fakes.github.pr_url = "https://x/pull/1"
        return "opened"

    fakes.agents.publish = publish

    publish_issue(fakes.services, state)

    assert seen["pushes"] == [state["branch"]]


def test_publish_fails_when_the_agent_opens_no_pr(fakes, state):
    register_worktree(fakes, state)
    fakes.agents.publish_opens_pr = False
    fakes.agents.publish_message = "I could not do it."

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "failed"
    assert "did not open a pull request" in out["error"]
    assert "I could not do it." in out["error"]
    assert fakes.github.reviewed == []


def test_publish_posts_evidence_and_keeps_the_record(fakes, state):
    register_worktree(fakes, state)

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "pr"
    assert len(fakes.github.pr_comments) == 3
    verification, review, decisions = fakes.github.pr_comments
    assert "## Verification" in verification
    assert "## Review" in review
    assert "## Decisions made without user input" in decisions
    record = fakes.claims.read(fakes.github.repo, state["issue"]["number"])
    assert record is not None
    assert record.pr_url == fakes.github.pr_url


def test_publish_marks_every_comment(fakes, state):
    register_worktree(fakes, state)

    publish_issue(fakes.services, state)

    verification, review, decisions = fakes.github.pr_comments
    assert VERIFICATION_MARKER in verification
    assert REVIEW_MARKER in review
    assert DECISIONS_MARKER in decisions


def test_publish_updates_existing_comments_on_reuse(fakes, state):
    register_worktree(fakes, state)

    publish_issue(fakes.services, state)
    first = list(fakes.github.pr_comments)
    publish_issue(fakes.services, state)

    assert fakes.github.pr_comments == first


def test_verification_comment_names_the_command_only(fakes, state):
    register_worktree(fakes, state)

    publish_issue(fakes.services, state)

    comment = fakes.github.pr_comments[0]
    assert "✅ `pytest -q` passed" in comment
    assert "1 passed" not in comment
    assert "exit code" not in comment


def test_review_findings_render_as_separate_items(fakes, state):
    register_worktree(fakes, state)
    state["review"] = ReviewResult(
        verdict="approve",
        summary="Sound.",
        findings=[
            Finding(
                severity="minor",
                title="First",
                file="a.py",
                line=1,
                detail="First detail.",
            ),
            Finding(
                severity="minor",
                title="Second",
                file="b.py",
                line=2,
                detail="Second detail.",
            ),
        ],
    ).model_dump()

    publish_issue(fakes.services, state)

    review = fakes.github.pr_comments[1]
    assert "First detail.\n\n- **[minor] Second** (`b.py:2`)" in review


def test_review_comment_renders_verdict_and_summary_as_sections(fakes, state):
    register_worktree(fakes, state)

    publish_issue(fakes.services, state)

    review = fakes.github.pr_comments[1]
    assert "**Verdict:** `approve`" in review
    assert "### Summary" in review
    assert "- Verdict:" not in review
    assert "- Summary:" not in review


def test_decisions_comment_renders_open_sections(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = [
        {
            "topic": "Disabled-marker reads",
            "context": "The marker doubles as a timestamp.",
            "chosen": "Parse and compare; never write.",
            "rationale": "A write makes every lookup mutate storage.",
            "alternatives": ["Keep the write", "Move cleanup"],
            "made_without_user_input": True,
        }
    ]

    publish_issue(fakes.services, state)

    decisions = fakes.github.pr_comments[-1]
    assert "### Disabled-marker reads" in decisions
    assert "The marker doubles as a timestamp." in decisions
    assert (
        "**Decision:** Parse and compare; never write. "
        "A write makes every lookup mutate storage."
    ) in decisions
    assert "**Alternatives considered:**" in decisions
    assert "<details>" not in decisions


def test_settled_decision_does_not_repeat_its_context(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = [
        {
            "topic": "Which ORM?",
            "context": "Either library works.",
            "chosen": "SQLAlchemy",
            "rationale": "Either library works.",
            "alternatives": ["asyncpg"],
            "made_without_user_input": True,
        }
    ]

    publish_issue(fakes.services, state)

    decisions = fakes.github.pr_comments[-1]
    assert decisions.count("Either library works.") == 1
    assert "**Decision:** SQLAlchemy. Either library works." in decisions


def _decision(topic, chosen="Postgres", context="", rationale="Existing store."):
    return {
        "topic": topic,
        "context": context,
        "chosen": chosen,
        "rationale": rationale,
        "alternatives": ["SQLite"],
        "made_without_user_input": True,
    }


def test_four_decisions_stay_open(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = [_decision(f"Decision {index}") for index in range(4)]

    publish_issue(fakes.services, state)

    decisions = fakes.github.pr_comments[-1]
    assert decisions.count("<details>") == 0
    assert decisions.count("### Decision ") == 4


def test_five_decisions_collapse(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = [_decision(f"Decision {index}") for index in range(5)]

    publish_issue(fakes.services, state)

    decisions = fakes.github.pr_comments[-1]
    assert decisions.count("<details>") == 5
    assert "<summary><strong>Decision 0</strong>: Postgres</summary>" in decisions
    assert "\n---\n" not in decisions


def test_collapsed_decision_escapes_summary_html(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = [
        _decision("A < B & C", chosen="x & y"),
        *[_decision(f"Decision {index}") for index in range(4)],
    ]

    publish_issue(fakes.services, state)

    decisions = fakes.github.pr_comments[-1]
    assert "A &lt; B &amp; C" in decisions
    assert "x &amp; y" in decisions


def test_open_decision_topic_stays_on_one_line(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = [_decision("First line\nSecond line")]

    publish_issue(fakes.services, state)

    decisions = fakes.github.pr_comments[-1]
    assert "### First line Second line" in decisions


def test_collapsed_decision_topic_stays_on_one_line(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = [
        _decision("First line\nSecond line"),
        *[_decision(f"Decision {index}") for index in range(4)],
    ]

    publish_issue(fakes.services, state)

    decisions = fakes.github.pr_comments[-1]
    assert "<summary><strong>First line Second line</strong>" in decisions


def test_publish_marks_partial_when_one_comment_fails(fakes, state):
    register_worktree(fakes, state)
    fakes.github.fail_pr_markers = {REVIEW_MARKER}

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "partial"
    assert len(fakes.github.pr_comments) == 2
    assert "## Verification" in fakes.github.pr_comments[0]
    assert "## Decisions made without user input" in fakes.github.pr_comments[1]
    assert "evidence comments" in fakes.github.issue_comments[-1].body


def test_rendered_comments_have_no_em_dash(fakes, state):
    register_worktree(fakes, state)
    state["implementation_report"] = ImplementationReport(
        tasks=[
            TaskEvidence(
                title="Add the table",
                status="done",
                commands=[CommandEvidence(command="pytest -q", returncode=0)],
            )
        ],
        deferred_minors=[
            Finding(severity="minor", title="Rename", detail="Shorter name.")
        ],
        unfinished="The migration is not wired into CI.",
    ).model_dump()
    state["review"] = ReviewResult(
        verdict="approve",
        summary="Sound.",
        findings=[
            Finding(
                severity="minor",
                title="Style nit",
                file="app/oauth.py",
                line=4,
                detail="Prefer a shorter variable name.",
            )
        ],
        declined_to_judge=["Concurrency is outside the spec."],
    ).model_dump()
    state["decisions"] = [
        {
            "topic": "Database",
            "chosen": "Postgres",
            "rationale": "Existing store.",
            "alternatives": ["SQLite"],
            "made_without_user_input": True,
            "context": "The queue needs durability.",
        }
    ]

    publish_issue(fakes.services, state)

    for comment in fakes.github.pr_comments:
        assert "—" not in comment


def test_publish_records_the_kept_worktree(fakes, state):
    register_worktree(fakes, state)

    publish_issue(fakes.services, state)

    record = fakes.claims.read(fakes.github.repo, state["issue"]["number"])
    assert record is not None
    assert record.worktree == state["worktree_path"]
    assert record.branch == state["branch"]
    assert record.pr_url == fakes.github.pr_url


def test_existing_pr_reuse_preserves_the_recorded_worktree(fakes, state):
    state.pop("worktree_path", None)
    fakes.claims.write(
        fakes.github.repo,
        ClaimRecord(
            state["issue"]["number"],
            "queue",
            state["branch"],
            "/w/issue-7",
            "https://x/pull/1",
        ),
    )
    fakes.github.pr_url = "https://x/pull/1"

    publish_issue(fakes.services, state)

    record = fakes.claims.read(fakes.github.repo, state["issue"]["number"])
    assert record is not None
    assert record.worktree == "/w/issue-7"


def test_publish_style_examples_skip_generated_pulls(fakes, state):
    register_worktree(fakes, state)
    fakes.github.recent_pulls = [
        PullRequestSummary(9, "own: generated", "generated body"),
        PullRequestSummary(8, "fix: human", "human body"),
    ]
    fakes.github.recent_pull_labels[9] = ("agent:generated",)
    seen = {}

    def publish(ctx, tools, *, branch, base):
        for tool in tools:
            if getattr(tool, "name", "") == "recent_merged_pull_requests":
                seen["examples"] = tool.invoke({"limit": 5})
        fakes.github.pr_url = "https://x/pull/1"
        return "opened"

    fakes.agents.publish = publish

    publish_issue(fakes.services, state)

    assert "human body" in seen["examples"]
    assert "generated body" not in seen["examples"]


def test_publish_skips_empty_evidence_on_reuse(fakes, state):
    register_worktree(fakes, state)
    fakes.github.pr_url = "https://x/pull/1"
    for key in (
        "test_evidence",
        "review",
        "decisions",
        "implementation_report",
    ):
        state.pop(key)

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "pr"
    assert fakes.github.pr_comments == []


def test_publish_comment_failure_is_partial_and_keeps_the_pr(fakes, state):
    register_worktree(fakes, state)
    fakes.github.fail_pr_comment = True

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "partial"
    assert fakes.github.pr_url is not None
    assert Path(state["worktree_path"]) not in fakes.git.removed
    record = fakes.claims.read(fakes.github.repo, state["issue"]["number"])
    assert record is not None and record.pr_url


def test_needs_input_posts_comment_without_requeue(fakes, state):
    out = request_input(fakes.services, state)
    assert out["outcome"] == "needs_input"
    assert fakes.github.issue_comments[-1].body.startswith("## Agent needs input")
    assert fakes.github.released == [(7, False)]


def test_needs_input_comment_has_no_em_dash(fakes, state):
    request_input(fakes.services, state)

    body = fakes.github.issue_comments[-1].body
    assert "—" not in body
    assert "**Database**: Postgres. The queue store already runs Postgres." in body


def test_existing_pr_is_reused_not_recreated(fakes, state):
    fakes.github.pr_url = "https://github.com/acme/widgets/pull/9"
    out = publish_issue(fakes.services, state)
    assert out["pr_url"].endswith("/9")
    assert fakes.github.created_prs == []


def test_evidence_comment_failure_is_partial(fakes, state):
    fakes.github.fail_pr_comment = True
    out = publish_issue(fakes.services, state)
    assert out["outcome"] == "partial"
    assert out["pr_url"]


def test_verify_runs_the_exact_command_with_a_sanitized_env(fakes, state, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "secret")

    out = verify_issue(fakes.services, state)

    argv, options = fakes.runner.calls[-1]
    assert argv == ("pytest", "-q")
    assert options["cwd"] == Path(state["worktree_path"])
    assert options["timeout"] == VERIFY_TIMEOUT_SECONDS
    assert options["check"] is False
    assert "GH_TOKEN" not in options["env"]
    assert options["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert out["test_evidence"] == {
        "command": "pytest -q",
        "returncode": 0,
        "output": "ok",
    }
    assert out["verify_failures"] == 0
    assert route_after_verify(out) == "review"


def test_verify_failure_records_output_and_increments_the_counter(fakes, state):
    fakes.runner.queue_returncodes([1])

    out = verify_issue(fakes.services, state)

    assert out["test_evidence"]["command"] == "pytest -q"
    assert out["test_evidence"]["returncode"] == 1
    assert "failed" in out["test_evidence"]["output"]
    assert out["verify_failures"] == 1


def _use_make_setup(fakes) -> None:
    fakes.services = replace(
        fakes.services,
        verify=VerifyCommand(
            command="make test",
            argv=("make", "test"),
            source="detected",
            setup=SetupCommand("make install", ("make", "install")),
        ),
    )


def test_verify_runs_the_make_setup_before_the_gate(fakes, state):
    _use_make_setup(fakes)
    fakes.runner.queue_returncodes([0, 0])

    out = verify_issue(fakes.services, state)

    assert [argv for argv, _ in fakes.runner.calls] == [
        ("make", "install"),
        ("make", "test"),
    ]
    setup_argv, setup_options = fakes.runner.calls[0]
    assert setup_argv == ("make", "install")
    assert setup_options["cwd"] == Path(state["worktree_path"])
    assert setup_options["timeout"] == VERIFY_TIMEOUT_SECONDS
    assert setup_options["check"] is False
    assert out["test_evidence"]["command"] == "make test"
    assert out["test_evidence"]["returncode"] == 0
    assert route_after_verify(out) == "review"


def test_verify_setup_failure_short_circuits_the_gate(fakes, state):
    _use_make_setup(fakes)
    fakes.runner.queue_returncodes([1])

    out = verify_issue(fakes.services, state)

    assert [argv for argv, _ in fakes.runner.calls] == [("make", "install")]
    assert out["test_evidence"]["command"] == "make install"
    assert out["test_evidence"]["returncode"] == 1
    assert out["verify_failures"] == 1
    assert route_after_verify(out) == "implement"


def test_verify_gate_failure_after_setup_names_the_gate(fakes, state):
    _use_make_setup(fakes)
    fakes.runner.queue_returncodes([0, 1])

    out = verify_issue(fakes.services, state)

    assert [argv for argv, _ in fakes.runner.calls] == [
        ("make", "install"),
        ("make", "test"),
    ]
    assert out["test_evidence"]["command"] == "make test"
    assert out["verify_failures"] == 1


def test_verify_settling_rerun_does_not_repeat_setup(fakes, state):
    _use_make_setup(fakes)
    fakes.git.queue_statuses([" M tests/snap.py", ""])
    fakes.runner.queue_returncodes([0, 0, 0])

    out = verify_issue(fakes.services, state)

    assert [argv for argv, _ in fakes.runner.calls] == [
        ("make", "install"),
        ("make", "test"),
        ("make", "test"),
    ]
    assert out["test_evidence"]["returncode"] == 0


def test_verify_records_a_timeout_as_a_failure(fakes, state, monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="pytest", timeout=600, output="partial")

    monkeypatch.setattr(fakes.runner, "run", timeout)

    out = verify_issue(fakes.services, state)

    assert out["test_evidence"]["returncode"] == 124
    assert out["test_evidence"]["output"] == "partial"
    assert out["verify_failures"] == 1
    assert route_after_verify(out) == "implement"


def test_verify_records_the_verified_head(fakes, state):
    out = verify_issue(fakes.services, state)
    assert out["verified_head"] == fakes.git.head()


def test_verify_commits_a_dirty_tree_and_reruns_once(fakes, state):
    fakes.git.queue_statuses([" M tests/snap.py", ""])
    fakes.runner.queue_returncodes([0, 0])
    out = verify_issue(fakes.services, state)
    assert fakes.git.tracked_commits == ["test: preserve changes from issue #7"]
    assert len(fakes.runner.calls) == 2
    assert out["test_evidence"]["returncode"] == 0
    assert out["verified_head"] == fakes.git.head()


def test_verify_commits_tracked_changes_and_leaves_untracked_files(fakes, state):
    fakes.git.queue_statuses(
        [" M tests/snap.py\n?? artifacts/snap.txt", "?? artifacts/snap.txt"]
    )
    fakes.runner.queue_returncodes([0, 0])
    out = verify_issue(fakes.services, state)
    assert fakes.git.tracked_commits == ["test: preserve changes from issue #7"]
    assert fakes.git.commits == []
    assert len(fakes.runner.calls) == 2
    assert out["error"] is None
    assert out["verified_head"] == fakes.git.head()


def test_verify_fails_when_the_second_run_still_dirties_the_tree(fakes, state):
    fakes.git.queue_statuses([" M tests/snap.py", " M tests/snap.py"])
    out = verify_issue(fakes.services, state)
    assert "keeps changing the tree" in out["error"]
    assert out["verified_head"] == ""


def test_verify_preserves_changes_from_a_moved_head(fakes, state):
    fakes.git.queue_heads(
        ["expected-sha", "moved-sha", "graph-sha", "graph-sha", "graph-sha"]
    )
    fakes.runner.queue_returncodes([0, 0])

    out = verify_issue(fakes.services, state)

    assert fakes.git.resets == ["expected-sha"]
    assert fakes.git.tracked_commits == ["test: preserve changes from issue #7"]
    assert len(fakes.runner.calls) == 2
    assert out["error"] is None
    assert out["verified_head"] == "graph-sha"


def test_verify_fails_when_the_second_run_moves_the_head_again(fakes, state):
    fakes.git.queue_heads(["expected-sha", "moved-sha", "graph-sha", "moved-again"])

    out = verify_issue(fakes.services, state)

    assert "keeps changing the tree" in out["error"]
    assert out["verified_head"] == ""


def test_implement_commits_and_passes_review_findings(fakes, state):
    finding = Finding(
        severity="major",
        title="Missing redirect test",
        file="app/oauth.py",
        line=12,
        detail="The callback has no regression test.",
    )
    state["review"] = ReviewResult(
        verdict="changes_requested",
        summary="One defect.",
        findings=[finding],
    ).model_dump()

    implement_issue(fakes.services, state)

    call = fakes.agents.implement_calls[-1]
    assert call["design"] == Path(state["design_path"]).read_text(encoding="utf-8")
    assert call["plan"] == Path(state["plan_path"]).read_text(encoding="utf-8")
    assert call["findings"] == [finding]
    assert call["prior_report"] is None
    assert fakes.git.commits == ["fix: address review findings for issue #7"]
    assert fakes.git.resets == []


def test_implement_resets_a_moved_head_before_committing(fakes, state):
    fakes.git.queue_heads(["expected-sha", "moved-sha"])

    implement_issue(fakes.services, state)

    assert fakes.git.resets == ["expected-sha"]
    assert fakes.git.commits == ["feat: implement issue #7"]


def test_implement_keeps_the_head_when_the_agent_did_not_move_it(fakes, state):
    implement_issue(fakes.services, state)

    assert fakes.git.resets == []
    assert len(fakes.git.heads) == 2


def test_implement_returns_a_valid_report_and_commits(fakes, state):
    out = implement_issue(fakes.services, state)
    assert out["implementation_report"]["tasks"][0]["status"] == "done"
    assert fakes.git.commits == ["feat: implement issue #7"]


def test_implement_rejects_a_done_task_without_evidence(fakes, state):
    fakes.agents.implementation_report = ImplementationReport(
        tasks=[TaskEvidence(title="Add the table", status="done")]
    )
    out = implement_issue(fakes.services, state)
    assert "invalid report" in out["error"]
    assert fakes.git.commits == []


def test_implement_rejects_a_blocked_task(fakes, state):
    fakes.agents.implementation_report = ImplementationReport(
        tasks=[
            TaskEvidence(
                title="Add the table", status="blocked", reason="Ambiguous schema"
            )
        ]
    )
    out = implement_issue(fakes.services, state)
    assert "blocked" in out["error"]


def test_implement_commits_nothing_for_a_blocked_report(fakes, state):
    fakes.agents.implementation_report = ImplementationReport(
        tasks=[
            TaskEvidence(
                title="Add the table", status="blocked", reason="Ambiguous schema"
            )
        ]
    )

    implement_issue(fakes.services, state)

    assert fakes.git.commits == []
    assert fakes.git.resets == []


def test_implement_merges_rulings_into_the_decision_log(fakes, state):
    fakes.agents.implementation_report = ImplementationReport(
        tasks=[
            TaskEvidence(
                title="Add the table",
                status="done",
                commands=[CommandEvidence(command="pytest -q", returncode=0)],
            )
        ],
        rulings=[
            Decision(
                topic="Column name", chosen="state", rationale="Matches the table."
            )
        ],
    )
    out = implement_issue(fakes.services, state)
    assert any(d["topic"] == "Column name" for d in out["decisions"])


def test_implement_fix_mode_passes_findings_and_the_prior_report(fakes, state):
    state["review"] = ReviewResult(
        verdict="changes_requested",
        summary="fix",
        findings=[Finding(severity="major", title="Bug", detail="Broken.")],
    ).model_dump()
    state["implementation_report"] = ImplementationReport(summary="first").model_dump()
    implement_issue(fakes.services, state)
    call = fakes.agents.implement_calls[-1]
    assert call["findings"][0].title == "Bug"
    assert call["prior_report"].summary == "first"
    assert fakes.git.commits == ["fix: address review findings for issue #7"]


def test_implement_passes_a_verification_failure_and_commits_a_fix(fakes, state):
    state["test_evidence"] = {
        "command": "pytest -q",
        "returncode": 1,
        "output": "FAILED tests/test_db.py::test_x",
    }

    implement_issue(fakes.services, state)

    call = fakes.agents.implement_calls[-1]
    assert call["findings"] == []
    assert call["verification_failure"]["command"] == "pytest -q"
    assert call["verification_failure"]["returncode"] == 1
    assert fakes.git.commits == ["fix: address review findings for issue #7"]


def test_implement_omits_a_green_verification_failure(fakes, state):
    implement_issue(fakes.services, state)

    assert fakes.agents.implement_calls[-1]["verification_failure"] is None
    assert fakes.git.commits == ["feat: implement issue #7"]


def test_implement_deduplicates_rulings_already_in_the_decision_log(fakes, state):
    state["decisions"] = [
        Decision(
            topic="Column name", chosen="state", rationale="Existing."
        ).model_dump()
    ]
    fakes.agents.implementation_report = ImplementationReport(
        tasks=[
            TaskEvidence(
                title="Add the table",
                status="done",
                commands=[CommandEvidence(command="pytest -q", returncode=0)],
            )
        ],
        rulings=[Decision(topic="column NAME", chosen="State", rationale="Duplicate.")],
    )

    out = implement_issue(fakes.services, state)

    assert [decision["topic"] for decision in out["decisions"]] == ["Column name"]


def test_implement_passes_a_worktree_diff_from_the_starting_head(fakes, state):
    fakes.git.queue_heads(["start-sha", "start-sha"])

    implement_issue(fakes.services, state)

    assert fakes.git.worktree_diff_bases == ["start-sha"]


def test_validate_report_accepts_a_done_task_with_command_evidence():
    report = ImplementationReport(
        tasks=[
            TaskEvidence(
                title="Add the table",
                status="done",
                commands=[CommandEvidence(command="pytest -q", returncode=0)],
            )
        ]
    )

    assert validate_report(report) == []


def test_validate_report_rejects_a_report_without_tasks():
    assert validate_report(ImplementationReport()) == ["the report has no tasks"]


def test_validate_report_reports_every_task_problem():
    report = ImplementationReport(
        tasks=[
            TaskEvidence(title="", status="done"),
            TaskEvidence(title="Blocked task", status="blocked"),
        ]
    )

    problems = validate_report(report)

    assert any("empty title" in problem for problem in problems)
    assert any(
        "Blocked task" in problem and "reason" in problem for problem in problems
    )


def test_validate_report_rejects_a_blank_command_evidence_entry():
    report = ImplementationReport(
        tasks=[
            TaskEvidence(
                title="Add the table",
                status="done",
                commands=[CommandEvidence(command=" ", returncode=0)],
            )
        ]
    )

    assert any("command evidence" in problem for problem in validate_report(report))


def test_review_forwards_the_diff_and_verification_evidence(fakes, state):
    out = review_issue(fakes.services, state)

    _, design, plan, diff, verification, report = fakes.agents.reviews[-1]
    assert design == Path(state["design_path"]).read_text(encoding="utf-8")
    assert plan == Path(state["plan_path"]).read_text(encoding="utf-8")
    assert diff == "diff --git a/a.txt b/a.txt\n"
    assert verification == "1 passed"
    assert report is None
    assert fakes.git.diff_bases == [state["worktree_base_sha"]]
    assert out["review"]["verdict"] == "approve"
    assert out["review_round"] == 0


def test_review_passes_the_report_to_the_agent(fakes, state):
    state["implementation_report"] = ImplementationReport(summary="report").model_dump()
    review_issue(fakes.services, state)
    assert fakes.agents.reviews[-1][-1].summary == "report"


def test_review_keeps_declined_to_judge_lines(fakes, state):
    fakes.agents.review_result = ReviewResult(
        verdict="approve",
        summary="ok",
        findings=[],
        declined_to_judge=["Concurrency is outside the spec."],
    )
    out = review_issue(fakes.services, state)
    assert out["review"]["declined_to_judge"] == ["Concurrency is outside the spec."]


def test_review_increments_only_for_critical_or_major_findings(fakes, state):
    minor = Finding(severity="minor", title="Style", detail="Prefer a shorter name.")
    major = Finding(severity="major", title="Bug", detail="The state is not validated.")
    fakes.agents.review_result = ReviewResult(
        verdict="approve", summary="Mostly fine.", findings=[minor]
    )

    assert review_issue(fakes.services, state)["review_round"] == 0

    fakes.agents.review_result = ReviewResult(
        verdict="changes_requested", summary="Fix it.", findings=[minor, major]
    )

    out = review_issue(fakes.services, state)

    assert out["review_round"] == 1
    assert blocking_findings(out["review"]) == [major]
    assert minor_findings(out["review"]) == [minor]


def test_route_after_review_blocks_until_the_rounds_run_out(fakes, state):
    major = Finding(severity="major", title="Bug", detail="Broken.")
    state["review"] = ReviewResult(
        verdict="changes_requested", summary="Fix it.", findings=[major]
    ).model_dump()

    state["review_round"] = 1
    assert route_after_review(state, 2) == "implement"
    state["review_round"] = 2
    assert route_after_review(state, 2) == "implement"
    state["review_round"] = 3
    assert route_after_review(state, 2) == "failed"

    state["review"] = ReviewResult(
        verdict="approve", summary="Fine.", findings=[]
    ).model_dump()
    assert route_after_review(state) == "publish"


def test_route_after_brainstorm_only_blocks_genuine_questions(fakes, state):
    blocking = brainstorm_issue(fakes.services, state)
    assert route_after_brainstorm(blocking) == "request_input"

    settled = fakes.agents.brainstorm_result.model_copy(update={"open_questions": []})
    state["open_questions"] = [
        question.model_dump() for question in settled.open_questions
    ]
    assert route_after_brainstorm(state) == "design"


def test_needs_input_comment_lists_questions_and_keeps_the_marker(fakes, state):
    register_worktree(fakes, state)
    state["open_questions"] = [
        question.model_dump()
        for question in fakes.agents.brainstorm_result.open_questions
    ]

    out = request_input(fakes.services, state)

    body = fakes.github.issue_comments[-1].body
    assert "Which DB should the queue use?" in body
    assert "Options: Postgres, SQLite" in body
    assert "Postgres" in body
    assert "<!-- super-bee:needs-input -->" in body
    assert out["comment_url"] == fakes.github.issue_comments[-1].url
    assert fakes.github.needs_input == [7]
    assert fakes.github.released == [(7, False)]
    assert fakes.git.removed == [Path(state["worktree_path"])]
    assert fakes.claims.read("acme/widgets", 7) is None


def test_fail_issue_comments_the_error_and_cleans_up(fakes, state):
    register_worktree(fakes, state)
    state["error"] = "RuntimeError: boom"

    out = fail_issue(fakes.services, state)

    body = fakes.github.issue_comments[-1].body
    assert out["outcome"] == "failed"
    assert body.startswith("## Agent failed")
    assert "RuntimeError: boom" in body
    assert "pytest -q" in body
    assert fakes.github.failed == [7]
    assert fakes.github.released == [(7, False)]
    assert fakes.git.removed == [Path(state["worktree_path"])]
    assert fakes.claims.read("acme/widgets", 7) is None


def test_fail_issue_keeps_a_published_record(fakes, state):
    register_worktree(fakes, state)
    fakes.claims.write(
        fakes.github.repo,
        ClaimRecord(
            state["issue"]["number"],
            "queue",
            state["branch"],
            state["worktree_path"],
            "https://x/pull/1",
        ),
    )
    state["error"] = "RuntimeError: boom"

    fail_issue(fakes.services, state)

    record = fakes.claims.read(fakes.github.repo, state["issue"]["number"])
    assert record is not None
    assert record.pr_url == "https://x/pull/1"


def test_fail_issue_cleans_up_when_the_comment_fails(fakes, state):
    register_worktree(fakes, state)
    state["error"] = "RuntimeError: original"
    fakes.github.fail_issue_comment = True

    out = fail_issue(fakes.services, state)

    assert out["outcome"] == "failed"
    assert "RuntimeError: original" in out["error"]
    assert fakes.github.released == [(7, False)]
    assert fakes.git.removed == [Path(state["worktree_path"])]
    assert fakes.claims.read("acme/widgets", 7) is None


def test_fail_issue_cleans_up_when_the_label_update_fails(fakes, state):
    register_worktree(fakes, state)
    state["error"] = "RuntimeError: original"
    fakes.github.fail_mark_failed = True

    out = fail_issue(fakes.services, state)

    assert out["outcome"] == "failed"
    assert "RuntimeError: original" in out["error"]
    assert fakes.github.released == [(7, False)]
    assert fakes.git.removed == [Path(state["worktree_path"])]
    assert fakes.claims.read("acme/widgets", 7) is None


def test_needs_input_cleans_up_when_the_comment_fails(fakes, state):
    register_worktree(fakes, state)
    fakes.github.fail_issue_comment = True

    out = request_input(fakes.services, state)

    assert out["outcome"] == "failed"
    assert "comment" in out["error"]
    assert fakes.github.released == [(7, False)]
    assert fakes.git.removed == [Path(state["worktree_path"])]
    assert fakes.claims.read("acme/widgets", 7) is None


def test_needs_input_cleans_up_when_the_label_update_fails(fakes, state):
    register_worktree(fakes, state)
    fakes.github.fail_mark_needs_input = True

    out = request_input(fakes.services, state)

    assert out["outcome"] == "failed"
    assert "label" in out["error"]
    assert fakes.github.released == [(7, False)]
    assert fakes.git.removed == [Path(state["worktree_path"])]
    assert fakes.claims.read("acme/widgets", 7) is None


def test_publish_keeps_the_worktree_and_the_branch(fakes, state):
    register_worktree(fakes, state)

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "pr"
    assert Path(state["worktree_path"]) not in fakes.git.removed
    assert state["branch"] in fakes.git.branches


def test_publish_lists_minor_findings_as_non_blocking(fakes, state):
    minor = Finding(
        severity="minor",
        title="Style nit",
        file="app/oauth.py",
        line=4,
        detail="Prefer a shorter variable name.",
    )
    state["review"] = ReviewResult(
        verdict="approve", summary="Sound.", findings=[minor]
    ).model_dump()

    publish_issue(fakes.services, state)

    comment = fakes.github.pr_comments[1]
    assert "## Non-blocking findings" in comment
    assert "Style nit" in comment
    assert "app/oauth.py:4" in comment


def test_publish_omits_non_blocking_section_without_minor_findings(fakes, state):
    publish_issue(fakes.services, state)

    assert "Non-blocking findings" not in fakes.github.pr_comments[1]


def test_evidence_comment_lists_task_verification(fakes, state):
    register_worktree(fakes, state)
    state["implementation_report"] = ImplementationReport(
        tasks=[
            TaskEvidence(
                title="Add the table",
                status="done",
                commands=[
                    CommandEvidence(command="pytest tests/test_db.py -q", returncode=0)
                ],
            )
        ]
    ).model_dump()
    publish_issue(fakes.services, state)
    comment = fakes.github.pr_comments[0]
    assert "## Task verification" in comment
    assert "Add the table" in comment
    assert "pytest tests/test_db.py -q" in comment


def test_evidence_comment_lists_unfinished_work(fakes, state):
    register_worktree(fakes, state)
    state["implementation_report"] = ImplementationReport(
        tasks=[
            TaskEvidence(
                title="Add the table",
                status="done",
                commands=[CommandEvidence(command="pytest -q", returncode=0)],
            )
        ],
        unfinished="The migration is not wired into CI.",
    ).model_dump()

    publish_issue(fakes.services, state)

    comment = fakes.github.pr_comments[1]
    assert "## Unfinished work" in comment
    assert "The migration is not wired into CI." in comment


def test_evidence_comment_lists_deferred_minors_and_declined_lines(fakes, state):
    register_worktree(fakes, state)
    state["implementation_report"] = ImplementationReport(
        deferred_minors=[
            Finding(severity="minor", title="Rename", detail="Shorter name.")
        ]
    ).model_dump()
    state["review"] = ReviewResult(
        verdict="approve",
        summary="ok",
        findings=[],
        declined_to_judge=["Concurrency is outside the spec."],
    ).model_dump()
    publish_issue(fakes.services, state)
    comment = fakes.github.pr_comments[1]
    assert "## Deferred minors" in comment and "Rename" in comment
    assert "## Reviewer declined to judge" in comment
    assert "Concurrency is outside the spec." in comment


def test_publish_omits_empty_task_and_deferral_sections(fakes, state):
    register_worktree(fakes, state)
    state.pop("implementation_report")
    state["review"] = ReviewResult(
        verdict="approve", summary="ok", findings=[], declined_to_judge=[]
    ).model_dump()

    publish_issue(fakes.services, state)

    body = "\n".join(fakes.github.pr_comments)
    assert "## Task verification" not in body
    assert "## Deferred minors" not in body
    assert "## Reviewer declined to judge" not in body
    assert "## Unfinished work" not in body


def test_publish_skips_the_decisions_comment_when_there_are_none(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = []

    publish_issue(fakes.services, state)

    assert len(fakes.github.pr_comments) == 2
    assert all(
        "Decisions made without user input" not in comment
        for comment in fakes.github.pr_comments
    )
    assert all(DECISIONS_MARKER not in comment for comment in fakes.github.pr_comments)


def test_publish_skips_the_review_comment_when_there_is_no_review(fakes, state):
    register_worktree(fakes, state)
    state.pop("review")
    state.pop("implementation_report")

    publish_issue(fakes.services, state)

    assert len(fakes.github.pr_comments) == 2
    assert all(REVIEW_MARKER not in comment for comment in fakes.github.pr_comments)
    assert all("## Review" not in comment for comment in fakes.github.pr_comments)


def test_publish_only_logs_decisions_made_without_the_user(fakes, state):
    state["decisions"] = [
        {
            "topic": "Database",
            "chosen": "Postgres",
            "rationale": "The queue already uses it.",
            "alternatives": ["SQLite"],
            "made_without_user_input": True,
        },
        {
            "topic": "Naming",
            "chosen": "CallbackStore",
            "rationale": "The user asked for it.",
            "alternatives": [],
            "made_without_user_input": False,
        },
    ]

    publish_issue(fakes.services, state)

    comment = fakes.github.pr_comments[-1]
    assert "Postgres" in comment
    assert "SQLite" in comment
    assert "CallbackStore" not in comment


def test_publish_retries_a_failing_comment(fakes, state):
    fakes.github.pr_comment_failures = 2

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "pr"
    assert fakes.github.pr_comment_attempts == 5
    assert len(fakes.github.pr_comments) == 3


def test_publish_notes_missing_evidence_comments(fakes, state):
    fakes.github.fail_pr_comment = True

    publish_issue(fakes.services, state)

    assert fakes.github.pr_comment_attempts == 9
    body = fakes.github.issue_comments[-1].body
    assert "## Evidence comments missing" in body
    assert "one or more evidence comments" in body


def test_publish_refuses_a_remote_branch_without_a_pr(fakes, state):
    fakes.git.remote_branches.add(state["branch"])

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "failed"
    assert state["branch"] in out["error"]
    assert "remote branch" in out["error"]
    assert fakes.git.pushes == []
    assert fakes.github.created_prs == []


def test_publish_refuses_a_tree_changed_after_verification(fakes, state):
    register_worktree(fakes, state)
    state["verified_head"] = "old-sha"
    out = publish_issue(fakes.services, state)
    assert out["outcome"] == "failed"
    assert "changed after verification" in out["error"]
    assert fakes.git.pushes == []
    assert fakes.github.created_prs == []


def test_publish_reuses_an_existing_pr_without_the_guard(fakes, state):
    register_worktree(fakes, state)
    fakes.github.pr_url = "https://x/pull/1"
    state.pop("verified_head")
    out = publish_issue(fakes.services, state)
    assert out["outcome"] == "pr"
    assert fakes.git.pushes == []


def test_existing_pr_does_not_push_or_create(fakes, state):
    fakes.github.pr_url = "https://github.com/acme/widgets/pull/9"

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "pr"
    assert fakes.git.pushes == []
    assert fakes.github.created_prs == []
    assert fakes.github.reviewed == [7]
    assert any("## Verification" in comment for comment in fakes.github.pr_comments)


def test_existing_pr_partial_comment_failure_keeps_the_url(fakes, state):
    fakes.github.pr_url = "https://github.com/acme/widgets/pull/9"
    fakes.github.fail_pr_comment = True

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "partial"
    assert out["pr_url"].endswith("/9")
    assert fakes.git.pushes == []
