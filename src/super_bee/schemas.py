# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Structured results returned by the naming, brainstorming, and review agents.

The naming and review phases run as model calls with structured output, and
brainstorming returns a structured result. The builder check and the SDD
controller also return structured results. These models are the contract: graph
routing reads ``has_clear_best_candidate``, ``severity``, and ``status`` rather
than parsing prose.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Decision(BaseModel):
    """A judgment call settled during brainstorming."""

    topic: str = Field(description="The area of the design or implementation settled.")
    context: str = Field(
        default="",
        description="What the decision was about and the constraint that forced it.",
    )
    chosen: str = Field(description="The option that was chosen.")
    rationale: str = Field(description="Why this option was chosen.")
    alternatives: list[str] = Field(
        default_factory=list,
        description="Other options that were seriously considered.",
    )
    made_without_user_input: bool = Field(
        default=True,
        description=(
            "True when the agent settled this alone; False when a human answer "
            "informed it."
        ),
    )


class Question(BaseModel):
    """A question that brainstorming could not settle from the issue alone."""

    question: str = Field(description="The single question that needs an answer.")
    context: str = Field(
        description="Why the answer matters and what the agent already knows."
    )
    options: list[str] = Field(
        default_factory=list,
        description="The materially different choices a human can pick from.",
    )
    recommendation: str | None = Field(
        default=None,
        description="The option the agent would pick, if any.",
    )
    has_clear_best_candidate: bool = Field(
        description=(
            "True when one option is clearly best and the run can continue "
            "without asking; False when a human must decide."
        )
    )


class BrainstormResult(BaseModel):
    """The structured output of the brainstorming phase."""

    summary: str = Field(
        description="What the issue asks for and the constraints that shape it."
    )
    approach: str = Field(
        description="The implementation approach the design should follow."
    )
    decisions: list[Decision] = Field(
        description="Judgment calls settled during brainstorming."
    )
    open_questions: list[Question] = Field(
        description="Questions that remain genuinely unresolved."
    )


class NameResult(BaseModel):
    """The branch name a repository's conventions call for."""

    branch: str = Field(description="Branch name, in the repository's convention.")
    rationale: str = Field(description="Why this name fits the repository.")


class Finding(BaseModel):
    """One issue raised by the reviewer."""

    severity: Literal["critical", "major", "minor"] = Field(
        description=(
            "critical blocks the pull request, major must be fixed before "
            "review, minor is non-blocking."
        )
    )
    title: str = Field(description="Short label for the finding.")
    file: str | None = Field(
        default=None,
        description="Repository-relative path of the affected file, if any.",
    )
    line: int | None = Field(
        default=None,
        description="One-based line number in file, if any.",
    )
    detail: str = Field(description="What is wrong and why it matters.")
    suggested_fix: str | None = Field(
        default=None,
        description="A concrete fix, if one is obvious.",
    )


class ReviewResult(BaseModel):
    """The structured output of the review phase."""

    verdict: Literal["approve", "changes_requested"] = Field(
        description=(
            "approve when no critical or major finding remains; "
            "changes_requested otherwise."
        )
    )
    summary: str = Field(description="Overall assessment of the change.")
    findings: list[Finding] = Field(
        description="Every issue found, including non-blocking minors."
    )
    declined_to_judge: list[str] = Field(
        default_factory=list,
        description=(
            "Questions outside the change's spec that the reviewer declined to "
            "judge; a human decides them."
        ),
    )


class BuilderAnswer(BaseModel):
    """A question the design left open that the document actually answers."""

    question: str = Field(
        description="A question the design leaves open that the document answers."
    )
    answer: str = Field(description="The answer the checker took from the design.")
    location: str | None = Field(
        default=None,
        description="Where in the design the answer appears, if known.",
    )


class BuilderCheckResult(BaseModel):
    """The three piles a fresh-context builder check sorts questions into."""

    answered: list[BuilderAnswer] = Field(
        default_factory=list,
        description="Questions the document already answers, with the answer to add.",
    )
    minor_decisions: list[Decision] = Field(
        default_factory=list,
        description="Calls a sensible builder can settle without asking.",
    )
    blocking_questions: list[Question] = Field(
        default_factory=list,
        description="Questions a human must decide before implementation.",
    )


class CommandEvidence(BaseModel):
    """One command run while implementing a task."""

    command: str = Field(description="The command that was run.")
    returncode: int = Field(description="The command's exit code.")
    output_tail: str = Field(
        default="",
        description="The tail of the command's output, for the record.",
    )


class TaskEvidence(BaseModel):
    """What the controller reports about one plan task."""

    title: str = Field(description="The plan task this evidence covers.")
    status: Literal["done", "blocked"] = Field(
        description=(
            "done when the task is complete and verified; blocked when it "
            "needs a human."
        )
    )
    commands: list[CommandEvidence] = Field(
        default_factory=list,
        description="Commands run for the task, in order.",
    )
    files: list[str] = Field(
        default_factory=list,
        description="Repository-relative paths the task changed.",
    )
    notes: str = Field(
        default="",
        description="Anything the reviewer or a later reader needs to know.",
    )
    reason: str = Field(
        default="",
        description="Why the task is blocked; empty when the task is done.",
    )


class TaskReviewResult(BaseModel):
    """The structured output of a per-task reviewer subagent."""

    spec_compliance: Literal["pass", "fail"] = Field(
        description="pass when the task does what its brief asked; fail otherwise."
    )
    quality: Literal["approve", "changes_requested"] = Field(
        description=(
            "approve when no critical or major finding remains; "
            "changes_requested otherwise."
        )
    )
    summary: str = Field(description="Overall assessment of the task.")
    findings: list[Finding] = Field(
        default_factory=list,
        description="Every issue found, including non-blocking minors.",
    )
    declined_to_judge: list[str] = Field(
        default_factory=list,
        description=(
            "Questions outside the task's spec that the reviewer declined to "
            "judge; a human decides them."
        ),
    )


class ImplementationReport(BaseModel):
    """The SDD controller's account of the implementation it drove."""

    mode: Literal["plan", "fix"] = Field(
        default="plan",
        description="plan for the initial pass; fix for review-driven fix rounds.",
    )
    tasks: list[TaskEvidence] = Field(
        default_factory=list,
        description="Per-task evidence gathered by the controller.",
    )
    rulings: list[Decision] = Field(
        default_factory=list,
        description="Judgment calls the controller settled while implementing.",
    )
    deferred_minors: list[Finding] = Field(
        default_factory=list,
        description="Non-blocking findings left for later.",
    )
    summary: str = Field(default="", description="What was implemented.")
    unfinished: str = Field(
        default="",
        description="Work left undone or still blocked, if any.",
    )
