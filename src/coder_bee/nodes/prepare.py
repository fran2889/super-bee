"""Create the issue worktree the agents read and write."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from coder_bee.gitops import slugify
from coder_bee.services import Services
from coder_bee.state import GraphState


def prepare_worktree(services: Services, state: GraphState) -> dict[str, Any]:
    """Create a worktree on a new issue branch and record where it lives."""
    issue = state["issue"]
    number = issue["number"]
    slug = slugify(issue["title"])
    branch = f"agent/issue-{number}-{slug}"
    base_sha = state.get("worktree_base_sha") or services.git.head(
        services.config.base_branch
    )
    path = Path(services.worktree_root) / f"issue-{number}-{slug}"

    worktree = services.git.add_worktree(path, branch, base_sha)
    return {
        "branch": worktree.branch,
        "worktree_path": str(worktree.path),
        "worktree_base_sha": worktree.base_sha,
    }
