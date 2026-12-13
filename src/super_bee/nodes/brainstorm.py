# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Brainstorm the issue into decisions and open questions."""

from __future__ import annotations

from typing import Any

from super_bee.nodes._common import agent_context, settled_decision
from super_bee.services import Services
from super_bee.state import GraphState


def brainstorm_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Run the brainstorm agent and record its structured result.

    A question marked as having a clear best candidate is not a reason to stop;
    it is a decision the agent already made. Convert it into a ``Decision`` so
    the PR decision log covers it and downstream prompts see the settled choice.
    """
    result = services.agents.brainstorm(agent_context(services, state))
    decisions = list(result.decisions)
    covered = {decision.topic.strip().casefold() for decision in decisions}
    for question in result.open_questions:
        if not question.has_clear_best_candidate:
            continue
        key = question.question.strip().casefold()
        if key in covered:
            continue
        decisions.append(settled_decision(question))
        covered.add(key)
    result = result.model_copy(update={"decisions": decisions})
    return {
        "brainstorm": result.model_dump(),
        "decisions": [decision.model_dump() for decision in decisions],
        "open_questions": [question.model_dump() for question in result.open_questions],
    }


def route_after_brainstorm(state: GraphState) -> str:
    """Continue to design unless a question genuinely needs a human."""
    if state.get("error"):
        return "failed"
    if any(
        not question.get("has_clear_best_candidate", False)
        for question in state.get("open_questions", [])
    ):
        return "request_input"
    return "design"
