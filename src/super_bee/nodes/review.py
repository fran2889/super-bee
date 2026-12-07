# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Review the committed change with a fresh-context model call."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from super_bee.nodes._common import (
    agent_context,
    blocking_findings,
    finding_error_line,
    minor_findings,
    review_from_state,
)
from super_bee.schemas import Finding, ImplementationReport
from super_bee.services import Services
from super_bee.state import GraphState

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
        report=_implementation_report(state),
    )
    blocking = blocking_findings(result)
    if blocking:
        review_round += 1

    update: dict[str, Any] = {
        "review": result.model_dump(),
        "review_round": review_round,
        "error": None,
    }
    limit = services.config.max_review_rounds
    if blocking and review_round > limit:
        update["error"] = _exhausted_error(blocking, review_round, limit)
    return update


def route_after_review(state: GraphState, max_review_rounds: int = 2) -> str:
    """Publish a clean or minor-only review; otherwise run or exhaust rounds."""
    if state.get("error"):
        return "failed"
    if not blocking_findings(review_from_state(state)):
        return "publish"
    if state.get("review_round", 0) > max_review_rounds:
        return "failed"
    return "implement"


def _exhausted_error(findings: Sequence[Finding], review_round: int, limit: int) -> str:
    details = "\n".join(f"- {finding_error_line(finding)}" for finding in findings)
    return (
        f"review: blocking findings remain after {limit} fix round(s) "
        f"(max_review_rounds={limit}); final blocking findings:\n{details}"
    )


def _implementation_report(state: GraphState) -> ImplementationReport | None:
    """Revalidate the implementation report carried in ``state``, if any."""
    report = state.get("implementation_report")
    return ImplementationReport.model_validate(report) if report else None
