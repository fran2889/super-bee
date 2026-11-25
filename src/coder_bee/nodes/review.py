"""Review the committed change with a fresh-context model call."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from coder_bee.nodes._common import (
    agent_context,
    blocking_findings,
    minor_findings,
    review_from_state,
)
from coder_bee.services import Services
from coder_bee.state import GraphState

__all__ = [
    "blocking_findings",
    "minor_findings",
    "review_issue",
    "route_after_review",
]


def review_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Ask the reviewer to judge the diff against the design and plan.

    The review round advances only when a blocking finding requires another
    implementation pass, so a minor-only review stays on the publication path.
    """
    review_round = state.get("review_round", 0)
    evidence = state["test_evidence"]
    result = services.agents.review(
        agent_context(services, state),
        Path(state["design_path"]).read_text(encoding="utf-8"),
        Path(state["plan_path"]).read_text(encoding="utf-8"),
        services.git.diff(state["worktree_base_sha"]),
        evidence["output"],
    )
    if blocking_findings(result):
        review_round += 1
    return {"review": result.model_dump(), "review_round": review_round}


def route_after_review(state: GraphState, max_review_rounds: int = 2) -> str:
    """Publish a clean or minor-only review; otherwise run or exhaust rounds."""
    if state.get("error"):
        return "failed"
    if not blocking_findings(review_from_state(state)):
        return "publish"
    if state.get("review_round", 0) >= max_review_rounds:
        return "failed"
    return "implement"
