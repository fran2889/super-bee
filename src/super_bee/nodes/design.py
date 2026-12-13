# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Have the design agent write its skill-owned document, then commit it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from super_bee.agents import AgentError
from super_bee.nodes._common import agent_context, brainstorm_from_state, document_path
from super_bee.services import Services
from super_bee.state import GraphState

_ATTEMPTS = 2


def write_design(services: Services, state: GraphState) -> dict[str, Any]:
    """Have the design agent write the document, then commit exactly that file."""
    path = document_path(state, "design")
    ctx = agent_context(services, state)
    brainstorm = brainstorm_from_state(state)
    error = ""

    for _ in range(_ATTEMPTS):
        path.unlink(missing_ok=True)
        services.agents.design(ctx, brainstorm, path, error)
        if _written(path):
            break
        error = "the design file is missing or empty; write it to the exact path"
    else:
        raise AgentError("design: the agent did not write the design document")

    number = state["issue"]["number"]
    services.git.commit_file(
        path,
        f"docs: add design for issue #{number}",
        author_name=services.config.git_name,
        author_email=services.config.git_email,
    )
    return {"design_path": str(path)}


def _written(path: Path) -> bool:
    """Return whether the agent left a non-empty document at ``path``."""
    return path.is_file() and bool(path.read_text(encoding="utf-8").strip())
