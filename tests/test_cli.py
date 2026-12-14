# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the super-bee command line and its orchestration."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from super_bee import cli
from super_bee.batch import IssueResult
from super_bee.claims import ClaimRecord, ClaimStore
from super_bee.commands import SubprocessRunner, git_env
from super_bee.config import ResolvedConfig
from super_bee.errors import SuperBeeError
from super_bee.github import GitHub, GitHubError, IssueSummary
from super_bee.gitops import Git
from super_bee.recovery import repo_lock
from super_bee.targets import IssueSpec, RepoSpec
from super_bee.verify import VerifyCommand

REPO = "acme/widgets"
ISSUE_URL = f"https://github.com/{REPO}/issues/7"


def git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=git_env(),
        check=True,
        capture_output=True,
        text=True,
    )


def make_repo(tmp_path: Path) -> Path:
    """Create a clean repository with an origin that detects ``uv run pytest -q``."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    (repo / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (repo / "uv.lock").write_text("")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "init")

    origin = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "--bare", "-b", "main", str(origin)],
        env=git_env(),
        check=True,
        capture_output=True,
    )
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-u", "origin", "main")
    return repo


def write_global_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "global.yml"
    path.write_text("agent: go\nagents:\n  go:\n    model: openai:gpt-5.1\n")
    monkeypatch.setenv("SUPER_BEE_GLOBAL_CONFIG", str(path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SUPER_BEE_CONFIG", raising=False)
    monkeypatch.delenv("SUPER_BEE_WORKERS", raising=False)
    monkeypatch.delenv("SUPER_BEE_AGENT", raising=False)
    monkeypatch.delenv("SUPER_BEE_MODEL", raising=False)
    return path


def write_repo_config(tmp_path: Path, repo: Path, extra: str = "") -> Path:
    path = tmp_path / "repo.yml"
    path.write_text(f"repo_path: {repo}\n{extra}")
    return path


class FakeGitHub:
    def __init__(self, repo: str, runner) -> None:
        self.repo = repo
        self.runner = runner
        self.in_progress: list[int] = []
        self.ready: list[IssueSummary] = []
        self.ensured: list[str] = []
        self.listed_labels: list[str] = []

    def list_in_progress(self, label: str) -> list[int]:
        return list(self.in_progress)

    def ensure_labels(self, labels) -> None:
        self.ensured = list(dict.fromkeys(labels.model_dump().values()))

    def list_ready(self, label: str) -> list[IssueSummary]:
        self.listed_labels.append(label)
        return list(self.ready)

    def pr_for_branch(self, branch: str) -> str | None:
        return None


class FakeGraph:
    def __init__(self, outcomes: dict[int, str] | None = None) -> None:
        self.states = []
        self.configs = []
        self.outcomes = outcomes or {}

    def invoke(self, state, config):
        self.states.append(state)
        self.configs.append(config)
        number = int(state["issue_url"].rstrip("/").rsplit("/", 1)[-1])
        outcome = self.outcomes.get(number, "pr")
        return {
            "outcome": outcome,
            "pr_url": f"https://github.com/{REPO}/pull/{number}",
            "comment_url": f"https://github.com/{REPO}/issues/{number}#c",
            "error": None,
        }


@contextmanager
def no_checkpointer(_data_root):
    yield object()


def resolution_for(tmp_path: Path) -> cli._Resolution:
    repo_spec = RepoSpec(
        owner="acme",
        name="widgets",
        slug=REPO,
        clone_url=f"https://github.com/{REPO}.git",
    )
    return cli._Resolution(
        target=repo_spec,
        repo=repo_spec,
        config=ResolvedConfig(model="test:model", review_model="test:model"),
        verify=VerifyCommand("pytest -q", ("pytest", "-q"), "config"),
        checkout=object(),
        runner=object(),
        data_root=tmp_path,
    )


def patch_resolution(monkeypatch, repo: Path, *, github=None, graph=None) -> None:
    monkeypatch.setattr(
        cli,
        "prepare_checkout",
        lambda *args, **kwargs: Git(repo, SubprocessRunner()),
    )
    if github is not None:
        monkeypatch.setattr(cli, "GitHub", lambda slug: github)
    if graph is not None:
        monkeypatch.setattr(cli, "build_services", lambda *args, **kwargs: object())
        monkeypatch.setattr(cli, "build_graph", lambda services, cp: graph)
    monkeypatch.setattr(cli, "_checkpointer", no_checkpointer)


# --- dry run and argument handling -------------------------------------------------


def test_dry_run_issue_prints_resolution(capsys, monkeypatch, tmp_path):
    repo = make_repo(tmp_path)
    global_config = write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)

    rc = cli.run([ISSUE_URL, "--config", str(repo_config), "--dry-run"])

    out = capsys.readouterr().out
    assert rc == 0
    assert "acme/widgets#7" in out
    assert "uv run pytest -q" in out
    assert "agent=go" in out
    assert "model=openai:gpt-5.1" in out
    assert f"global_config={global_config}" in out
    assert f"repo_config={repo_config}" in out


def test_dry_run_accepts_a_dirty_repo_path(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    (repo / "dirty.txt").write_text("uncommitted")
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)

    rc = cli.run([ISSUE_URL, "--config", str(repo_config), "--dry-run"])

    out = capsys.readouterr().out
    assert rc == 0
    assert "acme/widgets#7" in out
    assert "uv run pytest -q" in out


def test_dry_run_reads_the_repo_config_from_the_base_checkout(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    (repo / ".super-bee.yml").write_text("repo_instructions: Use the repo guide.\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "config")
    git(repo, "push", "origin", "main")
    write_global_config(tmp_path, monkeypatch)
    monkeypatch.setattr(
        cli,
        "prepare_checkout",
        lambda *args, **kwargs: Git(repo, SubprocessRunner()),
    )

    rc = cli.run([REPO, "--dry-run"])

    out = capsys.readouterr().out
    assert rc == 0
    assert "target=acme/widgets" in out
    assert f"repo_config={repo / '.super-bee.yml'}" in out


def test_repo_config_comes_from_the_resolved_base_not_the_working_tree(
    tmp_path, monkeypatch
):
    repo = make_repo(tmp_path)
    (repo / ".super-bee.yml").write_text("repo_instructions: BASE RULES\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "base config")
    git(repo, "push", "origin", "main")
    (repo / ".super-bee.yml").write_text("repo_instructions: STALE RULES\n")
    write_global_config(tmp_path, monkeypatch)
    monkeypatch.setattr(
        cli,
        "prepare_checkout",
        lambda *args, **kwargs: Git(repo, SubprocessRunner()),
    )
    args = cli._parser().parse_args([REPO, "--dry-run"])

    resolution = cli._resolve(args, cli.parse_target(REPO))

    assert "BASE RULES" in resolution.config.instructions
    assert "STALE RULES" not in resolution.config.instructions


def test_missing_repo_path_is_a_clear_exit_two(capsys, monkeypatch, tmp_path):
    write_global_config(tmp_path, monkeypatch)
    repo_config = tmp_path / "repo.yml"
    repo_config.write_text(f"repo_path: {tmp_path / 'missing'}\n")

    rc = cli.run([ISSUE_URL, "--config", str(repo_config), "--dry-run"])

    err = capsys.readouterr().err
    assert rc == 2
    assert "does not exist" in err
    assert "Traceback" not in err


# --- invalid input on mutating runs ---------------------------------------------


def test_mutating_run_with_invalid_global_config_exits_two(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    global_config = tmp_path / "bad-global.yml"
    global_config.write_text("agent: [\n")
    repo_config = write_repo_config(tmp_path, repo)

    rc = cli.run(
        [
            ISSUE_URL,
            "--config",
            str(repo_config),
            "--global-config",
            str(global_config),
        ]
    )

    err = capsys.readouterr().err
    assert rc == 2
    assert "invalid YAML" in err
    assert "Traceback" not in err


def test_mutating_run_with_unreadable_global_config_exits_two(
    capsys, monkeypatch, tmp_path
):
    write_global_config(tmp_path, monkeypatch)
    missing = tmp_path / "missing-global.yml"

    rc = cli.run([ISSUE_URL, "--global-config", str(missing)])

    err = capsys.readouterr().err
    assert rc == 2
    assert "cannot read config file" in err
    assert "Traceback" not in err


def test_mutating_run_without_a_verify_candidate_exits_two(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    (repo / "pyproject.toml").unlink()
    (repo / "uv.lock").unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "no test signal")
    git(repo, "push", "origin", "main")
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    monkeypatch.setattr(
        cli,
        "prepare_checkout",
        lambda *args, **kwargs: Git(repo, SubprocessRunner()),
    )

    rc = cli.run([ISSUE_URL, "--config", str(repo_config)])

    err = capsys.readouterr().err
    assert rc == 2
    assert "no verify command detected" in err
    assert "Traceback" not in err


def test_mutating_run_with_an_ambiguous_verify_command_exits_two(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    (repo / "package.json").write_text('{"scripts": {"test": "node test.js"}}')
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "second verify signal")
    git(repo, "push", "origin", "main")
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    monkeypatch.setattr(
        cli,
        "prepare_checkout",
        lambda *args, **kwargs: Git(repo, SubprocessRunner()),
    )

    rc = cli.run([ISSUE_URL, "--config", str(repo_config)])

    err = capsys.readouterr().err
    assert rc == 2
    assert "ambiguous verify command" in err
    assert "Traceback" not in err


def test_mutating_run_with_a_missing_repo_path_exits_two(capsys, monkeypatch, tmp_path):
    write_global_config(tmp_path, monkeypatch)
    repo_config = tmp_path / "repo.yml"
    repo_config.write_text(f"repo_path: {tmp_path / 'missing'}\n")

    rc = cli.run([ISSUE_URL, "--config", str(repo_config)])

    err = capsys.readouterr().err
    assert rc == 2
    assert "does not exist" in err
    assert "Traceback" not in err


def test_invalid_model_exits_two_before_preparing_the_repository(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    global_config = tmp_path / "provider.yml"
    global_config.write_text(
        "agent: go\nagents:\n  go:\n    model: groq:llama-3.3-70b\n"
    )
    repo_config = write_repo_config(tmp_path, repo)

    def forbidden(_resolution):
        raise AssertionError("repository prepared before model validation")

    monkeypatch.setattr(cli, "_prepared_repository", forbidden)
    monkeypatch.setattr(
        cli,
        "prepare_checkout",
        lambda *args, **kwargs: Git(repo, SubprocessRunner()),
    )

    rc = cli.run(
        [
            ISSUE_URL,
            "--config",
            str(repo_config),
            "--global-config",
            str(global_config),
        ]
    )

    err = capsys.readouterr().err
    assert rc == 2
    assert "langchain-groq" in err
    assert "Traceback" not in err


def test_missing_provider_key_exits_two(capsys, monkeypatch, tmp_path):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    repo_config = write_repo_config(tmp_path, repo)

    rc = cli.run([ISSUE_URL, "--config", str(repo_config), "--dry-run"])

    err = capsys.readouterr().err
    assert rc == 2
    assert "OPENAI_API_KEY" in err
    assert "Traceback" not in err


def test_mutating_run_with_a_mismatched_origin_exits_two(capsys, monkeypatch, tmp_path):
    repo = make_repo(tmp_path)
    git(repo, "remote", "set-url", "origin", "https://github.com/other/project.git")
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)

    rc = cli.run([ISSUE_URL, "--config", str(repo_config)])

    err = capsys.readouterr().err
    assert rc == 2
    assert "expected acme/widgets" in err
    assert "Traceback" not in err


def test_a_runtime_failure_on_a_mutating_run_exits_one(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(cli, "_resolve", lambda args, target: resolution_for(tmp_path))

    def fail(_resolution, _stop):
        raise SuperBeeError("runtime boom")

    monkeypatch.setattr(cli, "_run", fail)

    rc = cli.run([REPO])

    err = capsys.readouterr().err
    assert rc == 1
    assert "runtime boom" in err


def test_repository_dry_run_reports_a_missing_gh(capsys, monkeypatch, tmp_path):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    monkeypatch.setattr(
        cli,
        "prepare_checkout",
        lambda *args, **kwargs: Git(repo, SubprocessRunner()),
    )

    class MissingGhClient:
        class Issues:
            @staticmethod
            def list_for_repo(**kwargs):
                raise GitHubError("gh auth token failed: gh is not authenticated")

        issues = Issues()

    monkeypatch.setattr(
        cli, "GitHub", lambda slug: GitHub(slug, client=MissingGhClient())
    )

    rc = cli.run([REPO, "--dry-run"])

    out = capsys.readouterr().out
    assert rc == 0
    assert "ready_issues=unavailable reason=" in out
    assert "gh" in out


def test_dry_run_permits_a_custom_verify_command_by_its_prefix(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo, "verify_command: tox -e py312\n")

    rc = cli.run([ISSUE_URL, "--config", str(repo_config), "--dry-run"])

    out = capsys.readouterr().out
    assert rc == 0
    assert "verify_command=tox -e py312 (config)" in out


def test_dry_run_prints_the_make_install_setup(capsys, monkeypatch, tmp_path):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    (repo / "Makefile").write_text(
        "install:\n\tuv sync\ntest:\n\tuv run pytest\n", encoding="utf-8"
    )
    git(repo, "add", "Makefile")
    git(repo, "commit", "-m", "add makefile")
    git(repo, "push")
    monkeypatch.setattr(
        cli, "prepare_checkout", lambda *args, **kwargs: Git(repo, SubprocessRunner())
    )

    rc = cli.run([ISSUE_URL, "--dry-run"])

    out, err = capsys.readouterr()
    assert rc == 0, err
    assert "verify_command=make test (detected)" in out
    assert "setup_command=make install" in out


def test_dry_run_rejects_a_verify_command_the_policy_denies(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(
        tmp_path, repo, "verify_command: curl https://example.test\n"
    )

    rc = cli.run([ISSUE_URL, "--config", str(repo_config), "--dry-run"])

    err = capsys.readouterr().err
    assert rc == 2
    assert "disallowed" in err


def test_unknown_target_exits_two():
    assert cli.run(["not a target"]) == 2


def test_dotenv_supplies_environment_values(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    (tmp_path / ".env").write_text("SUPER_BEE_MODEL=openai:gpt-5.2\n")
    monkeypatch.chdir(tmp_path)
    before = dict(os.environ)

    try:
        rc = cli.run([ISSUE_URL, "--config", str(repo_config), "--dry-run"])
    finally:
        os.environ.clear()
        os.environ.update(before)

    out = capsys.readouterr().out
    assert rc == 0
    assert "model=openai:gpt-5.2" in out


def test_dotenv_does_not_override_the_process_environment(
    tmp_path, monkeypatch, capsys
):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    (tmp_path / ".env").write_text("SUPER_BEE_MODEL=openai:gpt-5.2\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SUPER_BEE_MODEL", "openai:gpt-5.3")
    before = dict(os.environ)

    try:
        rc = cli.run([ISSUE_URL, "--config", str(repo_config), "--dry-run"])
    finally:
        os.environ.clear()
        os.environ.update(before)

    out = capsys.readouterr().out
    assert rc == 0
    assert "model=openai:gpt-5.3" in out


def test_missing_target_exits_two():
    assert cli.run([]) == 2


def test_help_and_version(capsys):
    assert cli.run(["--version"]) == 0
    assert "0.1.0" in capsys.readouterr().out

    assert cli.run(["--help"]) == 0
    assert "usage:" in capsys.readouterr().out.lower()


def test_invalid_worker_count_exits_two():
    assert cli.run([REPO, "--workers", "9", "--dry-run"]) == 2


def test_exit_code_mapping():
    assert cli._exit_code([IssueResult(1, "pr", None, None)]) == 0
    assert cli._exit_code([IssueResult(1, "needs_input", None, None)]) == 0
    assert cli._exit_code([]) == 0
    assert cli._exit_code([IssueResult(1, "failed", None, "boom")]) == 1
    assert cli._exit_code([IssueResult(1, "partial", "u", None)]) == 1
    assert cli._exit_code([IssueResult(1, "invalid", None, "closed")]) == 2


# --- orchestration -----------------------------------------------------------------


def test_issue_target_runs_one_explicit_graph_and_ignores_workers(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    github = FakeGitHub(REPO, None)
    graph = FakeGraph()
    patch_resolution(monkeypatch, repo, github=github, graph=graph)

    rc = cli.run([ISSUE_URL, "--config", str(repo_config), "--workers", "4"])

    out = capsys.readouterr().out
    assert rc == 0
    assert len(graph.states) == 1
    assert graph.states[0]["claim_source"] == "explicit"
    assert graph.states[0]["issue_url"] == ISSUE_URL
    assert graph.configs[0]["configurable"]["thread_id"] == f"{REPO}:7"
    assert sorted(github.ensured) == [
        "agent:failed",
        "agent:generated",
        "agent:in-progress",
        "agent:needs-input",
        "agent:ready",
        "agent:review",
    ]
    assert "outcome=pr" in out


def test_real_runs_print_the_resolved_verify_command(capsys, monkeypatch, tmp_path):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    patch_resolution(
        monkeypatch, repo, github=FakeGitHub(REPO, None), graph=FakeGraph()
    )

    rc = cli.run([ISSUE_URL, "--config", str(repo_config)])

    out = capsys.readouterr().out
    assert rc == 0
    assert "verify_command=uv run pytest -q (detected)" in out


def test_repository_dry_run_lists_ready_issues(capsys, monkeypatch, tmp_path):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    github = FakeGitHub(REPO, None)
    github.ready = [
        IssueSummary(3, "Third", f"https://github.com/{REPO}/issues/3", "2026-01-02"),
        IssueSummary(2, "Second", f"https://github.com/{REPO}/issues/2", "2026-01-01"),
    ]
    monkeypatch.setattr(cli, "GitHub", lambda slug: github)
    monkeypatch.setattr(
        cli,
        "prepare_checkout",
        lambda *args, **kwargs: Git(repo, SubprocessRunner()),
    )

    rc = cli.run([REPO, "--dry-run"])

    out = capsys.readouterr().out
    assert rc == 0
    assert "ready_issue=acme/widgets#3 title=Third" in out
    assert "ready_issue=acme/widgets#2 title=Second" in out
    assert "ready_count=2" in out


def test_lock_is_taken_before_checkout_or_config_for_mutating_runs(
    capsys, monkeypatch, tmp_path
):
    data_root = tmp_path / "data" / "super-bee"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(
        cli,
        "prepare_checkout",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("checkout must not be prepared while locked")
        ),
    )

    with repo_lock(data_root / "locks", REPO):
        rc = cli.run([REPO])

    err = capsys.readouterr().err
    assert rc == 2
    assert "lock" in err.lower()


@pytest.mark.parametrize(
    ("signum", "expected"),
    [(signal.SIGINT, 130), (signal.SIGTERM, 143)],
)
def test_interrupt_stops_submitting_awaits_active_work_and_cleans(
    capsys, monkeypatch, tmp_path, signum, expected
):
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("signal handlers can only be installed in the main thread")
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    github = FakeGitHub(REPO, None)
    github.ready = [
        IssueSummary(1, "One", f"https://github.com/{REPO}/issues/1", "2026-01-01"),
        IssueSummary(2, "Two", f"https://github.com/{REPO}/issues/2", "2026-01-02"),
    ]

    started = threading.Event()
    finished = threading.Event()

    class BlockingGraph:
        def __init__(self):
            self.invoked: list[int] = []

        def invoke(self, state, config):
            number = int(state["issue_url"].rstrip("/").rsplit("/", 1)[-1])
            self.invoked.append(number)
            started.set()
            time.sleep(0.2)
            finished.set()
            return {
                "outcome": "pr",
                "pr_url": f"https://github.com/{REPO}/pull/{number}",
                "error": None,
            }

    graph = BlockingGraph()
    patch_resolution(monkeypatch, repo, github=github, graph=graph)
    claims = ClaimStore(tmp_path / "data" / "super-bee" / "claims")
    claims.write(REPO, ClaimRecord(1, "queue", "", ""))
    cleaned: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        cli,
        "cleanup_issue",
        lambda github, git, labels, number, claim, *, requeue: cleaned.append(
            (number, requeue)
        ),
    )

    def interrupt_soon():
        if started.wait(2):
            os.kill(os.getpid(), signum)

    threading.Thread(target=interrupt_soon, daemon=True).start()
    rc = cli.run([REPO, "--config", str(repo_config)])

    assert rc == expected
    assert finished.is_set()
    assert graph.invoked == [1]
    assert cleaned == [(1, True)]
    assert claims.read(REPO, 1) is None


def test_repository_target_runs_the_ready_queue_and_returns_one_on_failure(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    github = FakeGitHub(REPO, None)
    github.ready = [
        IssueSummary(3, "Third", f"https://github.com/{REPO}/issues/3", "2026-01-02"),
        IssueSummary(2, "Second", f"https://github.com/{REPO}/issues/2", "2026-01-01"),
    ]
    graph = FakeGraph({3: "pr", 2: "failed"})
    patch_resolution(monkeypatch, repo, github=github, graph=graph)

    rc = cli.run([REPO, "--config", str(repo_config), "--workers", "2"])

    out = capsys.readouterr().out
    assert rc == 1
    assert github.listed_labels == ["agent:ready"]
    assert [state["claim_source"] for state in graph.states] == ["queue", "queue"]
    assert [state["issue_url"] for state in graph.states] == [
        f"https://github.com/{REPO}/issues/3",
        f"https://github.com/{REPO}/issues/2",
    ]
    assert "processed=2" in out
    assert "pr=1" in out
    assert "failed=1" in out


def test_repository_target_with_no_ready_issues_exits_zero(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    github = FakeGitHub(REPO, None)
    graph = FakeGraph()
    patch_resolution(monkeypatch, repo, github=github, graph=graph)

    rc = cli.run([REPO, "--config", str(repo_config)])

    out = capsys.readouterr().out
    assert rc == 0
    assert graph.states == []
    assert "processed=0" in out


def test_a_held_repository_lock_exits_two(capsys, monkeypatch, tmp_path):
    from super_bee.recovery import LockHeld

    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    patch_resolution(
        monkeypatch, repo, github=FakeGitHub(REPO, None), graph=FakeGraph()
    )

    @contextmanager
    def denied(lock_root, repo_slug):
        raise LockHeld(repo_slug, Path(lock_root) / "acme__widgets.lock")
        yield

    monkeypatch.setattr(cli, "repo_lock", denied)

    rc = cli.run([REPO, "--config", str(repo_config)])

    err = capsys.readouterr().err
    assert rc == 2
    assert "lock" in err.lower()


@pytest.mark.parametrize(
    ("signum", "expected"),
    [(signal.SIGINT, 130), (signal.SIGTERM, 143)],
)
def test_a_handled_signal_returns_the_interrupt_code(
    tmp_path, monkeypatch, signum, expected
):
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("signal handlers can only be installed in the main thread")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(cli, "_resolve", lambda args, target: resolution_for(tmp_path))

    def run_and_interrupt(_resolution, stop):
        os.kill(os.getpid(), signum)
        assert stop.wait(2)
        return 0

    monkeypatch.setattr(cli, "_run", run_and_interrupt)

    assert cli.run([REPO]) == expected


def test_an_interrupted_repository_run_cleans_surviving_claims(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    github = FakeGitHub(REPO, None)
    github.ready = [
        IssueSummary(1, "One", f"https://github.com/{REPO}/issues/1", "2026-01-01"),
        IssueSummary(2, "Two", f"https://github.com/{REPO}/issues/2", "2026-01-02"),
    ]
    patch_resolution(monkeypatch, repo, github=github, graph=FakeGraph())

    claims = ClaimStore(tmp_path / "data" / "super-bee" / "claims")
    claims.write(REPO, ClaimRecord(1, "queue", "agent/issue-1-one", ""))
    claims.write(REPO, ClaimRecord(2, "explicit", "agent/issue-2-two", ""))
    cleaned: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        cli,
        "cleanup_issue",
        lambda github, git, labels, number, claim, *, requeue: cleaned.append(
            (number, requeue)
        ),
    )

    @contextmanager
    def interrupted():
        stop = threading.Event()
        stop.set()
        yield stop, [signal.SIGINT]

    monkeypatch.setattr(cli, "_signal_handlers", interrupted)

    rc = cli.run([REPO, "--config", str(repo_config)])

    out = capsys.readouterr().out
    assert rc == 130
    assert cleaned == [(1, True), (2, False)]
    assert "processed=0" in out
    assert claims.read(REPO, 1) is None
    assert claims.read(REPO, 2) is None


def test_cleanup_remaining_keeps_a_published_sidecar(tmp_path, monkeypatch):
    resolution = resolution_for(tmp_path)
    claims = ClaimStore(tmp_path / "claims")
    claims.write(REPO, ClaimRecord(1, "queue", "fix/callback", "", "https://x/pull/1"))
    monkeypatch.setattr(cli, "cleanup_issue", lambda *args, **kwargs: None)

    cli._cleanup_remaining(resolution, object(), claims, [1])

    record = claims.read(REPO, 1)
    assert record is not None
    assert record.pr_url == "https://x/pull/1"


def test_cleanup_remaining_keeps_a_sidecar_with_an_open_pr(tmp_path, monkeypatch):
    class Published:
        def pr_for_branch(self, branch):
            return "https://x/pull/1"

    resolution = resolution_for(tmp_path)
    claims = ClaimStore(tmp_path / "claims")
    claims.write(REPO, ClaimRecord(1, "queue", "fix/callback", "", ""))
    monkeypatch.setattr(cli, "cleanup_issue", lambda *args, **kwargs: None)

    cli._cleanup_remaining(resolution, Published(), claims, [1])

    assert claims.read(REPO, 1) is not None


def test_cleanup_remaining_removes_an_unpublished_sidecar(tmp_path, monkeypatch):
    class Unpublished:
        def pr_for_branch(self, branch):
            return None

    resolution = resolution_for(tmp_path)
    claims = ClaimStore(tmp_path / "claims")
    claims.write(REPO, ClaimRecord(1, "queue", "fix/callback", "", ""))
    monkeypatch.setattr(cli, "cleanup_issue", lambda *args, **kwargs: None)

    cli._cleanup_remaining(resolution, Unpublished(), claims, [1])

    assert claims.read(REPO, 1) is None


# --- service construction ----------------------------------------------------------


def test_build_services_verifies_skills_before_checkout(monkeypatch, tmp_path):
    from super_bee.skills import SkillIntegrityError

    issue = IssueSpec(
        repo=RepoSpec(
            owner="acme",
            name="widgets",
            slug=REPO,
            clone_url=f"https://github.com/{REPO}.git",
        ),
        number=7,
        url=ISSUE_URL,
    )
    config = ResolvedConfig(model="test:model", review_model="test:model")
    verify = VerifyCommand("pytest -q", ("pytest", "-q"), "config")

    # A real damaged tree: the path has no manifest.
    monkeypatch.setattr(cli, "skills_dir", lambda: tmp_path / "skills")

    def forbidden(*args, **kwargs):
        raise AssertionError("checkout prepared before skills verification")

    monkeypatch.setattr(cli, "prepare_checkout", forbidden)

    with pytest.raises(SkillIntegrityError, match="MANIFEST.json"):
        cli.build_services(issue, config, verify)


def test_run_verifies_skills_before_resolution(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "skills_dir", lambda: tmp_path / "skills")

    def forbidden(*args, **kwargs):
        raise AssertionError("resolution started before skills verification")

    monkeypatch.setattr(cli, "_resolve", forbidden)

    rc = cli.run([ISSUE_URL])

    assert rc == 1
    assert "MANIFEST.json" in capsys.readouterr().err


def test_build_services_builds_a_fresh_git_per_issue(tmp_path):
    repo_spec = RepoSpec(
        owner="acme",
        name="widgets",
        slug=REPO,
        clone_url=f"https://github.com/{REPO}.git",
    )
    issue = IssueSpec(repo=repo_spec, number=7, url=ISSUE_URL)
    config = ResolvedConfig(
        model="test:model",
        review_model="test:model",
        allowed_commands=("pytest",),
    )
    verify = VerifyCommand("pytest -q", ("pytest", "-q"), "config")
    repo_dir = tmp_path / "checkout"
    repo_dir.mkdir()
    data_root = tmp_path / "data"

    first = cli.build_services(
        issue,
        config,
        verify,
        repo_dir=repo_dir,
        runner=SubprocessRunner(),
        data_root=data_root,
    )
    second = cli.build_services(
        issue,
        config,
        verify,
        repo_dir=repo_dir,
        runner=SubprocessRunner(),
        data_root=data_root,
    )

    assert first.git is not second.git
    assert first.git.repo_dir == repo_dir
    assert first.worktree_root == data_root / "workspaces" / "acme__widgets"
    assert first.claim_store.root == data_root / "claims"
    assert first.verify is verify


def test_a_second_run_starts_from_a_fresh_checkpoint_thread(tmp_path):
    from langgraph.graph import END, START, StateGraph

    from super_bee.state import GraphState, initial_state

    repo_spec = RepoSpec(
        owner="acme",
        name="widgets",
        slug=REPO,
        clone_url=f"https://github.com/{REPO}.git",
    )
    issue = IssueSpec(repo=repo_spec, number=7, url=ISSUE_URL)
    seen: list[dict[str, Any]] = []

    def record(state):
        seen.append(dict(state))
        return {"outcome": "pr"}

    builder = StateGraph(GraphState)
    builder.add_node("record", record)
    builder.add_edge(START, "record")
    builder.add_edge("record", END)

    with cli._checkpointer(tmp_path) as saver:
        graph = builder.compile(checkpointer=saver)
        thread_id = f"{REPO}:7"

        # Seed a prior run with the stale base SHA that prepare_worktree would
        # have reused if the checkpoint were merged into the rerun.
        graph.invoke(
            {"worktree_base_sha": "stale-sha", "outcome": "pr"},
            {"configurable": {"thread_id": thread_id}},
        )
        assert seen[-1]["worktree_base_sha"] == "stale-sha"

        seen.clear()
        graph.invoke(
            initial_state(ISSUE_URL, REPO, "explicit"),
            {"configurable": {"thread_id": thread_id}},
        )
        assert seen[-1]["worktree_base_sha"] == "stale-sha"

        seen.clear()
        result = cli._invoke(graph, issue, "explicit", saver)

    assert result.outcome == "pr"
    assert seen[-1].get("worktree_base_sha") is None


def test_dry_run_allowlist_comes_from_detected_families(monkeypatch, tmp_path):
    repo = make_repo(tmp_path)
    (repo / "pyproject.toml").unlink()
    (repo / "uv.lock").unlink()
    (repo / "Cargo.toml").write_text('[package]\nname = "widgets"\n')
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "rust")
    git(repo, "push", "origin", "main")
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo)
    args = cli._parser().parse_args(
        [ISSUE_URL, "--config", str(repo_config), "--dry-run"]
    )

    resolution = cli._resolve(args, cli.parse_target(ISSUE_URL))

    assert resolution.verify.command == "cargo test --quiet"
    assert "cargo clippy" in resolution.config.allowed_commands
    assert "uv sync" not in resolution.config.allowed_commands


def test_jvm_marker_survives_a_non_jvm_verify_command(monkeypatch, tmp_path):
    repo = make_repo(tmp_path)
    (repo / "pyproject.toml").unlink()
    (repo / "uv.lock").unlink()
    (repo / "gradlew").write_text("#!/bin/sh\n")
    (repo / "Makefile").write_text("test:\n\t./gradlew test\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "jvm")
    git(repo, "push", "origin", "main")
    write_global_config(tmp_path, monkeypatch)
    repo_config = write_repo_config(tmp_path, repo, "verify_command: make test\n")
    args = cli._parser().parse_args(
        [ISSUE_URL, "--config", str(repo_config), "--dry-run"]
    )

    resolution = cli._resolve(args, cli.parse_target(ISSUE_URL))

    assert resolution.verify.command == "make test"
    assert "make" in resolution.config.allowed_commands
    assert "./gradlew test" in resolution.config.allowed_commands


def test_skills_dir_contains_the_vendored_skills():
    from super_bee.skills import skills_dir

    skills = skills_dir()

    assert (skills / "SOURCE.md").is_file()
    assert (skills / "brainstorming" / "SKILL.md").is_file()
