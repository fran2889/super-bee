# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Claim the issue and record why it is in progress."""

from __future__ import annotations

from typing import Any

from super_bee.claims import ClaimError, ClaimRecord
from super_bee.services import Services
from super_bee.state import GraphState


def claim_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Label the issue in progress and keep any existing run record.

    The branch, worktree, and PR URL survive a re-run so a published issue can
    be recognised without a deterministic branch name.
    """
    number = state["issue"]["number"]
    repo = services.github.repo
    try:
        existing = services.claim_store.read(repo, number)
    except ClaimError:
        existing = None
    services.github.claim(number, services.config.labels)
    services.claim_store.write(
        repo,
        ClaimRecord(
            issue=number,
            source=state["claim_source"],
            branch=existing.branch if existing else "",
            worktree=existing.worktree if existing else "",
            pr_url=existing.pr_url if existing else "",
        ),
    )
    return {}
