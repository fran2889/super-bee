# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for graph assembly and deterministic routing."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from super_bee.config import GlobalConfig
from super_bee.graph import _resolved_config, build_graph, make_graph
from super_bee.schemas import (
    BrainstormResult,
    BuilderAnswer,
    BuilderCheckResult,
    Decision,
    Finding,
    ImplementationReport,
    Question,
    ReviewResult,
    TaskEvidence,
)
from super_bee.state import initial_state

REPO = "acme/widgets"
ISSUE_URL = f"https://github.com/{REPO}/issues/7"
BRANCH = "fix/oauth-redirect-callback"


def settled(fakes):
    """Remove the blocking question so brainstorming continues to design."""
    fakes.agents.brainstorm_result = fakes.agents.brainstorm_result.model_copy(
        update={"open_questions": []}
    )


def run_graph(fakes):
    graph = build_graph(fakes.services)
    return graph.invoke(initial_state(ISSUE_URL, REPO, "queue", thread_id=f"{REPO}:7"))


def test_happy_path_reaches_publish(fakes):
    settled(fakes)

    result = run_graph(fakes)

    assert result["outcome"] == "pr"
    assert result["pr_url"] == fakes.github.pr_url
    assert result["branch"] == BRANCH
    assert fakes.github.created_prs == [
        {
            "title": "fix: oauth callback",
            "branch": BRANCH,
            "base": "main",
            "labels": ["agent:generated"],
        }
    ]
    assert fakes.github.pr_bodies == ["## Summary\n\n- x"]
    assert fakes.git.pushes == [BRANCH]
    assert fakes.github.reviewed == [7]
    assert fakes.github.failed == []
    assert Path(result["worktree_path"]) not in fakes.git.removed
    assert Path(result["design_path"]).exists()
    assert Path(result["plan_path"]).exists()
    assert result["test_evidence"]["returncode"] == 0
    assert result["implementation_report"]["tasks"][0]["status"] == "done"
    record = fakes.claims.read(REPO, 7)
    assert record is not None
    assert record.branch == BRANCH
    assert record.worktree == result["worktree_path"]
    assert record.pr_url == fakes.github.pr_url


def test_rerun_after_a_pr_reuses_it_without_implementing_or_failing(fakes):
    settled(fakes)

    first = run_graph(fakes)
    assert first["outcome"] == "pr"
    assert len(fakes.github.created_prs) == 1
    assert fakes.git.pushes == [BRANCH]

    second = run_graph(fakes)

    assert second["outcome"] == "pr"
    assert second["pr_url"] == first["pr_url"]
    assert len(fakes.github.created_prs) == 1
    assert fakes.git.pushes == [BRANCH]
    assert fakes.github.failed == []
    assert len(fakes.agents.implemented) == 1
    assert len(fakes.agents.reviews) == 1
    assert fakes.agents.name_calls == [("", "")]


def test_clear_best_questions_become_agent_decisions_on_the_pr(fakes):
    fakes.agents.brainstorm_result = BrainstormResult(
        summary="Add the callback.",
        approach="Use an ORM.",
        decisions=[
            Decision(topic="Database", chosen="Postgres", rationale="Existing store.")
        ],
        open_questions=[
            Question(
                question="Which ORM?",
                context="Either library works.",
                options=["SQLAlchemy", "asyncpg"],
                recommendation="SQLAlchemy",
                has_clear_best_candidate=True,
            )
        ],
    )

    result = run_graph(fakes)

    assert result["outcome"] == "pr"
    assert any(
        decision["topic"] == "Which ORM?"
        and decision["chosen"] == "SQLAlchemy"
        and decision["context"] == "Either library works."
        for decision in result["decisions"]
    )
    comment = fakes.github.pr_comments[-1]
    assert "Which ORM?" in comment
    assert "SQLAlchemy" in comment
    assert "asyncpg" in comment


def test_builder_check_addendum_is_committed_before_planning(fakes):
    settled(fakes)
    fakes.agents.builder_check_result = BuilderCheckResult(
        answered=[BuilderAnswer(question="Which DB?", answer="Postgres")],
        minor_decisions=[
            Decision(topic="Table name", chosen="oauth_state", rationale="Repo style.")
        ],
    )

    result = run_graph(fakes)

    assert result["outcome"] == "pr"
    assert result["builder_check"]["minor_decisions"][0]["topic"] == "Table name"
    assert "docs: address builder check for issue #7" in [
        message for _, message in fakes.git.file_commits
    ]
    assert any(decision["topic"] == "Table name" for decision in result["decisions"])
    assert fakes.github.needs_input == []


def test_blocking_builder_check_reaches_request_input(fakes):
    settled(fakes)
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

    result = run_graph(fakes)

    assert result["outcome"] == "needs_input"
    assert fakes.github.needs_input == [7]
    assert fakes.agents.implemented == []
    assert fakes.github.created_prs == []
    assert "Which tenant model?" in fakes.github.issue_comments[-1].body
    assert "docs: address builder check for issue #7" not in fakes.git.commits


def test_clean_builder_check_reaches_publish(fakes):
    settled(fakes)
    result = run_graph(fakes)
    assert result["outcome"] == "pr"
    assert fakes.agents.builder_check_calls  # the node ran


def test_blocking_builder_check_reaches_needs_input(fakes):
    settled(fakes)
    fakes.agents.builder_check_result = BuilderCheckResult(
        blocking_questions=[
            Question(
                question="Which tenant model?",
                context="Schema changes.",
                options=["shared", "per-tenant"],
                has_clear_best_candidate=False,
            )
        ]
    )
    result = run_graph(fakes)
    assert result["outcome"] == "needs_input"
    assert fakes.github.created_prs == []
    assert fakes.github.needs_input == [7]


def test_blocked_task_report_fails_without_a_pr(fakes):
    settled(fakes)
    fakes.agents.implementation_report = ImplementationReport(
        tasks=[
            TaskEvidence(title="Add the table", status="blocked", reason="Ambiguous")
        ]
    )
    result = run_graph(fakes)
    assert result["outcome"] == "failed"
    assert fakes.github.created_prs == []
    assert [m for m in fakes.git.commits if not m.startswith("docs:")] == []
    assert fakes.git.pushes == []


def test_builder_check_exception_routes_to_fail_issue(fakes):
    settled(fakes)
    fakes.agents.builder_check_error = RuntimeError("checker exploded")

    result = run_graph(fakes)

    assert result["outcome"] == "failed"
    assert "checker exploded" in result["error"]
    assert fakes.github.failed == [7]
    assert fakes.github.created_prs == []


def test_blocking_brainstorm_reaches_request_input(fakes):
    result = run_graph(fakes)

    assert result["outcome"] == "needs_input"
    assert fakes.github.created_prs == []
    assert fakes.github.needs_input == [7]
    assert fakes.github.released == [(7, False)]
    assert fakes.github.issue_comments[-1].body.startswith("## Agent needs input")


def test_needs_input_side_effect_failure_routes_to_fail(fakes):
    fakes.github.fail_issue_comment = True

    result = run_graph(fakes)

    assert result["outcome"] == "failed"
    assert "needs-input comment" in result["error"]
    assert fakes.github.created_prs == []
    assert fakes.claims.read(REPO, 7) is None
    assert fakes.git.removed == [Path(result["worktree_path"])]


def test_an_exception_in_a_node_routes_to_fail_issue(fakes):
    settled(fakes)
    fakes.agents.implement_error = RuntimeError("boom")

    result = run_graph(fakes)

    assert result["outcome"] == "failed"
    assert "boom" in result["error"]
    assert fakes.github.failed == [7]
    assert fakes.github.created_prs == []
    assert fakes.github.issue_comments[-1].body.startswith("## Agent failed")
    assert fakes.git.removed == [Path(result["worktree_path"])]
    assert fakes.claims.read(REPO, 7) is None


def test_a_remote_branch_without_a_pr_routes_to_failed(fakes):
    settled(fakes)
    create_branch = fakes.git.create_branch

    def create_then_publish_remotely(branch):
        create_branch(branch)
        fakes.git.remote_branches.add(branch)

    fakes.git.create_branch = create_then_publish_remotely

    result = run_graph(fakes)

    assert result["outcome"] == "failed"
    assert "remote branch" in result["error"]
    assert fakes.github.created_prs == []
    assert fakes.git.pushes == []
    assert fakes.github.failed == [7]


def test_minor_review_findings_still_publish(fakes):
    settled(fakes)
    fakes.agents.review_result = ReviewResult(
        verdict="approve",
        summary="Only a style preference remains.",
        findings=[
            Finding(
                severity="minor",
                title="Style nit",
                file="app/oauth.py",
                line=4,
                detail="Prefer a shorter variable name.",
            )
        ],
    )

    result = run_graph(fakes)

    assert result["outcome"] == "pr"
    comment = fakes.github.pr_comments[1]
    assert "## Non-blocking findings" in comment
    assert "Style nit" in comment
    assert fakes.github.failed == []


def test_blocking_findings_loop_until_the_round_limit(fakes):
    settled(fakes)
    fakes.agents.review_result = ReviewResult(
        verdict="changes_requested",
        summary="Still broken.",
        findings=[Finding(severity="major", title="Bug", detail="Broken.")],
    )

    result = run_graph(fakes)

    assert result["outcome"] == "failed"
    assert len(fakes.agents.reviews) == 3
    assert len(fakes.agents.implemented) == 3
    assert fakes.github.created_prs == []
    assert fakes.github.failed == [7]
    assert "max_review_rounds=2" in result["error"]
    assert "[major] Bug" in result["error"]
    comment = fakes.github.issue_comments[-1].body
    assert "[major] Bug" in comment
    assert f"Run: `{REPO}:7`" in comment


def test_failing_verification_loops_until_the_round_limit(fakes):
    settled(fakes)
    fakes.runner.queue_returncodes([1, 1, 1])

    result = run_graph(fakes)

    assert result["outcome"] == "failed"
    assert result["test_evidence"]["returncode"] == 1
    assert len(fakes.agents.implemented) == 3
    assert fakes.github.created_prs == []
    assert "max_review_rounds=2" in result["error"]


def test_one_review_round_allows_one_fix_then_fails(fakes):
    settled(fakes)
    fakes.services = replace(
        fakes.services,
        config=fakes.services.config.model_copy(update={"max_review_rounds": 1}),
    )
    fakes.agents.review_result = ReviewResult(
        verdict="changes_requested",
        summary="Still broken.",
        findings=[Finding(severity="critical", title="Bad", detail="Broken.")],
    )

    result = run_graph(fakes)

    assert result["outcome"] == "failed"
    assert len(fakes.agents.implemented) == 2
    assert len(fakes.agents.reviews) == 2


def test_verify_failure_then_pass_gets_its_own_review_budget(fakes):
    settled(fakes)
    fakes.services = replace(
        fakes.services,
        config=fakes.services.config.model_copy(update={"max_review_rounds": 1}),
    )
    fakes.runner.queue_returncodes([1, 0])
    fakes.agents.review_result = ReviewResult(
        verdict="changes_requested",
        summary="Still broken.",
        findings=[Finding(severity="major", title="Bug", detail="Broken.")],
    )

    result = run_graph(fakes)

    assert result["outcome"] == "failed"
    assert result["verify_failures"] == 1
    assert result["review_round"] == 2
    assert len(fakes.agents.implemented) == 3
    assert len(fakes.agents.reviews) == 2


def test_make_graph_reads_the_configurable_inputs(fakes, monkeypatch):
    import super_bee.graph as graph_module

    captured = {}

    def fake_services(configurable):
        captured.update(configurable)
        return fakes.services

    monkeypatch.setattr(graph_module, "_services_from_configurable", fake_services)
    configurable = {
        "issue_url": ISSUE_URL,
        "repo": REPO,
        "claim_source": "explicit",
        "config": fakes.services.config,
        "global_config": GlobalConfig(),
    }

    graph = make_graph({"configurable": configurable})

    assert captured == configurable
    assert graph is not None


def test_make_graph_requires_every_documented_key():
    import pytest

    from super_bee.errors import InputError

    with pytest.raises(InputError, match="issue_url"):
        make_graph({"configurable": {}})


def test_raw_repo_config_is_merged_with_the_global_config():
    global_config = GlobalConfig(
        allowed_commands=("make test", "ruff"),
        labels={"review": "agent:needs-look"},
        base_branch="develop",
        max_review_rounds=4,
    )

    resolved = _resolved_config(
        {
            "config": {"model": "repo:model", "review_model": "repo:review"},
            "global_config": global_config,
        }
    )

    assert resolved.model == "repo:model"
    assert resolved.review_model == "repo:review"
    assert resolved.allowed_commands == ("make test", "ruff")
    assert resolved.labels.review == "agent:needs-look"
    assert resolved.base_branch == "develop"
    assert resolved.max_review_rounds == 4


def test_services_from_configurable_validates_models_before_checkout(monkeypatch):
    import pytest

    import super_bee.graph as graph_module
    from super_bee.config import ResolvedConfig

    calls = []
    monkeypatch.setattr(
        graph_module,
        "_resolved_config",
        lambda configurable: ResolvedConfig(model="a:b", review_model="c:d"),
    )
    monkeypatch.setattr(
        graph_module,
        "validate_models",
        lambda model, review_model: calls.append((model, review_model)),
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("checkout prepared before model validation")

    monkeypatch.setattr(graph_module, "prepare_checkout", forbidden)

    with pytest.raises(AssertionError, match="checkout prepared"):
        graph_module._services_from_configurable(
            {"repo": REPO, "config": {}, "global_config": {}}
        )

    assert calls == [("a:b", "c:d")]


def test_services_from_configurable_verifies_skills_before_checkout(
    monkeypatch, tmp_path
):
    import pytest

    import super_bee.graph as graph_module
    from super_bee.config import ResolvedConfig
    from super_bee.skills import SkillIntegrityError

    monkeypatch.setattr(
        graph_module,
        "_resolved_config",
        lambda configurable: ResolvedConfig(model="a:b", review_model="a:b"),
    )
    monkeypatch.setattr(graph_module, "validate_models", lambda *args: None)
    # A real damaged tree: the path has no manifest.
    monkeypatch.setattr(graph_module, "skills_dir", lambda: tmp_path / "skills")

    def forbidden(*args, **kwargs):
        raise AssertionError("checkout prepared before skills verification")

    monkeypatch.setattr(graph_module, "prepare_checkout", forbidden)

    with pytest.raises(SkillIntegrityError, match="MANIFEST.json"):
        graph_module._services_from_configurable(
            {"repo": REPO, "config": {}, "global_config": {}}
        )


def test_services_from_configurable_applies_detected_family_commands(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    import super_bee.graph as graph_module
    from super_bee.config import DEFAULT_ALLOWED_COMMANDS, ResolvedConfig

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "Cargo.toml").write_text('[package]\nname = "widgets"\n')
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(
        graph_module,
        "_resolved_config",
        lambda configurable: ResolvedConfig(
            model="a:b",
            review_model="a:b",
            allowed_commands=DEFAULT_ALLOWED_COMMANDS,
        ),
    )
    monkeypatch.setattr(graph_module, "validate_models", lambda *args: None)
    monkeypatch.setattr(
        graph_module,
        "prepare_checkout",
        lambda *args, **kwargs: SimpleNamespace(repo_dir=repo_dir),
    )

    services = graph_module._services_from_configurable(
        {"repo": REPO, "config": {}, "global_config": {}, "thread_id": f"{REPO}:7"}
    )

    assert services.verify.command == "cargo test --quiet"
    assert "cargo clippy" in services.config.allowed_commands
    assert "uv sync" not in services.config.allowed_commands
