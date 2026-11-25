"""Write the implementation plan into the issue worktree."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from coder_bee.nodes._common import (
    agent_context,
    brainstorm_from_state,
    document_path,
    write_document,
)
from coder_bee.services import Services
from coder_bee.state import GraphState


def write_plan(services: Services, state: GraphState) -> dict[str, Any]:
    """Generate the plan from the committed design, write it, and commit it."""
    design = Path(state["design_path"]).read_text(encoding="utf-8")
    document = services.agents.plan(
        agent_context(services, state), brainstorm_from_state(state), design
    )
    path = document_path(state, "plan")
    write_document(path, document)
    number = state["issue"]["number"]
    services.git.commit_all(
        f"docs: add plan for issue #{number}",
        author_name=services.config.git_name,
        author_email=services.config.git_email,
    )
    return {"plan_path": str(path)}
