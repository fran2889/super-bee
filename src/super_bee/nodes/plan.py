# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Have the plan agent write its skill-owned document, then commit it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from super_bee.agents import AgentError
from super_bee.nodes._common import agent_context, brainstorm_from_state, document_path
from super_bee.services import Services
from super_bee.state import GraphState

_ATTEMPTS = 2


def write_plan(services: Services, state: GraphState) -> dict[str, Any]:
    """Have the plan agent write the document from the committed design."""
    design = Path(state["design_path"]).read_text(encoding="utf-8")
    path = document_path(state, "plan")
    ctx = agent_context(services, state)
    brainstorm = brainstorm_from_state(state)
    error = ""

    for _ in range(_ATTEMPTS):
        path.unlink(missing_ok=True)
        services.agents.plan(ctx, brainstorm, design, path, error)
        if _written(path):
            break
        error = "the plan file is missing or empty; write it to the exact path"
    else:
        raise AgentError("plan: the agent did not write the plan document")

    number = state["issue"]["number"]
    services.git.commit_file(
        path,
        f"docs: add plan for issue #{number}",
        author_name=services.config.git_name,
        author_email=services.config.git_email,
    )
    return {"plan_path": str(path)}


def _written(path: Path) -> bool:
    """Return whether the agent left a non-empty document at ``path``."""
    return path.is_file() and bool(path.read_text(encoding="utf-8").strip())
