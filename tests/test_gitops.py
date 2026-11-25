import subprocess
from pathlib import Path

import pytest

from coder_bee.commands import CommandResult, SubprocessRunner
from coder_bee.gitops import (
    Git,
    GitError,
    Worktree,
    WorktreeRef,
    prepare_checkout,
    slugify,
)
from coder_bee.targets import RepoSpec

REPO = RepoSpec(
    owner="acme",
    name="widgets",
    slug="acme/widgets",
    clone_url="https://github.com/acme/widgets.git",
)


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "T")
    git(path, "config", "user.email", "t@e")
    (path / "a.txt").write_text("a")
    git(path, "add", ".")
    git(path, "commit", "-m", "init")
    return path


class Recorder:
    """A CommandRunner that records calls and succeeds without running them."""

    def __init__(self):
        self.calls = []

    def run(self, argv, **kwargs):
        self.calls.append((tuple(argv), kwargs))
        return CommandResult(tuple(argv), 0, "", "")


class OutputRunner:
    """A CommandRunner that records calls and replays a fixed stdout."""

    def __init__(self, stdout: str):
        self.stdout = stdout
        self.calls = []

    def run(self, argv, **kwargs):
        self.calls.append((tuple(argv), kwargs))
        return CommandResult(tuple(argv), 0, self.stdout, "")


def test_slugify():
    assert slugify("Fix: OAuth redirect / callback!") == "fix-oauth-redirect-callback"


def test_slugify_caps_trims_and_falls_back():
    assert slugify("") == "issue"
    assert slugify("!!! ???") == "issue"
    assert slugify("x" * 50) == "x" * 40
    assert slugify("a" * 39 + " bbb") == "a" * 39
    assert slugify("  Mixed CASE  ") == "mixed-case"


def test_worktree_commit_diff_and_cleanup(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-b", "main")
    git(origin, "config", "user.name", "T")
    git(origin, "config", "user.email", "t@e")
    (origin / "a.txt").write_text("a")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "init")
    g = Git(origin, SubprocessRunner())
    base = git(origin, "rev-parse", "HEAD")
    wt = g.add_worktree(tmp_path / "wt", "agent/issue-1-test", base)
    (tmp_path / "wt" / "b.txt").write_text("b")
    g.commit_all("feat: b")
    assert "b.txt" in g.diff(base)
    g.remove_worktree(wt.path)
    g.delete_branch("agent/issue-1-test")
    assert not (tmp_path / "wt").exists()


def test_add_worktree_returns_details(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    wt = g.add_worktree(tmp_path / "wt", "agent/issue-1-test", base)
    assert wt == Worktree(
        path=tmp_path / "wt", branch="agent/issue-1-test", base_sha=base
    )
    assert (wt.path / "a.txt").read_text() == "a"
    assert g.head() == base


def test_head_accepts_a_revision(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    (repo / "b.txt").write_text("b")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "second")
    assert g.head("HEAD~1") == base


def test_commit_all_returns_none_when_clean(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    assert g.commit_all("no changes") is None
    assert git(repo, "log", "--format=%s") == "init"


def test_commit_all_returns_sha(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    (repo / "b.txt").write_text("b")
    sha = g.commit_all("feat: b")
    assert sha == git(repo, "rev-parse", "HEAD")
    assert git(repo, "log", "-1", "--format=%s") == "feat: b"


def test_diff_is_base_to_head(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    (repo / "b.txt").write_text("b")
    g.commit_all("feat: b")
    diff = g.diff(base)
    assert "b.txt" in diff
    assert "a.txt" not in diff


def test_reset_soft_keeps_changes_staged(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    (repo / "b.txt").write_text("b")
    g.commit_all("feat: b")
    g.reset_soft(base)
    assert g.head() == base
    assert "b.txt" in git(repo, "diff", "--cached", "--name-only")


def test_branch_helpers(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    g.add_worktree(tmp_path / "one", "agent/issue-1-first", base)
    g.add_worktree(tmp_path / "two", "agent/issue-2-second", base)

    assert g.branch_exists("agent/issue-1-first")
    assert not g.branch_exists("agent/issue-3-third")
    assert g.branches_with_prefix("agent/issue-1-") == ["agent/issue-1-first"]
    assert g.branches_with_prefix("agent/") == [
        "agent/issue-1-first",
        "agent/issue-2-second",
    ]


def test_list_worktrees_includes_main_and_linked(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    linked = g.add_worktree(tmp_path / "wt", "agent/issue-1-test", g.head())

    refs = g.list_worktrees()

    assert WorktreeRef(repo, "main") in refs
    assert WorktreeRef(linked.path, "agent/issue-1-test") in refs
    assert [ref.path for ref in refs].count(linked.path) == 1


def test_list_worktrees_parses_detached_and_bare_checkouts(tmp_path):
    output = (
        "worktree /repo\n"
        "HEAD 1111111\n"
        "branch refs/heads/main\n"
        "\n"
        "worktree /wt\n"
        "HEAD 2222222\n"
        "detached\n"
        "\n"
        "worktree /bare\n"
        "bare\n"
    )
    runner = OutputRunner(output)

    refs = Git(tmp_path, runner).list_worktrees()

    assert refs == [
        WorktreeRef(Path("/repo"), "main"),
        WorktreeRef(Path("/wt"), None),
        WorktreeRef(Path("/bare"), None),
    ]
    argv, kwargs = runner.calls[0]
    assert argv == ("git", "worktree", "list", "--porcelain")
    assert kwargs["cwd"] == tmp_path


def test_remove_worktree_forces_dirty_worktree(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    wt = g.add_worktree(tmp_path / "wt", "agent/issue-1-test", g.head())
    (wt.path / "untracked.txt").write_text("x")
    g.remove_worktree(wt.path)
    g.prune()
    assert not wt.path.exists()
    assert git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_push_sets_upstream_without_force(tmp_path):
    repo = make_repo(tmp_path / "repo")
    runner = Recorder()
    Git(repo, runner).push("agent/issue-1-test")
    argv, kwargs = runner.calls[0]
    assert argv == ("git", "push", "-u", "origin", "agent/issue-1-test")
    assert "--force" not in argv
    assert kwargs["cwd"] == repo


def test_push_publishes_branch_and_sets_upstream(tmp_path):
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    repo = make_repo(tmp_path / "repo")
    git(repo, "remote", "add", "origin", str(remote))

    g = Git(repo, SubprocessRunner())
    wt = g.add_worktree(tmp_path / "wt", "agent/issue-1-test", g.head())
    (wt.path / "b.txt").write_text("b")
    g.commit_all("feat: b")
    g.push("agent/issue-1-test")

    assert git(remote, "rev-parse", "agent/issue-1-test") == g.head()
    upstream = git(
        wt.path, "rev-parse", "--abbrev-ref", "agent/issue-1-test@{upstream}"
    )
    assert upstream == "origin/agent/issue-1-test"


def test_prepare_checkout_uses_clean_repo_path(tmp_path):
    repo = make_repo(tmp_path / "repo")
    runner = Recorder()
    g = prepare_checkout(
        REPO, cache_root=tmp_path / "cache", repo_path=repo, runner=runner
    )
    assert g.repo_dir == repo
    argv, kwargs = runner.calls[0]
    assert argv == ("git", "status", "--porcelain")
    assert kwargs["cwd"] == repo


def test_prepare_checkout_rejects_dirty_repo_path(tmp_path):
    repo = make_repo(tmp_path / "repo")
    (repo / "dirty.txt").write_text("x")
    with pytest.raises(GitError, match="clean"):
        prepare_checkout(
            REPO,
            cache_root=tmp_path / "cache",
            repo_path=repo,
            runner=SubprocessRunner(),
        )


def test_prepare_checkout_rejects_non_repository(tmp_path):
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    with pytest.raises(GitError, match="git repository"):
        prepare_checkout(
            REPO,
            cache_root=tmp_path / "cache",
            repo_path=not_a_repo,
            runner=SubprocessRunner(),
        )


def test_prepare_checkout_clones_into_cache_root(tmp_path):
    runner = Recorder()
    target = tmp_path / "cache" / "acme__widgets" / "repo"
    g = prepare_checkout(REPO, cache_root=tmp_path / "cache", runner=runner)
    assert g.repo_dir == target
    assert runner.calls[0][0] == (
        "gh",
        "repo",
        "clone",
        "acme/widgets",
        str(target),
    )
    assert target.parent.is_dir()


def test_prepare_checkout_fetches_existing_clone(tmp_path):
    origin = make_repo(tmp_path / "origin")
    cached = make_repo(tmp_path / "cache" / "acme__widgets" / "repo")
    git(cached, "remote", "add", "origin", str(origin))
    (origin / "b.txt").write_text("b")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "second")

    g = prepare_checkout(REPO, cache_root=tmp_path / "cache", runner=SubprocessRunner())
    assert g.repo_dir == cached
    assert g.head("origin/main") == git(origin, "rev-parse", "HEAD")


def test_remote_branch_exists_queries_origin(tmp_path):
    runner = OutputRunner("abc123\trefs/heads/agent/issue-1-test\n")

    assert Git(tmp_path, runner).remote_branch_exists("agent/issue-1-test")

    argv, options = runner.calls[-1]
    assert argv == (
        "git",
        "ls-remote",
        "--heads",
        "origin",
        "refs/heads/agent/issue-1-test",
    )
    assert options["cwd"] == tmp_path
    assert options["check"] is False


def test_remote_branch_exists_is_false_when_absent(tmp_path):
    assert not Git(tmp_path, OutputRunner("")).remote_branch_exists("agent/missing")
