import shutil
from pathlib import Path

import pytest

from coder_bee.claims import ClaimRecord, ClaimStore
from coder_bee.config import LabelSet
from coder_bee.recovery import LockHeld, cleanup_issue, reconcile, repo_lock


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
        self.removed_worktrees = []
        self.deleted_branches = []
        self.prune_calls = 0

    def remove_worktree(self, path):
        self.removed_worktrees.append(Path(path))
        shutil.rmtree(path)

    def prune(self):
        self.prune_calls += 1

    def delete_branch(self, branch):
        self.deleted_branches.append(branch)

    def branches_with_prefix(self, prefix):
        return [branch for branch in self.branches if branch.startswith(prefix)]


@pytest.fixture
def labels():
    return LabelSet()


@pytest.fixture
def git(tmp_path):
    repo_dir = tmp_path / "acme__widgets" / "repo"
    repo_dir.mkdir(parents=True)
    return FakeGit(repo_dir)


def worktree_path(git):
    path = git.repo_dir.parent / "issue-7"
    path.mkdir()
    return path


def claim_for(git, *, source="queue", branch="agent/issue-7-fix"):
    return ClaimRecord(7, source, branch, str(worktree_path(git)))


def test_lock_is_exclusive(tmp_path):
    with repo_lock(tmp_path, "acme/widgets"):
        with pytest.raises(LockHeld):
            with repo_lock(tmp_path, "acme/widgets"):
                pass
        # A failed acquisition must not release the holder's lock.
        with pytest.raises(LockHeld):
            with repo_lock(tmp_path, "acme/widgets"):
                pass


def test_lock_is_released_when_the_block_raises(tmp_path):
    with pytest.raises(RuntimeError):
        with repo_lock(tmp_path, "acme/widgets"):
            raise RuntimeError("boom")
    with repo_lock(tmp_path, "acme/widgets"):
        pass


def test_lock_is_released_after_the_block_exits(tmp_path):
    with repo_lock(tmp_path, "acme/widgets"):
        pass
    with repo_lock(tmp_path, "acme/widgets"):
        pass


def test_lock_does_not_conflict_across_repositories(tmp_path):
    with repo_lock(tmp_path, "acme/widgets"):
        with repo_lock(tmp_path, "acme/gadgets"):
            pass


def test_lock_creates_the_root_and_a_repo_named_file(tmp_path):
    root = tmp_path / "locks"
    with repo_lock(root, "acme/widgets") as path:
        assert path == root / "acme__widgets.lock"
        assert path.exists()


def test_lock_held_names_the_repository(tmp_path):
    with repo_lock(tmp_path, "acme/widgets"):
        with pytest.raises(LockHeld, match="acme/widgets"):
            with repo_lock(tmp_path, "acme/widgets"):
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


def test_cleanup_without_a_claim_finds_the_branch_by_prefix(git, labels):
    git.branches = ["agent/issue-7-fix", "agent/issue-77-other"]
    github = FakeGitHub()
    cleanup_issue(github, git, labels, 7, None, requeue=False)

    assert github.pr_checks == ["agent/issue-7-fix"]
    assert git.deleted_branches == ["agent/issue-7-fix"]
    assert github.released == [(7, False)]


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
    assert store.read("acme/widgets", 7) is None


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
    git.branches = ["agent/issue-7-fix"]
    github = FakeGitHub(in_progress=[7])
    store = ClaimStore(git.repo_dir.parents[1] / "claims")

    assert reconcile(github=github, git=git, claims=store, labels=labels) == [7]
    assert github.released == [(7, False)]
    assert github.pr_checks == ["agent/issue-7-fix"]
    assert git.deleted_branches == ["agent/issue-7-fix"]
    assert store.read("acme/widgets", 7) is None


def test_reconcile_missing_sidecar_uses_the_cached_worktree_location(git, labels):
    worktree_path(git)
    github = FakeGitHub(in_progress=[7])
    store = ClaimStore(git.repo_dir.parents[1] / "claims")

    reconcile(github=github, git=git, claims=store, labels=labels)
    assert git.removed_worktrees == [git.repo_dir.parent / "issue-7"]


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
