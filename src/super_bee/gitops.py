# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Git checkout, worktree, commit, diff, push, and cleanup operations.

The graph is the only component that writes git history. These helpers keep the command
construction thin: each method maps to one or two ``git`` invocations, and the caller
decides policy (when to commit, push, or clean up).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path

from super_bee.commands import CommandError, CommandResult, CommandRunner, git_env
from super_bee.errors import SuperBeeError
from super_bee.targets import RepoSpec

_SLUG_MAX_LENGTH = 40
_NON_ALPHANUMERIC = re.compile(r"[^a-z0-9]+")
_HTTPS_REMOTE = re.compile(
    r"^https?://github\.com/(?P<owner>[^/]+)/(?P<name>[^/]+?)(?:\.git)?/?$"
)
_SCP_REMOTE = re.compile(
    r"^git@github\.com:(?P<owner>[^/]+)/(?P<name>[^/]+?)(?:\.git)?$"
)


class GitError(SuperBeeError):
    """Raised when a base checkout cannot be used."""


class RepoPathError(GitError):
    """Raised when the configured ``repo_path`` is unusable.

    These failures describe invalid input, so the CLI reports them like any other
    configuration error instead of as a runtime failure.
    """


@dataclass(frozen=True, slots=True)
class Worktree:
    """An issue worktree checked out at a base commit."""

    path: Path
    branch: str | None
    base_sha: str


@dataclass(frozen=True, slots=True)
class WorktreeRef:
    """A checkout registered with a repository, including the main one.

    ``branch`` is ``None`` for a detached or bare checkout.
    """

    path: Path
    branch: str | None


def slugify(title: str) -> str:
    """Turn an issue title into a short branch-name slug.

    Lowercases, collapses runs of non-alphanumeric characters into ``-``, trims, caps
    the result at 40 characters, and falls back to ``"issue"``.
    """
    slug = _NON_ALPHANUMERIC.sub("-", title.lower()).strip("-")
    slug = slug[:_SLUG_MAX_LENGTH].strip("-")
    return slug or "issue"


def prepare_checkout(
    spec: RepoSpec,
    *,
    cache_root: Path,
    repo_path: Path | None = None,
    runner: CommandRunner,
) -> Git:
    """Return a :class:`Git` for the base checkout of ``spec``.

    A caller-supplied ``repo_path`` is used as-is and must be a clean git repository.
    Otherwise a cached clone lives at ``<cache_root>/<owner>__<name>/repo``; a missing
    clone is created with ``gh repo clone`` and an existing one is fetched.
    """
    if repo_path is not None:
        repo_dir = Path(repo_path).expanduser()
        if not repo_dir.exists():
            raise RepoPathError(f"repo_path {repo_dir} does not exist")
        if not repo_dir.is_dir():
            raise RepoPathError(f"repo_path {repo_dir} is not a directory")
        status = runner.run(
            ("git", "status", "--porcelain"),
            cwd=repo_dir,
            env=git_env(),
            check=False,
        )
        if status.returncode != 0:
            raise RepoPathError(f"repo_path {repo_dir} is not a git repository")
        if status.stdout.strip():
            raise RepoPathError(
                f"repo_path {repo_dir} is not clean; commit or stash changes first"
            )
        checkout = Git(repo_dir, runner)
        origin = checkout.origin_url()
        slug = _remote_slug(origin)
        if slug is None or slug.lower() != spec.slug.lower():
            raise RepoPathError(
                f"repo_path {repo_dir} has origin {origin!r}, expected {spec.slug}"
            )
        checkout.fetch()
        return checkout

    repo_dir = Path(cache_root) / f"{spec.owner}__{spec.name}" / "repo"
    if (repo_dir / ".git").exists():
        checkout = Git(repo_dir, runner)
        checkout.fetch()
        return checkout

    repo_dir.parent.mkdir(parents=True, exist_ok=True)
    # gh shells out to git, so the clone needs the same redirection strip.
    runner.run(
        ("gh", "repo", "clone", spec.slug, str(repo_dir)),
        env=git_env(),
    )
    return Git(repo_dir, runner)


class Git:
    """Git operations for one base checkout and its current worktree.

    Repository-wide commands (fetch, worktree management, branch inspection) run in the
    base checkout. Commands that touch the working tree -- staging, committing, diffing,
    resetting, and pushing -- run in the worktree created by the most recent
    :meth:`add_worktree` call, or in the base checkout when there is none. The graph
    therefore keeps one ``Git`` per issue and creates its worktree before committing
    anything.
    """

    def __init__(self, repo_dir: Path, runner: CommandRunner) -> None:
        """Bind git operations to ``repo_dir`` through ``runner``."""
        self.repo_dir = Path(repo_dir)
        self.runner = runner
        self._worktree: Worktree | None = None

    def fetch(self) -> None:
        """Fetch ``origin`` so worktrees branch from current remote state."""
        self._run("fetch", "origin", cwd=self.repo_dir)

    def origin_url(self) -> str:
        """Return the configured ``origin`` URL, failing clearly when absent."""
        result = self._run(
            "remote",
            "get-url",
            "origin",
            cwd=self.repo_dir,
            check=False,
        )
        url = result.stdout.strip()
        if result.returncode != 0 or not url:
            raise RepoPathError(
                f"{self.repo_dir} has no usable origin remote; "
                "point repo_path at a clone of the target repository"
            )
        return url

    def resolve_base(self, base_branch: str) -> str:
        """Fetch and resolve ``origin/<base_branch>`` to a commit SHA.

        The local branch may be stale or absent, so the remote-tracking ref is the only
        trustworthy base. Failures name the branch instead of falling back to a local
        branch or the working tree.
        """
        self.fetch()
        result = self._run(
            "rev-parse",
            "--verify",
            f"origin/{base_branch}",
            cwd=self.repo_dir,
            check=False,
        )
        sha = result.stdout.strip()
        if result.returncode != 0 or not sha:
            raise GitError(
                f"base branch {base_branch!r} was not found on origin; "
                f"fetch it or set base_branch to an existing remote branch"
            )
        return sha

    def show_file(self, rev: str, path: str) -> str | None:
        """Return ``path`` as it exists at ``rev``, or ``None`` when absent."""
        result = self._run(
            "show",
            f"{rev}:{path}",
            cwd=self.repo_dir,
            check=False,
        )
        if result.returncode != 0:
            return None
        return result.stdout

    def add_worktree(self, path: Path, branch: str | None, base_sha: str) -> Worktree:
        """Create a worktree at ``path`` from ``base_sha``.

        With ``branch=None`` the checkout is detached, so a name can be chosen before
        any branch exists.
        """
        path = Path(path)
        args = ["worktree", "add"]
        if branch is None:
            args.append("--detach")
        else:
            args += ["-b", branch]
        args += [str(path), base_sha]
        self._run(*args, cwd=self.repo_dir)
        worktree = Worktree(path=path, branch=branch, base_sha=base_sha)
        self._worktree = worktree
        return worktree

    def create_branch(self, branch: str) -> None:
        """Create and switch to ``branch`` at the current worktree HEAD."""
        self._run("switch", "-c", branch)
        if self._worktree is not None:
            self._worktree = replace(self._worktree, branch=branch)

    def branch_name_valid(self, branch: str) -> bool:
        """Return whether ``branch`` is a valid git ref name."""
        if not branch:
            return False
        result = self._run(
            "check-ref-format", "--branch", branch, cwd=self.repo_dir, check=False
        )
        return result.returncode == 0

    def remove_worktree(self, path: Path) -> None:
        """Force-remove a worktree, discarding any uncommitted agent changes."""
        path = Path(path)
        self._run("worktree", "remove", "--force", str(path), cwd=self.repo_dir)
        if self._worktree is not None and self._worktree.path == path:
            self._worktree = None

    def prune(self) -> None:
        """Drop stale worktree administrative entries."""
        self._run("worktree", "prune", cwd=self.repo_dir)

    def list_worktrees(self) -> list[WorktreeRef]:
        """Return every checkout registered with this repository.

        Includes the main checkout and any linked worktrees, in the order git prints
        them. A detached checkout has no branch.
        """
        result = self._run("worktree", "list", "--porcelain", cwd=self.repo_dir)
        return _parse_worktrees(result.stdout)

    def delete_branch(self, branch: str) -> None:
        """Delete a local branch; remote branches are never touched."""
        if not self.branch_exists(branch):
            return
        self._run("branch", "-D", branch, cwd=self.repo_dir)

    def branch_exists(self, branch: str) -> bool:
        """Return whether a local branch exists."""
        result = self._run(
            "show-ref",
            "--verify",
            "--quiet",
            f"refs/heads/{branch}",
            cwd=self.repo_dir,
            check=False,
        )
        return result.returncode == 0

    def remote_branch_exists(self, branch: str) -> bool:
        """Return whether ``branch`` exists on ``origin``, without fetching."""
        result = self._run(
            "ls-remote",
            "--heads",
            "origin",
            f"refs/heads/{branch}",
            cwd=self.repo_dir,
            check=False,
        )
        return bool(result.stdout.strip())

    def reset_soft(self, sha: str) -> None:
        """Move ``HEAD`` back to ``sha`` while keeping changes staged."""
        self._run("reset", "--soft", sha)

    def commit_all(
        self,
        message: str,
        *,
        author_name: str | None = None,
        author_email: str | None = None,
    ) -> str | None:
        """Commit every change, returning the new SHA or ``None`` when clean.

        An explicit git identity is carried into the commit so cached clones outside the
        user's global git ``includeIf`` paths still work.
        """
        return self._commit(("add", "-A"), message, author_name, author_email)

    def commit_tracked(
        self,
        message: str,
        *,
        author_name: str | None = None,
        author_email: str | None = None,
    ) -> str | None:
        """Commit changes to tracked files, leaving untracked files alone.

        Verification may leave build artifacts behind; those stay untracked instead of
        being folded into the graph-owned commit.
        """
        return self._commit(("add", "-u"), message, author_name, author_email)

    def commit_file(
        self,
        path: Path,
        message: str,
        *,
        author_name: str | None = None,
        author_email: str | None = None,
    ) -> str | None:
        """Commit exactly one file and leave every other change alone.

        ``path`` must live inside the current worktree, so an agent-written stray file
        cannot ride into the graph-owned commit.
        """
        try:
            relative = Path(path).resolve().relative_to(self._cwd().resolve())
        except ValueError as exc:
            raise GitError(f"{path} is outside the worktree {self._cwd()}") from exc
        return self._commit(
            ("add", "--", relative.as_posix()), message, author_name, author_email
        )

    def _commit(
        self,
        add_args: tuple[str, ...],
        message: str,
        author_name: str | None,
        author_email: str | None,
    ) -> str | None:
        self._run(*add_args)
        staged = self._run("diff", "--cached", "--quiet", check=False)
        if staged.returncode == 0:
            return None
        if staged.returncode != 1:
            raise CommandError(staged)
        args: list[str] = []
        if author_name is not None and author_email is not None:
            args.extend(
                (
                    "-c",
                    f"user.name={author_name}",
                    "-c",
                    f"user.email={author_email}",
                )
            )
        self._run(*args, "commit", "-m", message)
        return self.head()

    def head(self, rev: str = "HEAD") -> str:
        """Return the commit SHA that ``rev`` resolves to."""
        return self._run("rev-parse", rev).stdout.strip()

    def status_porcelain(self) -> str:
        """Return tracked changes only, empty when the tracked tree is clean.

        Untracked files are ignored so verification artifacts never read as a dirty
        tree.
        """
        result = self._run("status", "--porcelain", "--untracked-files=no")
        return result.stdout.strip()

    def diff(self, base_sha: str) -> str:
        """Return the diff from ``base_sha`` to the worktree's ``HEAD``."""
        return self._run("diff", f"{base_sha}...HEAD").stdout

    def worktree_diff(self, base_sha: str) -> str:
        """Return the working-tree diff from base, including untracked files.

        Untracked files are included through intent-to-add index entries, which are
        cleared again afterwards. Only paths that were untracked are reset, so already-
        staged changes survive and a later ``commit_tracked`` cannot pick the untracked
        files up.
        """
        listed = self._run("ls-files", "--others", "--exclude-standard", "-z")
        untracked = [path for path in listed.stdout.split("\0") if path]
        self._run("add", "-N", "--", ".")
        try:
            return self._run("diff", base_sha, "--", ".").stdout
        finally:
            if untracked:
                self._run("--literal-pathspecs", "reset", "--quiet", "--", *untracked)

    def push(self, branch: str) -> None:
        """Push ``branch`` and set its upstream; never force-push."""
        self._run("push", "-u", "origin", branch)

    def _cwd(self) -> Path:
        if self._worktree is not None:
            return self._worktree.path
        return self.repo_dir

    def _run(
        self,
        *args: str,
        cwd: Path | None = None,
        check: bool = True,
    ) -> CommandResult:
        return self.runner.run(
            ("git", *args),
            cwd=cwd if cwd is not None else self._cwd(),
            env=git_env(),
            check=check,
        )


def _remote_slug(url: str) -> str | None:
    """Return ``owner/name`` for a GitHub HTTPS or SSH remote, if recognizable."""
    value = url.strip()
    match = _HTTPS_REMOTE.fullmatch(value) or _SCP_REMOTE.fullmatch(value)
    if match is None:
        return None
    return f"{match.group('owner')}/{match.group('name')}"


def _parse_worktrees(output: str) -> list[WorktreeRef]:
    """Parse ``git worktree list --porcelain`` output into records.

    Each record starts with a ``worktree <path>`` line and may carry a ``branch`` line
    naming ``refs/heads/<name>``. Records are separated by blank lines, but the parser
    also tolerates a missing trailing blank line.
    """
    refs: list[WorktreeRef] = []
    path: Path | None = None
    branch: str | None = None

    def flush() -> None:
        nonlocal path, branch
        if path is not None:
            refs.append(WorktreeRef(path, branch))
        path, branch = None, None

    for line in output.splitlines():
        if not line.strip():
            flush()
        elif line.startswith("worktree "):
            flush()
            path = Path(line.removeprefix("worktree "))
        elif line.startswith("branch refs/heads/"):
            branch = line.removeprefix("branch refs/heads/")
    flush()
    return refs
