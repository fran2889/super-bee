# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Repository locks and stale-claim reconciliation.

Only one super-bee process may work on a repository at a time. The lock makes
that a fact: once it is held, any issue still labeled ``agent:in-progress``
belongs to a run that died, so the next invocation can clean it up before
listing work. Cleanup follows the same rules as a graceful interrupt: remove the
worktree, delete the local branch only when no open pull request exists, and
finish the label transition. Remote branches are never touched.
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from super_bee.claims import ClaimError, ClaimRecord, ClaimStore
from super_bee.config import LabelSet
from super_bee.errors import SuperBeeError
from super_bee.github import GitHub
from super_bee.gitops import Git, WorktreeRef


class LockHeld(SuperBeeError):
    """Raised when another local process holds the repository lock."""

    def __init__(self, repo: str, path: Path) -> None:
        """Record which repository lock could not be acquired."""
        self.repo = repo
        self.path = path
        super().__init__(f"repository lock already held for {repo}: {path}")


@contextmanager
def repo_lock(lock_root: Path, repo: str) -> Generator[Path]:
    """Hold an exclusive, non-blocking lock for ``repo`` until the block exits.

    The lock file at ``<lock_root>/<owner>__<repo>.lock`` is deliberately left
    in place: deleting it under contention would let two processes lock two
    different inodes. The OS releases the lock when the process dies.
    """
    directory = Path(lock_root)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{repo.replace('/', '__')}.lock"
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    acquired = False
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise LockHeld(repo, path) from exc
        acquired = True
        yield path
    finally:
        if acquired:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def cleanup_issue(
    github: GitHub,
    git: Git,
    labels: LabelSet,
    issue: int,
    claim: ClaimRecord | None,
    *,
    requeue: bool,
) -> None:
    """Remove an issue's local work and settle its labels.

    An open pull request keeps its branch and moves the issue to
    ``agent:review``; otherwise the local branch is deleted and the issue is
    released, adding ``agent:ready`` only when ``requeue`` is true. ``claim``
    may be ``None`` when a sidecar is missing: the branch is then found from
    the issue's registered worktree and the issue is never requeued. Only
    worktrees registered with git are removed, so an unrelated directory is
    untouched.
    """
    branch = _branch(git, issue, claim)
    worktree = _worktree(git, issue, branch, claim)
    pull_request = github.pr_for_branch(branch) if branch else None

    if worktree is not None:
        git.remove_worktree(worktree)
    git.prune()

    if pull_request is not None:
        github.mark_review(issue, labels)
        return

    if branch:
        git.delete_branch(branch)
    github.release(issue, labels, requeue=requeue)


def sidecar_is_published(github: GitHub, claim: ClaimRecord | None) -> bool:
    """Return whether a sidecar already owns a pull request.

    The recorded URL is authoritative; otherwise the branch is probed so a crash
    between creation and recording still keeps the link.
    """
    if claim is None:
        return False
    if claim.pr_url:
        return True
    if claim.branch:
        return github.pr_for_branch(claim.branch) is not None
    return False


def reconcile(
    *,
    github: GitHub,
    git: Git,
    claims: ClaimStore,
    labels: LabelSet,
) -> list[int]:
    """Clean up every stale in-progress claim and return the issue numbers.

    Must only be called while holding :func:`repo_lock`, which guarantees any
    in-progress issue was left behind by a dead process. A missing or corrupt
    sidecar is treated as an explicit claim, so it is never requeued.
    """
    reconciled: list[int] = []
    for issue in github.list_in_progress(labels.in_progress):
        try:
            claim = claims.read(github.repo, issue)
        except ClaimError:
            claim = None
        cleanup_issue(
            github,
            git,
            labels,
            issue,
            claim,
            requeue=claim is not None and claim.source == "queue",
        )
        if not sidecar_is_published(github, claim):
            claims.remove(github.repo, issue)
        reconciled.append(issue)
    return reconciled


def _branch(git: Git, issue: int, claim: ClaimRecord | None) -> str:
    if claim is not None and claim.branch:
        return claim.branch
    worktree = _issue_worktree(git, issue)
    return (worktree.branch or "") if worktree is not None else ""


def _issue_worktree(git: Git, issue: int) -> WorktreeRef | None:
    prefix = f"issue-{issue}-"
    root = git.repo_dir.resolve()
    for worktree in git.list_worktrees():
        if worktree.path.resolve() == root:
            continue
        if worktree.path.name.startswith(prefix):
            return worktree
    return None


def _worktree(
    git: Git, issue: int, branch: str, claim: ClaimRecord | None
) -> Path | None:
    """Return the registered worktree that must be removed, if any.

    The registered worktree of ``branch`` wins, wherever it lives; then the
    sidecar path; then the issue's own worktree path. A path outside those is
    never removed.
    """
    root = git.repo_dir.resolve()
    worktrees = [
        worktree for worktree in git.list_worktrees() if worktree.path.resolve() != root
    ]
    if branch:
        for worktree in worktrees:
            if worktree.branch == branch:
                return worktree.path
    if claim is not None and claim.worktree:
        registered = {worktree.path.resolve(): worktree.path for worktree in worktrees}
        found = registered.get(Path(claim.worktree).resolve())
        if found is not None:
            return found
    issue_worktree = _issue_worktree(git, issue)
    return issue_worktree.path if issue_worktree is not None else None
