"""Create the issue worktree the agents read and write."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from coder_bee.gitops import slugify
from coder_bee.services import Services
from coder_bee.state import GraphState


def prepare_worktree(services: Services, state: GraphState) -> dict[str, Any]:
    """Create a fresh worktree, or reuse the branch of an existing open PR.

    Local branches and registered worktrees from an earlier run are leftovers:
    when no PR exists they are removed and recreated from the current
    ``origin/<base_branch>``. When a PR does exist, re-implementing would be
    wrong, so the run skips straight to publication.
    """
    issue = state["issue"]
    number = issue["number"]
    slug = slugify(issue["title"])
    branch = f"agent/issue-{number}-{slug}"
    prefix = f"agent/issue-{number}-"
    candidates = _candidate_branches(services, branch, prefix)

    existing_pr_url = None
    existing_branch = branch
    for candidate in candidates:
        pr_url = services.github.pr_for_branch(candidate)
        if pr_url is not None:
            existing_pr_url = pr_url
            existing_branch = candidate
            break

    if existing_pr_url is not None:
        _remove_registered_worktrees(services, prefix, existing_branch)
        services.git.prune()
        return {
            "branch": existing_branch,
            "existing_pr_url": existing_pr_url,
        }

    _remove_registered_worktrees(services, prefix, branch)
    for stale in candidates:
        services.git.delete_branch(stale)
    services.git.prune()

    base_sha = services.git.resolve_base(services.config.base_branch)
    path = Path(services.worktree_root) / f"issue-{number}-{slug}"
    worktree = services.git.add_worktree(path, branch, base_sha)
    return {
        "branch": worktree.branch,
        "worktree_path": str(worktree.path),
        "worktree_base_sha": worktree.base_sha,
        "existing_pr_url": None,
    }


def _candidate_branches(services: Services, branch: str, prefix: str) -> list[str]:
    """Return the deterministic branch plus every local issue branch, unique."""
    branches = [branch, *services.git.branches_with_prefix(prefix)]
    for worktree in services.git.list_worktrees():
        current = worktree.branch
        if current and current.startswith(prefix):
            branches.append(current)
    return list(dict.fromkeys(branches))


def _remove_registered_worktrees(services: Services, prefix: str, branch: str) -> None:
    """Remove every registered worktree belonging to this issue."""
    for worktree in services.git.list_worktrees():
        current = worktree.branch
        if current == branch or (current and current.startswith(prefix)):
            services.git.remove_worktree(worktree.path)


def route_after_prepare(state: GraphState) -> str:
    """Skip implementation when an existing PR already contains the work."""
    if state.get("error"):
        return "failed"
    if state.get("existing_pr_url"):
        return "publish"
    return "brainstorm"
