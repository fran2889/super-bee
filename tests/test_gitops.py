# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

import subprocess
from pathlib import Path

import pytest

from super_bee.commands import CommandResult, SubprocessRunner, git_env
from super_bee.gitops import (
    Git,
    GitError,
    Worktree,
    WorktreeRef,
    prepare_checkout,
    slugify,
)
from super_bee.targets import RepoSpec

REPO = RepoSpec(
    owner="acme",
    name="widgets",
    slug="acme/widgets",
    clone_url="https://github.com/acme/widgets.git",
)


def git(cwd, *args):
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=git_env(),
        check=True,
        capture_output=True,
        text=True,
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


def test_add_worktree_can_start_detached(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()

    worktree = g.add_worktree(tmp_path / "wt", None, base)

    assert worktree.branch is None
    assert (tmp_path / "wt" / "a.txt").read_text() == "a"
    assert g.list_worktrees()[-1].branch is None


def test_create_branch_starts_at_the_worktree_head(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    g.add_worktree(tmp_path / "wt", None, base)

    g.create_branch("fix/callback")

    assert g.head() == base
    assert g.branch_exists("fix/callback")
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert git(tmp_path / "wt", "rev-parse", "--abbrev-ref", "HEAD") == "fix/callback"


def test_branch_name_valid_rejects_bad_refs(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())

    assert g.branch_name_valid("fix/callback") is True
    assert g.branch_name_valid("fix/../callback") is False
    assert g.branch_name_valid("") is False


def test_head_accepts_a_revision(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    (repo / "b.txt").write_text("b")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "second")
    assert g.head("HEAD~1") == base


def test_resolve_base_uses_the_fresh_origin_ref(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-b", "main")
    git(origin, "config", "user.name", "T")
    git(origin, "config", "user.email", "t@e")
    (origin / "a.txt").write_text("a")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "init")
    repo = make_repo(tmp_path / "repo")
    git(repo, "remote", "add", "origin", str(origin))
    g = Git(repo, SubprocessRunner())
    first = g.resolve_base("main")

    (origin / "b.txt").write_text("b")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "second")
    second = g.resolve_base("main")

    assert second == git(origin, "rev-parse", "main")
    assert second != first


def test_resolve_base_fails_clearly_without_the_remote_branch(tmp_path):
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    repo = make_repo(tmp_path / "repo")
    git(repo, "remote", "add", "origin", str(origin))

    with pytest.raises(GitError, match="base branch 'develop'"):
        Git(repo, SubprocessRunner()).resolve_base("develop")


def test_non_default_base_branch_works_on_a_fresh_clone(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-b", "main")
    git(origin, "config", "user.name", "T")
    git(origin, "config", "user.email", "t@e")
    (origin / "a.txt").write_text("main")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "main")
    git(origin, "checkout", "-b", "develop")
    (origin / "a.txt").write_text("develop")
    git(origin, "commit", "-am", "develop")

    cached = tmp_path / "cache" / "acme__widgets" / "repo"
    cached.parent.mkdir(parents=True)
    subprocess.run(
        ["git", "clone", str(origin), str(cached)],
        env=git_env(),
        check=True,
        capture_output=True,
        text=True,
    )

    g = prepare_checkout(REPO, cache_root=tmp_path / "cache", runner=SubprocessRunner())
    base = g.resolve_base("develop")
    worktree = g.add_worktree(tmp_path / "wt", "agent/issue-1-test", base)

    assert base == git(origin, "rev-parse", "develop")
    assert (worktree.path / "a.txt").read_text() == "develop"


def test_show_file_reads_the_requested_revision(tmp_path):
    repo = make_repo(tmp_path / "repo")
    (repo / "config.yml").write_text("base_branch: main\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "config")
    g = Git(repo, SubprocessRunner())
    base = g.head()

    (repo / "config.yml").write_text("base_branch: develop\n")
    git(repo, "commit", "-am", "change config")

    assert g.show_file(base, "config.yml") == "base_branch: main\n"
    assert g.show_file(base, "missing.yml") is None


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


def test_status_porcelain_ignores_untracked_files(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    (repo / "a.txt").write_text("changed")
    (repo / "artifact.txt").write_text("generated")

    assert g.status_porcelain() == "M a.txt"


def test_commit_tracked_leaves_untracked_files_alone(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    (repo / "a.txt").write_text("changed")
    (repo / "artifact.txt").write_text("generated")

    sha = g.commit_tracked("test: tracked only")

    assert sha is not None
    assert git(repo, "status", "--porcelain") == "?? artifact.txt"
    assert git(repo, "show", "--name-only", "--format=", sha) == "a.txt"


def test_commit_file_commits_only_the_named_path(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    target = repo / "docs" / "design.md"
    target.parent.mkdir()
    target.write_text("design")
    (repo / "a.txt").write_text("changed")
    (repo / "stray.txt").write_text("stray")

    sha = g.commit_file(target, "docs: add design")

    assert sha is not None
    assert git(repo, "show", "--name-only", "--format=", sha) == "docs/design.md"
    assert git(repo, "status", "--porcelain").splitlines() == [
        "M a.txt",
        "?? stray.txt",
    ]


def test_commit_file_returns_none_for_an_unchanged_file(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())

    assert g.commit_file(repo / "a.txt", "docs: no change") is None
    assert git(repo, "log", "--format=%s") == "init"


def test_commit_file_uses_explicit_identity(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    target = repo / "design.md"
    target.write_text("design")

    g.commit_file(
        target,
        "docs: design",
        author_name="Super Bee",
        author_email="super-bee@example.com",
    )

    assert git(repo, "log", "-1", "--format=%an <%ae>") == (
        "Super Bee <super-bee@example.com>"
    )


def test_commit_file_rejects_a_path_outside_the_worktree(tmp_path):
    repo = make_repo(tmp_path / "repo")
    outside = tmp_path / "outside.md"
    outside.write_text("design")

    with pytest.raises(GitError, match="outside the worktree"):
        Git(repo, SubprocessRunner()).commit_file(outside, "docs: outside")


def test_diff_is_base_to_head(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    (repo / "b.txt").write_text("b")
    g.commit_all("feat: b")
    diff = g.diff(base)
    assert "b.txt" in diff
    assert "a.txt" not in diff


def test_worktree_diff_includes_uncommitted_and_untracked_files(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    (repo / "a.txt").write_text("changed")
    (repo / "new.txt").write_text("new")
    diff = g.worktree_diff(base)
    assert "a.txt" in diff and "new.txt" in diff


def test_worktree_diff_leaves_no_index_residue(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    (repo / "a.txt").write_text("changed")
    (repo / "new.txt").write_text("new")

    diff = g.worktree_diff(base)

    assert "a.txt" in diff and "new.txt" in diff
    assert git(repo, "diff", "--cached", "--name-only") == ""
    sha = g.commit_tracked("test: tracked only")
    assert sha is not None
    assert git(repo, "show", "--name-only", "--format=", sha) == "a.txt"
    assert git(repo, "status", "--porcelain") == "?? new.txt"


def test_worktree_diff_keeps_staged_changes(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    (repo / "a.txt").write_text("changed")
    git(repo, "add", "a.txt")
    (repo / "new.txt").write_text("new")

    diff = g.worktree_diff(base)

    assert "new.txt" in diff
    assert git(repo, "diff", "--cached", "--name-only") == "a.txt"
    assert git(repo, "status", "--porcelain").splitlines() == [
        "M  a.txt",
        "?? new.txt",
    ]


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


class RepoPathRunner(Recorder):
    """Records calls and reports the expected origin URL."""

    def __init__(self, origin: str):
        super().__init__()
        self.origin = origin

    def run(self, argv, **kwargs):
        result = super().run(argv, **kwargs)
        if tuple(argv) == ("git", "remote", "get-url", "origin"):
            return CommandResult(tuple(argv), 0, self.origin + "\n", "")
        return result


def test_prepare_checkout_uses_clean_repo_path_and_fetches(tmp_path):
    repo = make_repo(tmp_path / "repo")
    runner = RepoPathRunner("https://github.com/acme/widgets.git")
    g = prepare_checkout(
        REPO, cache_root=tmp_path / "cache", repo_path=repo, runner=runner
    )
    assert g.repo_dir == repo
    assert runner.calls[0][0] == ("git", "status", "--porcelain")
    assert runner.calls[1][0] == ("git", "remote", "get-url", "origin")
    assert runner.calls[2][0] == ("git", "fetch", "origin")


def test_prepare_checkout_strips_hook_redirections(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    monkeypatch.setenv("GIT_DIR", "/elsewhere/.git")
    runner = RepoPathRunner("https://github.com/acme/widgets.git")

    prepare_checkout(REPO, cache_root=tmp_path / "cache", repo_path=repo, runner=runner)

    assert "GIT_DIR" not in runner.calls[0][1]["env"]


def test_prepare_checkout_rejects_a_missing_repo_path(tmp_path):
    with pytest.raises(GitError, match="does not exist"):
        prepare_checkout(
            REPO,
            cache_root=tmp_path / "cache",
            repo_path=tmp_path / "missing",
            runner=Recorder(),
        )


def test_prepare_checkout_rejects_a_repo_path_for_another_origin(tmp_path):
    repo = make_repo(tmp_path / "repo")
    runner = RepoPathRunner("https://github.com/other/project.git")

    with pytest.raises(GitError, match="expected acme/widgets"):
        prepare_checkout(
            REPO, cache_root=tmp_path / "cache", repo_path=repo, runner=runner
        )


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


def test_prepare_checkout_clones_into_cache_root(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", "/elsewhere/.git")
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
    assert "GIT_DIR" not in runner.calls[0][1]["env"]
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


def test_commit_all_uses_explicit_identity(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    (repo / "a.txt").write_text("a")
    g = Git(repo, SubprocessRunner())
    g.commit_all(
        "feat: identity",
        author_name="Super Bee",
        author_email="super-bee@example.com",
    )
    author = git(repo, "log", "-1", "--format=%an <%ae>")
    assert author == "Super Bee <super-bee@example.com>"


def test_git_ignores_an_inherited_hook_environment(tmp_path, monkeypatch):
    target = make_repo(tmp_path / "target")
    other = make_repo(tmp_path / "other")
    (other / "b.txt").write_text("b")
    git(other, "add", ".")
    git(other, "commit", "-m", "other")
    target_head = git(target, "rev-parse", "HEAD")
    assert target_head != git(other, "rev-parse", "HEAD")

    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_COMMON_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_PREFIX", "")

    assert Git(target, SubprocessRunner()).head() == target_head


def test_git_ignores_an_inherited_index_file(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "repo")

    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "foreign-index"))

    assert Git(repo, SubprocessRunner()).status_porcelain() == ""


def test_git_helper_ignores_an_inherited_hook_environment(tmp_path, monkeypatch):
    target = make_repo(tmp_path / "target")
    other = make_repo(tmp_path / "other")

    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_COMMON_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_PREFIX", "")

    top = git(target, "rev-parse", "--show-toplevel")
    assert Path(top).resolve() == target.resolve()
