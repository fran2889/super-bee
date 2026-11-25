"""Claim the issue and record why it is in progress."""

from __future__ import annotations

from typing import Any

from coder_bee.claims import ClaimRecord
from coder_bee.services import Services
from coder_bee.state import GraphState


def claim_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Label the issue in progress and write its claim sidecar.

    The sidecar is written before the worktree exists, so it carries an empty
    branch and worktree; recovery finds the real ones through git.
    """
    number = state["issue"]["number"]
    services.github.claim(number, services.config.labels)
    services.claim_store.write(
        services.github.repo,
        ClaimRecord(issue=number, source=state["claim_source"], branch="", worktree=""),
    )
    return {}
