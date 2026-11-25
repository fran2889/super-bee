"""Write the design document into the issue worktree."""

from __future__ import annotations

from typing import Any

from coder_bee.nodes._common import (
    agent_context,
    brainstorm_from_state,
    document_path,
    write_document,
)
from coder_bee.services import Services
from coder_bee.state import GraphState


def write_design(services: Services, state: GraphState) -> dict[str, Any]:
    """Generate the design document, write it, and commit it."""
    document = services.agents.design(
        agent_context(services, state), brainstorm_from_state(state)
    )
    path = document_path(state, "design")
    write_document(path, document)
    number = state["issue"]["number"]
    services.git.commit_all(
        f"docs: add design for issue #{number}",
        author_name=services.config.git_name,
        author_email=services.config.git_email,
    )
    return {"design_path": str(path)}
