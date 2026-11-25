"""Brainstorm the issue into decisions and open questions."""

from __future__ import annotations

from typing import Any

from coder_bee.nodes._common import agent_context
from coder_bee.services import Services
from coder_bee.state import GraphState


def brainstorm_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Run the brainstorm agent and record its structured result."""
    result = services.agents.brainstorm(agent_context(services, state))
    return {
        "brainstorm": result.model_dump(),
        "decisions": [decision.model_dump() for decision in result.decisions],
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
