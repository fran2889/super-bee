"""Implement the planned change, or address blocking review findings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from coder_bee.nodes._common import (
    agent_context,
    blocking_findings,
    commit_phase,
    review_from_state,
)
from coder_bee.services import Services
from coder_bee.state import GraphState


def implement_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Run the implementation agent and commit exactly one graph-owned change."""
    number = state["issue"]["number"]
    findings = blocking_findings(review_from_state(state))
    expected_head = services.git.head()
    services.agents.implement(
        agent_context(services, state),
        Path(state["design_path"]).read_text(encoding="utf-8"),
        Path(state["plan_path"]).read_text(encoding="utf-8"),
        findings,
    )
    if findings:
        message = f"fix: address review findings for issue #{number}"
    else:
        message = f"feat: implement issue #{number}"
    commit_phase(services, expected_head, message)
    return {}
