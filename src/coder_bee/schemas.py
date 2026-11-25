"""Structured results returned by the naming, brainstorming, and review agents.

The naming and review phases run as model calls with structured output, and
brainstorming returns a structured result. These models are the contract: graph
routing reads ``has_clear_best_candidate`` and ``severity`` rather than parsing
prose.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Decision(BaseModel):
    """A judgment call settled during brainstorming."""

    topic: str = Field(description="The area of the design or implementation settled.")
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
