# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Shared test doubles for the workflow graph.

The fakes implement the small surface the nodes use and record every side
effect so tests can assert what the graph did. The ``state`` fixture is a
fully planned, happy-path state for issue 7; tests that exercise planning
nodes directly can call them without first replaying the earlier nodes.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from super_bee.agents import AgentContext
from super_bee.claims import ClaimStore
from super_bee.commands import CommandError, CommandResult
from super_bee.config import LabelSet, ResolvedConfig
from super_bee.github import Comment, GitHub, GitHubError, Issue, PullRequestSummary
from super_bee.gitops import Git, Worktree, WorktreeRef
from super_bee.schemas import (
    BrainstormResult,
    BuilderCheckResult,
    CommandEvidence,
    Decision,
    ImplementationReport,
    NameResult,
    Question,
    ReviewResult,
    TaskEvidence,
)
from super_bee.services import Services
from super_bee.state import GraphState, initial_state
from super_bee.verify import VerifyCommand

REPO = "acme/widgets"
ISSUE_NUMBER = 7
ISSUE_TITLE = "Fix OAuth redirect / callback"
ISSUE_SLUG = "fix-oauth-redirect-callback"
ISSUE_URL = f"https://github.com/{REPO}/issues/{ISSUE_NUMBER}"
QUESTION_BODY = "Which DB should the queue use?\n\n<!-- super-bee:needs-input -->"
ANSWER_BODY = "Use Postgres"
DISCUSSION_BODY = "The callback fails only in production."
BASE_SHA = "0123456789abcdef0123456789abcdef01234567"
REPOSITORY_ENV_NAMES = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CEILING_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_NAMESPACE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
    "GIT_WORK_TREE",
)


def write_document(path: Path, text: str) -> None:
    """Materialize a document as the real agent backend would."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class FakeGitHub:
    """A GitHub double for one issue, recording label and comment effects."""

    def __init__(self) -> None:
        self.repo = REPO
        self.issue = Issue(
            number=ISSUE_NUMBER,
            title=ISSUE_TITLE,
            body="Sessions are dropped when the OAuth provider redirects back.",
            url=ISSUE_URL,
            state="OPEN",
            labels=("agent:ready",),
            comments=(
                Comment(
                    author="bob",
                    body=DISCUSSION_BODY,
                    url=f"{ISSUE_URL}#issuecomment-0",
                    created_at="2026-10-31T00:00:00Z",
                ),
                Comment(
                    author="super-bee",
                    body=QUESTION_BODY,
                    url=f"{ISSUE_URL}#issuecomment-1",
                    created_at="2026-11-01T00:00:00Z",
                ),
                Comment(
                    author="alice",
                    body=ANSWER_BODY,
                    url=f"{ISSUE_URL}#issuecomment-2",
                    created_at="2026-11-02T00:00:00Z",
                ),
            ),
        )
        self.claimed: list[int] = []
        self.released: list[tuple[int, bool]] = []
        self.reviewed: list[int] = []
        self.needs_input: list[int] = []
        self.failed: list[int] = []
        self.issue_comments: list[Comment] = []
        self.pr_comments: list[str] = []
        self.pr_comment_attempts = 0
        self.pr_bodies: list[str] = []
        self.created_prs: list[dict[str, object]] = []
        self.pr_url: str | None = None
        self.recent_pulls: list[PullRequestSummary] = []
        self.recent_pull_labels: dict[int, tuple[str, ...]] = {}
        self.fail_pr_comment = False
        self.fail_pr_markers: set[str] = set()
        self.pr_comment_failures = 0
        self.fail_issue_comment = False
        self.fail_mark_failed = False
        self.fail_mark_needs_input = False

    def view_issue(self, number: int) -> Issue:
        if number != self.issue.number:
            raise AssertionError(f"unexpected issue number {number}")
        return self.issue

    def claim(self, number: int, labels: LabelSet) -> None:
        self.claimed.append(number)

    def release(self, number: int, labels: LabelSet, *, requeue: bool) -> None:
        self.released.append((number, requeue))

    def mark_review(self, number: int, labels: LabelSet) -> None:
        self.reviewed.append(number)

    def mark_needs_input(self, number: int, labels: LabelSet) -> None:
        if self.fail_mark_needs_input:
            raise GitHubError("needs-input label update failed")
        self.needs_input.append(number)

    def mark_failed(self, number: int, labels: LabelSet) -> None:
        if self.fail_mark_failed:
            raise GitHubError("failed label update failed")
        self.failed.append(number)

    def upsert_issue_comment(self, number: int, body: str, marker: str) -> str:
        if self.fail_issue_comment:
            raise GitHubError("issue comment failed")
        url = f"{ISSUE_URL}#issuecomment-fake-{len(self.issue_comments) + 1}"
        self.issue_comments.append(
            Comment(
                author="super-bee",
                body=body,
                url=url,
                created_at="2026-11-03T00:00:00Z",
            )
        )
        return url

    def upsert_pr_comment(self, pr_url: str, body: str, marker: str) -> str:
        self.pr_comment_attempts += 1
        if (
            self.fail_pr_comment
            or self.pr_comment_failures
            or marker in self.fail_pr_markers
        ):
            if self.pr_comment_failures:
                self.pr_comment_failures -= 1
            raise GitHubError("pull request comment failed")
        for index in range(len(self.pr_comments) - 1, -1, -1):
            if marker in self.pr_comments[index]:
                self.pr_comments[index] = body
                return f"{pr_url}#issuecomment-fake"
        self.pr_comments.append(body)
        return f"{pr_url}#issuecomment-fake"

    def pr_for_branch(self, branch: str) -> str | None:
        return self.pr_url

    def create_pr(self, *, title, body, branch, base, labels=()):
        self.created_prs.append(
            {"title": title, "branch": branch, "base": base, "labels": list(labels)}
        )
        self.pr_bodies.append(body)
        self.pr_url = f"https://github.com/{REPO}/pull/{len(self.created_prs) + 10}"
        return self.pr_url

    def recent_merged_pulls(self, limit, *, exclude_labels=()):
        excluded = set(exclude_labels)
        pulls = []
        for pull in self.recent_pulls:
            labels = self.recent_pull_labels.get(pull.number, ())
            if excluded.intersection(labels):
                continue
            pulls.append(pull)
            if len(pulls) == limit:
                break
        return pulls


class FakeGit:
    """A git double that records commits and pushes and materializes worktrees."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir
        self.commits: list[str] = []
        self.tracked_commits: list[str] = []
        self.file_commits: list[tuple[Path, str]] = []
        self.pushes: list[str] = []
        self.resets: list[str] = []
        self.removed: list[Path] = []
        self.heads: list[str] = []
        self.diff_bases: list[str] = []
        self.worktree_diff_bases: list[str] = []
        self.resolved_bases: list[str] = []
        self.base_shas: list[str] = []
        self.worktrees: list[WorktreeRef] = [WorktreeRef(Path(repo_dir), None)]
        self.branches: set[str] = set()
        self.remote_branches: set[str] = set()
        self._queued_heads: list[str] = []
        self.statuses: list[str] = []
        self._worktree: Worktree | None = None

    def queue_heads(self, values) -> None:
        self._queued_heads.extend(values)

    def queue_statuses(self, values) -> None:
        self.statuses.extend(values)

    def head(self, rev: str = "HEAD") -> str:
        self.heads.append(rev)
        return self._queued_heads.pop(0) if self._queued_heads else BASE_SHA

    def status_porcelain(self) -> str:
        if not self.statuses:
            return ""
        tracked = [
            line
            for line in self.statuses.pop(0).splitlines()
            if not line.startswith("??")
        ]
        return "\n".join(tracked)

    def resolve_base(self, base_branch: str) -> str:
        self.resolved_bases.append(base_branch)
        return self.base_shas.pop(0) if self.base_shas else BASE_SHA

    def show_file(self, rev: str, path: str) -> str | None:
        return None

    def add_worktree(self, path: Path, branch: str | None, base_sha: str) -> Worktree:
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True)
        self._worktree = Worktree(path=path, branch=branch, base_sha=base_sha)
        self.worktrees.append(WorktreeRef(path, branch))
        if branch is not None:
            self.branches.add(branch)
        return self._worktree

    def create_branch(self, branch: str) -> None:
        self.branches.add(branch)
        if self._worktree is not None:
            self._worktree = Worktree(
                path=self._worktree.path,
                branch=branch,
                base_sha=self._worktree.base_sha,
            )

    def branch_name_valid(self, branch: str) -> bool:
        if not branch or ".." in branch:
            return False
        return not any(char in branch for char in " \t~^:")

    def remove_worktree(self, path: Path) -> None:
        path = Path(path)
        self.removed.append(path)
        self.worktrees = [entry for entry in self.worktrees if entry.path != path]
        if self._worktree is not None and self._worktree.path == path:
            self._worktree = None
        shutil.rmtree(path, ignore_errors=True)

    def prune(self) -> None:
        pass

    def list_worktrees(self):
        return list(self.worktrees)

    def branch_exists(self, branch: str) -> bool:
        return branch in self.branches

    def remote_branch_exists(self, branch: str) -> bool:
        return branch in self.remote_branches

    def delete_branch(self, branch: str) -> None:
        self.branches.discard(branch)

    def reset_soft(self, sha: str) -> None:
        self.resets.append(sha)

    def commit_all(
        self,
        message: str,
        *,
        author_name: str | None = None,
        author_email: str | None = None,
    ) -> str | None:
        self.commits.append(message)
        return f"commit-{len(self.commits)}"

    def commit_tracked(
        self,
        message: str,
        *,
        author_name: str | None = None,
        author_email: str | None = None,
    ) -> str | None:
        self.tracked_commits.append(message)
        return f"tracked-commit-{len(self.tracked_commits)}"

    def commit_file(
        self,
        path: Path,
        message: str,
        *,
        author_name: str | None = None,
        author_email: str | None = None,
    ) -> str | None:
        self.file_commits.append((Path(path), message))
        self.commits.append(message)
        return f"commit-{len(self.commits)}"

    def diff(self, base_sha: str) -> str:
        self.diff_bases.append(base_sha)
        return "diff --git a/a.txt b/a.txt\n"

    def worktree_diff(self, base_sha: str) -> str:
        self.worktree_diff_bases.append(base_sha)
        return "diff --git a/a.txt b/a.txt\n"

    def push(self, branch: str) -> None:
        self.pushes.append(branch)


class FakeAgents:
    """An AgentBackend double with a deterministic, blocking brainstorm."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.brainstorm_result = BrainstormResult(
            summary="Sessions are dropped because the redirect state is lost.",
            approach="Persist the OAuth state in Postgres and validate it on return.",
            decisions=[
                Decision(
                    topic="Database",
                    chosen="Postgres",
                    rationale="The queue store already runs Postgres.",
                    alternatives=["SQLite"],
                    made_without_user_input=True,
                )
            ],
            open_questions=[
                Question(
                    question="Which DB should the queue use?",
                    context="The queue needs a durable store.",
                    options=["Postgres", "SQLite"],
                    recommendation=None,
                    has_clear_best_candidate=False,
                )
            ],
        )
        self.design_document = (
            "# Design\n\nPersist OAuth state in Postgres and validate the callback.\n"
        )
        self.plan_document = (
            "# Plan\n\n1. Add the state table.\n2. Verify the callback.\n"
        )
        self.design_writes_file = True
        self.plan_writes_file = True
        self.design_calls: list[tuple[Any, ...]] = []
        self.plan_calls: list[tuple[Any, ...]] = []
        self.design_paths: list[Path] = []
        self.plan_paths: list[Path] = []
        self.builder_check_result = BuilderCheckResult()
        self.builder_check_calls: list[tuple[Any, ...]] = []
        self.builder_check_error: Exception | None = None
        self.implemented: list[tuple[Any, ...]] = []
        self.implementation_report = ImplementationReport(
            tasks=[
                TaskEvidence(
                    title="Add the state table",
                    status="done",
                    commands=[CommandEvidence(command="pytest -q", returncode=0)],
                    files=["app/oauth.py"],
                    notes="Added the table and verified the callback.",
                )
            ],
            summary="Implemented the plan.",
        )
        self.implement_calls: list[dict[str, Any]] = []
        self.implement_error: Exception | None = None
        self.reviews: list[tuple[Any, ...]] = []
        self.review_error: Exception | None = None
        self.review_result = ReviewResult(
            verdict="approve", summary="The change is sound.", findings=[]
        )
        self.name_result = NameResult(
            branch="fix/oauth-redirect-callback", rationale="Repo style."
        )
        self.name_calls: list[tuple[str, str]] = []
        self.publish_tools: list[object] = []
        self.publish_message = "opened the pull request"
        self.publish_opens_pr = True

    def name(self, ctx, previous="", reason=""):
        self.calls.append(("name", ctx))
        self.name_calls.append((previous, reason))
        return self.name_result

    def publish(self, ctx, tools, *, branch, base):
        self.calls.append(("publish", ctx))
        self.publish_tools = list(tools)
        if self.publish_opens_pr:
            for tool in tools:
                if getattr(tool, "name", "") == "open_pull_request":
                    tool.invoke(
                        {"title": "fix: oauth callback", "body": "## Summary\n\n- x"}
                    )
        return self.publish_message

    def brainstorm(self, ctx: AgentContext) -> BrainstormResult:
        self.calls.append(("brainstorm", ctx))
        return self.brainstorm_result

    def design(
        self,
        ctx: AgentContext,
        brainstorm: BrainstormResult,
        path: Path,
        previous_error: str = "",
    ) -> None:
        self.calls.append(("design", ctx, brainstorm))
        self.design_calls.append((ctx, brainstorm, Path(path), previous_error))
        self.design_paths.append(Path(path))
        if self.design_writes_file:
            write_document(path, self.design_document)

    def plan(
        self,
        ctx: AgentContext,
        brainstorm: BrainstormResult,
        design: str,
        path: Path,
        previous_error: str = "",
    ) -> None:
        self.calls.append(("plan", ctx, brainstorm, design))
        self.plan_calls.append((ctx, brainstorm, design, Path(path), previous_error))
        self.plan_paths.append(Path(path))
        if self.plan_writes_file:
            write_document(path, self.plan_document)

    def builder_check(
        self,
        ctx: AgentContext,
        design: str,
        path: Path,
    ) -> BuilderCheckResult:
        if self.builder_check_error is not None:
            raise self.builder_check_error
        self.calls.append(("builder_check", ctx, design))
        self.builder_check_calls.append((ctx, design, Path(path)))
        return self.builder_check_result

    def implement(
        self,
        ctx: AgentContext,
        design: str,
        plan: str,
        *,
        implement_base_sha: str,
        diff,
        findings=(),
        prior_report: ImplementationReport | None = None,
        verification_failure=None,
    ) -> ImplementationReport:
        if self.implement_error is not None:
            raise self.implement_error
        self.implemented.append((ctx, design, plan, tuple(findings)))
        self.implement_calls.append(
            {
                "ctx": ctx,
                "design": design,
                "plan": plan,
                "implement_base_sha": implement_base_sha,
                "diff": diff,
                "diff_output": diff(),
                "findings": list(findings),
                "prior_report": prior_report,
                "verification_failure": verification_failure,
            }
        )
        return self.implementation_report

    def review(
        self,
        ctx: AgentContext,
        design: str,
        plan: str,
        diff: str,
        verification_output: str,
        report: ImplementationReport | None = None,
    ) -> ReviewResult:
        if self.review_error is not None:
            raise self.review_error
        self.reviews.append((ctx, design, plan, diff, verification_output, report))
        return self.review_result


class FakeRunner:
    """A CommandRunner double whose exit codes are queued by tests."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []
        self.returncodes: list[int] = []

    def queue_returncodes(self, codes) -> None:
        self.returncodes.extend(codes)

    def run(
        self,
        argv,
        *,
        cwd=None,
        env=None,
        timeout=None,
        input=None,
        check=True,
    ) -> CommandResult:
        command = tuple(argv)
        self.calls.append(
            (
                command,
                {
                    "cwd": cwd,
                    "env": env,
                    "timeout": timeout,
                    "input": input,
                    "check": check,
                },
            )
        )
        code = self.returncodes.pop(0) if self.returncodes else 0
        result = CommandResult(
            argv=command,
            returncode=code,
            stdout="" if code else "ok",
            stderr="failed" if code else "",
        )
        if check and code != 0:
            raise CommandError(result)
        return result


@dataclass
class Fakes:
    """The fake environment handed to node tests."""

    services: Services
    github: FakeGitHub
    git: FakeGit
    agents: FakeAgents
    runner: FakeRunner
    claims: ClaimStore


@pytest.fixture(params=REPOSITORY_ENV_NAMES)
def repository_env_name(request) -> str:
    """Yield one git repository-redirection variable name per test case."""
    return cast(str, request.param)


@pytest.fixture
def config() -> ResolvedConfig:
    return ResolvedConfig(
        model="test:model",
        review_model="test:model",
        base_branch="main",
        verify_command="pytest -q",
        allowed_commands=("pytest",),
        labels=LabelSet(),
        instructions="Prefer small, tested changes.",
    )


@pytest.fixture
def fakes(tmp_path, config) -> Fakes:
    github = FakeGitHub()
    git = FakeGit(tmp_path / "repo")
    agents = FakeAgents()
    runner = FakeRunner()
    claims = ClaimStore(tmp_path / "claims")
    services = Services(
        config=config,
        github=cast(GitHub, github),
        git=cast(Git, git),
        agents=agents,
        verify=VerifyCommand(
            command="pytest -q", argv=("pytest", "-q"), source="config"
        ),
        worktree_root=tmp_path / "worktrees",
        claim_store=claims,
        runner=runner,
    )
    return Fakes(
        services=services,
        github=github,
        git=git,
        agents=agents,
        runner=runner,
        claims=claims,
    )


@pytest.fixture
def state(fakes: Fakes) -> GraphState:
    """A planned, settled state for issue 7.

    The worktree and both documents exist, so execution and publication tests
    can run the later nodes without replaying planning.
    """
    worktree = fakes.services.worktree_root / f"issue-{ISSUE_NUMBER}-{ISSUE_SLUG}"
    specs = worktree / "docs" / "superpowers" / "specs"
    plans = worktree / "docs" / "superpowers" / "plans"
    specs.mkdir(parents=True)
    plans.mkdir(parents=True)
    day = datetime.now(UTC).date().isoformat()
    design_path = specs / f"{day}-{ISSUE_SLUG}-design.md"
    plan_path = plans / f"{day}-{ISSUE_SLUG}-plan.md"
    design_path.write_text(fakes.agents.design_document, encoding="utf-8")
    plan_path.write_text(fakes.agents.plan_document, encoding="utf-8")

    settled = fakes.agents.brainstorm_result.model_copy(update={"open_questions": []})
    planned = initial_state(ISSUE_URL, REPO, "queue")
    planned.update(
        {
            "repo_url": f"https://github.com/{REPO}.git",
            "issue": {
                "number": ISSUE_NUMBER,
                "title": ISSUE_TITLE,
                "body": fakes.github.issue.body,
                "url": ISSUE_URL,
                "state": "OPEN",
                "labels": ["agent:ready"],
                "comments": [
                    {
                        "author": comment.author,
                        "body": comment.body,
                        "url": comment.url,
                        "created_at": comment.created_at,
                    }
                    for comment in fakes.github.issue.comments
                ],
            },
            "human_answers": [
                {
                    "author": "alice",
                    "body": ANSWER_BODY,
                    "url": f"{ISSUE_URL}#issuecomment-2",
                    "created_at": "2026-11-02T00:00:00Z",
                }
            ],
            "previous_questions": "Which DB should the queue use?",
            "branch": f"agent/issue-{ISSUE_NUMBER}-{ISSUE_SLUG}",
            "worktree_path": str(worktree),
            "worktree_base_sha": BASE_SHA,
            "design_path": str(design_path),
            "plan_path": str(plan_path),
            "brainstorm": settled.model_dump(),
            "test_evidence": {
                "command": "pytest -q",
                "returncode": 0,
                "output": "1 passed",
            },
            "verified_head": BASE_SHA,
            "review": fakes.agents.review_result.model_dump(),
            "decisions": [decision.model_dump() for decision in settled.decisions],
            "open_questions": [],
        }
    )
    return planned
