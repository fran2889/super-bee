# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""The checkpointed state threaded through the workflow graph.

LangGraph merges node return values into this mapping. Only ``issue_url``,
``repo``, and ``claim_source`` are known before the graph starts; every later
field is filled by the node that produces it. :func:`initial_state` supplies
the values the graph expects to exist from the first superstep.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from super_bee.claims import ClaimSource

Outcome = Literal["pr", "needs_input", "failed", "partial"]


class TestEvidence(TypedDict):
    """The verification run captured by the verify node."""

    command: str
    returncode: int
    output: str


class GraphState(TypedDict, total=False):
    """Everything one issue's run carries between nodes."""

    issue_url: str
    repo: str
    repo_url: str
    issue: dict[str, Any]
    human_answers: list[dict[str, Any]]
    previous_questions: str
    branch: str
    worktree_path: str
    worktree_base_sha: str
    design_path: str
    plan_path: str
    brainstorm: dict[str, Any]
    builder_check: dict[str, Any]
    implementation_report: dict[str, Any]
    test_evidence: TestEvidence
    verified_head: str
    review: dict[str, Any]
    review_round: int
    verify_failures: int
    existing_pr_url: str | None
    thread_id: str
    decisions: list[dict[str, Any]]
    open_questions: list[dict[str, Any]]
    pr_url: str | None
    comment_url: str | None
    outcome: Outcome | None
    error: str | None
    claim_source: ClaimSource


def initial_state(
    issue_url: str,
    repo: str,
    claim_source: ClaimSource,
    thread_id: str = "",
) -> GraphState:
    """Build the state a graph run starts from."""
    return {
        "issue_url": issue_url,
        "repo": repo,
        "claim_source": claim_source,
        "review_round": 0,
        "verify_failures": 0,
        "existing_pr_url": None,
        "thread_id": thread_id,
        "decisions": [],
        "open_questions": [],
        "builder_check": {},
        "implementation_report": {},
        "verified_head": "",
        "pr_url": None,
        "comment_url": None,
        "outcome": None,
        "error": None,
    }
