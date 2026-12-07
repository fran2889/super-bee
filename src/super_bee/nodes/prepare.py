# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Create the issue worktree the agents read and write."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from super_bee.claims import ClaimError, ClaimRecord
from super_bee.gitops import slugify
from super_bee.services import Services
from super_bee.state import GraphState


def prepare_worktree(services: Services, state: GraphState) -> dict[str, Any]:
    """Reuse a published PR, or start a detached worktree from the base commit.

    A sidecar with an open PR skips implementation. Anything else is a leftover
    from an earlier run: it is removed and recreated, so a crash restarts clean.
    """
    issue = state["issue"]
    number = issue["number"]
    repo = services.github.repo
    record = _record(services, repo, number)

    if record is not None and record.branch:
        pr_url = services.github.pr_for_branch(record.branch)
        if pr_url is not None:
            return {"branch": record.branch, "existing_pr_url": pr_url}

    _remove_recorded(services, record)
    _remove_issue_worktrees(services, number)
    services.git.prune()

    base_sha = services.git.resolve_base(services.config.base_branch)
    path = Path(services.worktree_root) / f"issue-{number}-{slugify(issue['title'])}"
    worktree = services.git.add_worktree(path, None, base_sha)
    return {
        "branch": "",
        "worktree_path": str(worktree.path),
        "worktree_base_sha": worktree.base_sha,
        "existing_pr_url": None,
    }


def _record(services: Services, repo: str, number: int) -> ClaimRecord | None:
    try:
        return services.claim_store.read(repo, number)
    except ClaimError:
        return None


def _remove_recorded(services: Services, record: ClaimRecord | None) -> None:
    if record is None:
        return
    if record.worktree:
        target = Path(record.worktree).resolve()
        for worktree in services.git.list_worktrees():
            if worktree.path.resolve() == services.git.repo_dir.resolve():
                continue
            if worktree.path.resolve() == target:
                services.git.remove_worktree(worktree.path)
                break
    if record.branch:
        services.git.delete_branch(record.branch)


def _remove_issue_worktrees(services: Services, number: int) -> None:
    prefix = f"issue-{number}-"
    for worktree in services.git.list_worktrees():
        if worktree.path.resolve() == services.git.repo_dir.resolve():
            continue
        if worktree.path.name.startswith(prefix):
            services.git.remove_worktree(worktree.path)


def route_after_prepare(state: GraphState) -> Literal["publish", "name", "failed"]:
    """Skip implementation when a published PR is still open; otherwise name it."""
    if state.get("error"):
        return "failed"
    if state.get("existing_pr_url"):
        return "publish"
    return "name"
