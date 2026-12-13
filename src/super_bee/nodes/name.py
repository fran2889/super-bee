# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Choose the branch name the repository's own guidance calls for."""

from __future__ import annotations

import logging
from typing import Any

from super_bee.claims import ClaimError, ClaimRecord
from super_bee.errors import SuperBeeError
from super_bee.gitops import slugify
from super_bee.nodes._common import agent_context
from super_bee.services import Services
from super_bee.state import GraphState

logger = logging.getLogger("super_bee")

_ATTEMPTS = 2


def name_branch(services: Services, state: GraphState) -> dict[str, Any]:
    """Ask the naming agent for a branch, validate it, and create it.

    Only git invariants are checked: a valid ref, not the base branch, and no
    local or remote collision. Two rejections fall back to super-bee's own
    namespace and log a warning.
    """
    number = state["issue"]["number"]
    ctx = agent_context(services, state)
    previous = ""
    reason = ""

    for _ in range(_ATTEMPTS):
        result = services.agents.name(ctx, previous, reason)
        branch = result.branch.strip()
        reason = _rejection(services, branch)
        if reason is None:
            services.git.create_branch(branch)
            _record(services, state, branch)
            return {"branch": branch}
        previous = branch

    fallback = _fallback_branch(services, number, slugify(state["issue"]["title"]))
    services.git.create_branch(fallback)
    _record(services, state, fallback)
    logger.warning(
        "issue=%s naming fell back to %s after two rejections", number, fallback
    )
    return {"branch": fallback}


def _fallback_branch(services: Services, number: int, slug: str) -> str:
    """Return a free branch in super-bee's namespace, or fail clearly."""
    base = f"agent/issue-{number}-{slug}"
    for candidate in [base, *(f"{base}-{suffix}" for suffix in range(2, 10))]:
        if services.git.branch_exists(candidate):
            continue
        if services.git.remote_branch_exists(candidate):
            continue
        return candidate
    raise SuperBeeError(
        f"naming fell back to {base}, but that name and its -2 through -9 "
        "suffixes already exist locally or on origin"
    )


def _rejection(services: Services, branch: str) -> str | None:
    if not branch:
        return "the name is empty"
    if not services.git.branch_name_valid(branch):
        return "the name is not a valid git branch"
    if branch == services.config.base_branch:
        return "the name is the base branch"
    if services.git.branch_exists(branch):
        return "a local branch already exists with that name"
    if services.git.remote_branch_exists(branch):
        return "a remote branch already exists with that name"
    return None


def _record(services: Services, state: GraphState, branch: str) -> None:
    number = state["issue"]["number"]
    repo = services.github.repo
    try:
        existing = services.claim_store.read(repo, number)
    except ClaimError:
        existing = None
    services.claim_store.write(
        repo,
        ClaimRecord(
            issue=number,
            source=existing.source if existing else state["claim_source"],
            branch=branch,
            worktree=state.get("worktree_path", ""),
            pr_url=existing.pr_url if existing else "",
        ),
    )
