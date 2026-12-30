# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Conversions and small helpers shared by the workflow nodes."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from super_bee.agents import AgentContext
from super_bee.claims import ClaimError, ClaimRecord
from super_bee.github import Comment, Issue
from super_bee.gitops import slugify
from super_bee.recovery import cleanup_issue
from super_bee.schemas import (
    BrainstormResult,
    Decision,
    Finding,
    Question,
    ReviewResult,
)
from super_bee.services import Services
from super_bee.state import GraphState

DESIGN_DIRECTORY = Path("docs/superpowers/specs")
PLAN_DIRECTORY = Path("docs/superpowers/plans")

BLOCKING_SEVERITIES = frozenset({"critical", "major"})


def issue_from_state(state: GraphState) -> Issue:
    """Rebuild the issue record carried in ``state``.

    The checkpointed payload keeps every comment, including the agent's own marker
    questions; the prompt builder filters those out. Human answers are also tracked
    separately in ``human_answers``.
    """
    data = state["issue"]
    return Issue(
        number=data["number"],
        title=data["title"],
        body=data["body"],
        url=data["url"],
        state=data["state"],
        labels=tuple(data["labels"]),
        comments=tuple(comment_from_state(item) for item in data.get("comments", ())),
    )


def comment_from_state(data: dict[str, Any]) -> Comment:
    """Rebuild a :class:`Comment` from its checkpointed dictionary form."""
    return Comment(
        author=data["author"],
        body=data["body"],
        url=data["url"],
        created_at=data["created_at"],
    )


def agent_context(services: Services, state: GraphState) -> AgentContext:
    """Build the per-run context every agent phase receives."""
    return AgentContext(
        issue=issue_from_state(state),
        human_answers=tuple(
            comment_from_state(answer) for answer in state.get("human_answers", [])
        ),
        previous_questions=state.get("previous_questions", ""),
        instructions=services.config.instructions,
        worktree=Path(state["worktree_path"]),
    )


def brainstorm_from_state(state: GraphState) -> BrainstormResult:
    """Revalidate the brainstorm model dumped into ``state``."""
    return BrainstormResult.model_validate(state["brainstorm"])


def document_path(state: GraphState, kind: str) -> Path:
    """Return the worktree path for a ``design`` or ``plan`` document."""
    directory = DESIGN_DIRECTORY if kind == "design" else PLAN_DIRECTORY
    slug = slugify(state["issue"]["title"])
    return (
        Path(state["worktree_path"])
        / directory
        / f"{datetime.now(UTC).date().isoformat()}-{slug}-{kind}.md"
    )


def write_document(path: Path, text: str) -> None:
    """Write an agent-produced Markdown document with one trailing newline."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.rstrip() + "\n", encoding="utf-8")


def review_from_state(state: GraphState) -> ReviewResult | None:
    """Revalidate the review result carried in ``state``, if any."""
    review = state.get("review")
    return ReviewResult.model_validate(review) if review else None


def blocking_findings(review: ReviewResult | dict[str, Any] | None) -> list[Finding]:
    """Return the critical and major findings in ``review``."""
    if review is None:
        return []
    if not isinstance(review, ReviewResult):
        review = ReviewResult.model_validate(review)
    return [
        finding
        for finding in review.findings
        if finding.severity in BLOCKING_SEVERITIES
    ]


def minor_findings(review: ReviewResult | dict[str, Any] | None) -> list[Finding]:
    """Return the non-blocking findings in ``review``."""
    if review is None:
        return []
    if not isinstance(review, ReviewResult):
        review = ReviewResult.model_validate(review)
    return [finding for finding in review.findings if finding.severity == "minor"]


def settled_choice(question: Question) -> str:
    """Return the option a clear-best question settles on."""
    return question.recommendation or (
        question.options[0] if question.options else "none"
    )


def settled_decision(question: Question) -> Decision:
    """Convert a clear-best question into an agent-made decision."""
    chosen = settled_choice(question)
    alternatives = [option for option in question.options if option != chosen]
    rationale = question.context.strip() or (
        "The remaining options did not change what gets built."
    )
    return Decision(
        topic=question.question,
        context=question.context.strip(),
        chosen=chosen,
        rationale=rationale,
        alternatives=alternatives,
        made_without_user_input=True,
    )


def finding_error_line(finding: Finding) -> str:
    """Format one blocking finding for a failure message."""
    location = finding.file or ""
    if location and finding.line is not None:
        location = f"{location}:{finding.line}"
    prefix = f" ({location})" if location else ""
    return f"[{finding.severity}] {finding.title}{prefix}: {finding.detail.strip()}"


def commit_phase(services: Services, expected_head: str, message: str) -> None:
    """Commit the worktree after discarding any commits the agent made."""
    if services.git.head() != expected_head:
        services.git.reset_soft(expected_head)
    services.git.commit_all(message, **_commit_identity(services))


def _commit_identity(services: Services) -> dict[str, str | None]:
    return {
        "author_name": services.config.git_name,
        "author_email": services.config.git_email,
    }


def cleanup_worktree(services: Services, state: GraphState) -> None:
    """Remove the issue's local worktree and branch, never requeueing it."""
    number = state["issue"]["number"]
    repo = services.github.repo
    try:
        claim = services.claim_store.read(repo, number)
    except ClaimError:
        claim = None

    if claim is None:
        claim = ClaimRecord(
            issue=number,
            source=state["claim_source"],
            branch=state.get("branch", ""),
            worktree=state.get("worktree_path", ""),
        )
    else:
        claim = replace(
            claim,
            branch=claim.branch or state.get("branch", ""),
            worktree=claim.worktree or state.get("worktree_path", ""),
        )

    try:
        cleanup_issue(
            services.github,
            services.git,
            services.config.labels,
            number,
            claim,
            requeue=False,
        )
    finally:
        if not claim.pr_url:
            services.claim_store.remove(repo, number)
