# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

import shutil
import subprocess
from pathlib import Path

import pytest

from super_bee.claims import ClaimRecord, ClaimStore
from super_bee.commands import SubprocessRunner, git_env
from super_bee.config import LabelSet
from super_bee.gitops import Git, WorktreeRef
from super_bee.recovery import LockHeld, _branch, cleanup_issue, reconcile, repo_lock


class FakeGitHub:
    def __init__(self, *, repo="acme/widgets", in_progress=(), prs=None):
        self.repo = repo
        self.in_progress = list(in_progress)
        self.prs = dict(prs or {})
        self.listed_label = None
        self.pr_checks = []
        self.marked_review = []
        self.released = []

    def list_in_progress(self, label):
        self.listed_label = label
        return sorted(self.in_progress)

    def pr_for_branch(self, branch):
        self.pr_checks.append(branch)
        return self.prs.get(branch)

    def mark_review(self, number, labels):
        self.marked_review.append(number)

    def release(self, number, labels, *, requeue):
        self.released.append((number, requeue))


class FakeGit:
    def __init__(self, repo_dir: Path, *, branches=()):
        self.repo_dir = Path(repo_dir)
        self.branches = list(branches)
        self.worktrees = [WorktreeRef(self.repo_dir, "main")]
        self.removed_worktrees = []
        self.deleted_branches = []
        self.prune_calls = 0

    def list_worktrees(self):
        return list(self.worktrees)

    def remove_worktree(self, path):
        path = Path(path)
        self.removed_worktrees.append(path)
        self.worktrees = [entry for entry in self.worktrees if entry.path != path]
        if path.exists():
            shutil.rmtree(path)

    def prune(self):
        self.prune_calls += 1

    def delete_branch(self, branch):
        self.deleted_branches.append(branch)
        self.branches = [entry for entry in self.branches if entry != branch]


@pytest.fixture
def labels():
    return LabelSet()


def run_git(cwd, *args):
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=git_env(),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def git(tmp_path):
    repo_dir = tmp_path / "acme__widgets" / "repo"
    repo_dir.mkdir(parents=True)
    return FakeGit(repo_dir)


def worktree_path(git):
    path = git.repo_dir.parent / "issue-7"
    path.mkdir()
    return path


def claim_for(git, *, source="queue", branch="agent/issue-7-fix", register=True):
    path = worktree_path(git)
    if register:
        git.worktrees.append(WorktreeRef(path, branch))
    return ClaimRecord(7, source, branch, str(path))


def test_branch_is_found_from_the_worktree_path_without_a_sidecar(git):
    path = git.repo_dir.parent / "issue-7-callback"
    path.mkdir()
    git.worktrees.append(WorktreeRef(path, "fix/callback"))

    assert _branch(git, 7, None) == "fix/callback"


def test_branch_is_empty_for_a_detached_worktree(git):
    path = git.repo_dir.parent / "issue-7-callback"
    path.mkdir()
    git.worktrees.append(WorktreeRef(path, None))

    assert _branch(git, 7, None) == ""


def test_lock_is_exclusive(tmp_path):
    with repo_lock(tmp_path, "acme/widgets"):
        with pytest.raises(LockHeld), repo_lock(tmp_path, "acme/widgets"):
            pass
        # A failed acquisition must not release the holder's lock.
        with pytest.raises(LockHeld), repo_lock(tmp_path, "acme/widgets"):
            pass


def test_lock_is_released_when_the_block_raises(tmp_path):
    with pytest.raises(RuntimeError), repo_lock(tmp_path, "acme/widgets"):
        raise RuntimeError("boom")
    with repo_lock(tmp_path, "acme/widgets"):
        pass


def test_lock_is_released_after_the_block_exits(tmp_path):
    with repo_lock(tmp_path, "acme/widgets"):
        pass
    with repo_lock(tmp_path, "acme/widgets"):
        pass


def test_lock_does_not_conflict_across_repositories(tmp_path):
    with repo_lock(tmp_path, "acme/widgets"), repo_lock(tmp_path, "acme/gadgets"):
        pass


def test_lock_creates_the_root_and_a_repo_named_file(tmp_path):
    root = tmp_path / "locks"
    with repo_lock(root, "acme/widgets") as path:
        assert path == root / "acme__widgets.lock"
        assert path.exists()


def test_lock_held_names_the_repository(tmp_path):
    with (
        repo_lock(tmp_path, "acme/widgets"),
        pytest.raises(LockHeld, match="acme/widgets"),
        repo_lock(tmp_path, "acme/widgets"),
    ):
        pass


def test_cleanup_removes_worktree_branch_and_requeues(git, labels):
    github = FakeGitHub()
    claim = claim_for(git)
    cleanup_issue(github, git, labels, 7, claim, requeue=True)

    assert git.removed_worktrees == [Path(claim.worktree)]
    assert git.deleted_branches == ["agent/issue-7-fix"]
    assert git.prune_calls == 1
    assert github.released == [(7, True)]
    assert github.marked_review == []


def test_cleanup_explicit_claim_does_not_requeue(git, labels):
    github = FakeGitHub()
    claim = claim_for(git, source="explicit")
    cleanup_issue(github, git, labels, 7, claim, requeue=False)

    assert github.released == [(7, False)]
    assert git.deleted_branches == ["agent/issue-7-fix"]


def test_cleanup_open_pr_keeps_branch_and_marks_review(git, labels):
    branch = "agent/issue-7-fix"
    github = FakeGitHub(prs={branch: "https://github.com/acme/widgets/pull/9"})
    cleanup_issue(github, git, labels, 7, claim_for(git), requeue=True)

    assert github.marked_review == [7]
    assert github.released == []
    assert git.deleted_branches == []
    assert git.removed_worktrees == [git.repo_dir.parent / "issue-7"]
    assert git.prune_calls == 1


def test_cleanup_explicit_claim_with_open_pr_keeps_branch(git, labels):
    branch = "agent/issue-7-fix"
    github = FakeGitHub(prs={branch: "https://github.com/acme/widgets/pull/9"})
    claim = claim_for(git, source="explicit")
    cleanup_issue(github, git, labels, 7, claim, requeue=False)

    assert github.marked_review == [7]
    assert github.released == []
    assert git.deleted_branches == []


def test_cleanup_tolerates_a_worktree_directory_already_gone(git, labels):
    github = FakeGitHub()
    gone = git.repo_dir.parent / "gone"
    claim = ClaimRecord(7, "queue", "agent/issue-7-fix", str(gone))
    cleanup_issue(github, git, labels, 7, claim, requeue=True)

    assert git.removed_worktrees == []
    assert git.prune_calls == 1
    assert git.deleted_branches == ["agent/issue-7-fix"]


def test_cleanup_removes_a_linked_worktree_outside_the_cached_root(
    git, labels, tmp_path
):
    branch = "agent/issue-7-fix"
    external = tmp_path / "external" / "issue-7-worktree"
    external.mkdir(parents=True)
    git.worktrees.append(WorktreeRef(external, branch))

    cleanup_issue(FakeGitHub(), git, labels, 7, None, requeue=False)

    assert git.removed_worktrees == [external]
    assert git.deleted_branches == [branch]
    assert not external.exists()


def test_cleanup_never_removes_an_unregistered_directory(git, labels):
    unrelated = git.repo_dir.parent / "issue-7-unregistered"
    unrelated.mkdir()
    github = FakeGitHub()

    cleanup_issue(github, git, labels, 7, None, requeue=False)

    assert git.removed_worktrees == []
    assert unrelated.is_dir()
    assert github.released == [(7, False)]


def test_cleanup_does_not_trust_an_unregistered_sidecar_worktree(git, labels):
    unrelated = worktree_path(git)
    claim = ClaimRecord(7, "queue", "agent/issue-7-fix", str(unrelated))

    cleanup_issue(FakeGitHub(), git, labels, 7, claim, requeue=True)

    assert git.removed_worktrees == []
    assert unrelated.is_dir()
    assert git.deleted_branches == ["agent/issue-7-fix"]


def test_cleanup_never_trusts_the_main_checkout_as_a_sidecar_worktree(git, labels):
    claim = ClaimRecord(7, "queue", "", str(git.repo_dir))

    cleanup_issue(FakeGitHub(), git, labels, 7, claim, requeue=False)

    assert git.removed_worktrees == []
    assert git.repo_dir.is_dir()


def test_cleanup_removes_a_real_linked_worktree_before_deleting_its_branch(
    tmp_path, labels
):
    repo = tmp_path / "project"
    repo.mkdir()
    run_git(repo, "init", "-b", "main")
    run_git(repo, "config", "user.name", "T")
    run_git(repo, "config", "user.email", "t@e")
    (repo / "a.txt").write_text("a")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "init")
    git = Git(repo, SubprocessRunner())
    external = tmp_path / "external" / "wt"
    git.add_worktree(external, "agent/issue-7-fix", git.head())
    claim = ClaimRecord(7, "queue", "agent/issue-7-fix", "")

    cleanup_issue(FakeGitHub(), git, labels, 7, claim, requeue=False)

    assert not external.exists()
    assert git.branch_exists("agent/issue-7-fix") is False
    assert git.list_worktrees() == [WorktreeRef(repo, "main")]


def test_cleanup_without_a_claim_finds_the_branch_by_worktree_path(git, labels):
    path = git.repo_dir.parent / "issue-7-fix"
    path.mkdir()
    git.worktrees.append(WorktreeRef(path, "fix/callback"))
    github = FakeGitHub()
    cleanup_issue(github, git, labels, 7, None, requeue=False)

    assert github.pr_checks == ["fix/callback"]


def test_cleanup_removes_a_detached_worktree_without_a_claim_path(git, labels):
    path = git.repo_dir.parent / "issue-7-detached"
    path.mkdir()
    git.worktrees.append(WorktreeRef(path, None))
    claim = ClaimRecord(7, "queue", "", "")
    cleanup_issue(FakeGitHub(), git, labels, 7, claim, requeue=False)

    assert path in git.removed_worktrees


def test_cleanup_without_a_branch_only_clears_labels(git, labels):
    github = FakeGitHub()
    cleanup_issue(github, git, labels, 7, None, requeue=False)

    assert github.pr_checks == []
    assert git.deleted_branches == []
    assert github.released == [(7, False)]


def test_reconcile_open_pr_keeps_branch(git, labels):
    branch = "agent/issue-7-fix"
    github = FakeGitHub(
        in_progress=[7], prs={branch: "https://github.com/acme/widgets/pull/9"}
    )
    store = ClaimStore(git.repo_dir.parents[1] / "claims")
    store.write("acme/widgets", claim_for(git))

    assert reconcile(github=github, git=git, claims=store, labels=labels) == [7]
    assert github.listed_label == "agent:in-progress"
    assert github.marked_review == [7]
    assert github.released == []
    assert git.deleted_branches == []
    assert git.removed_worktrees == [git.repo_dir.parent / "issue-7"]
    record = store.read("acme/widgets", 7)
    assert record is not None
    assert record.branch == branch


def test_reconcile_keeps_a_sidecar_with_a_recorded_pr_url(git, labels):
    claim = claim_for(git)
    github = FakeGitHub(in_progress=[7])
    store = ClaimStore(git.repo_dir.parents[1] / "claims")
    store.write(
        "acme/widgets",
        ClaimRecord(7, "queue", claim.branch, claim.worktree, "https://x/pull/1"),
    )

    assert reconcile(github=github, git=git, claims=store, labels=labels) == [7]

    record = store.read("acme/widgets", 7)
    assert record is not None
    assert record.pr_url == "https://x/pull/1"


def test_reconcile_requeues_a_queue_claim_without_a_pr(git, labels):
    github = FakeGitHub(in_progress=[7])
    store = ClaimStore(git.repo_dir.parents[1] / "claims")
    store.write("acme/widgets", claim_for(git))

    assert reconcile(github=github, git=git, claims=store, labels=labels) == [7]
    assert github.released == [(7, True)]
    assert git.deleted_branches == ["agent/issue-7-fix"]


def test_reconcile_explicit_claim_does_not_requeue(git, labels):
    github = FakeGitHub(in_progress=[7])
    store = ClaimStore(git.repo_dir.parents[1] / "claims")
    store.write("acme/widgets", claim_for(git, source="explicit"))

    reconcile(github=github, git=git, claims=store, labels=labels)
    assert github.released == [(7, False)]


def test_reconcile_missing_sidecar_never_requeues(git, labels):
    branch = "agent/issue-7-fix"
    path = git.repo_dir.parent / "issue-7-fix"
    path.mkdir()
    git.worktrees.append(WorktreeRef(path, branch))
    github = FakeGitHub(in_progress=[7])
    store = ClaimStore(git.repo_dir.parents[1] / "claims")

    assert reconcile(github=github, git=git, claims=store, labels=labels) == [7]
    assert github.released == [(7, False)]
    assert github.pr_checks == [branch]
    assert git.deleted_branches == [branch]
    assert store.read("acme/widgets", 7) is None


def test_reconcile_missing_sidecar_uses_the_registered_worktree(git, labels):
    branch = "agent/issue-7-fix"
    path = git.repo_dir.parent / "issue-7-fix"
    path.mkdir()
    git.worktrees.append(WorktreeRef(path, branch))

    github = FakeGitHub(in_progress=[7])
    store = ClaimStore(git.repo_dir.parents[1] / "claims")

    reconcile(github=github, git=git, claims=store, labels=labels)
    assert git.removed_worktrees == [path]
    assert git.deleted_branches == [branch]


def test_reconcile_corrupt_sidecar_is_treated_as_explicit(git, labels):
    github = FakeGitHub(in_progress=[7])
    store = ClaimStore(git.repo_dir.parents[1] / "claims")
    directory = store.root / "acme__widgets"
    directory.mkdir(parents=True)
    (directory / "7.json").write_text("{oops")

    assert reconcile(github=github, git=git, claims=store, labels=labels) == [7]
    assert github.released == [(7, False)]
    assert store.read("acme/widgets", 7) is None


def test_reconcile_with_nothing_in_progress_does_nothing(git, labels):
    github = FakeGitHub()
    store = ClaimStore(git.repo_dir.parents[1] / "claims")

    assert reconcile(github=github, git=git, claims=store, labels=labels) == []
    assert github.released == []
    assert git.prune_calls == 0
