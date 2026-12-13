# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

import subprocess
from pathlib import Path
from typing import Any

import pytest
from langchain_core.tools import StructuredTool

from super_bee.commands import CommandResult
from super_bee.github import GitHubError, PullRequestSummary
from super_bee.tools import (
    CommandPolicy,
    CommandRejected,
    make_open_pull_request_tool,
    make_recent_pull_requests_tool,
    make_run_command_tool,
    make_worktree_diff_tool,
    sanitized_env,
)


class R:
    def __init__(self):
        self.kw: Any = None
        self.argv: Any = None

    def run(self, argv, **kw):
        self.argv = tuple(argv)
        self.kw = kw
        return CommandResult(tuple(argv), 0, "ok", "")


def test_allows_prefix_and_rejects_git_anywhere():
    p = CommandPolicy.from_commands(["uv run pytest"])
    p.validate(["uv", "run", "pytest", "-q"])
    with pytest.raises(CommandRejected):
        p.validate(["git", "push"])
    with pytest.raises(CommandRejected):
        p.validate(["uv", "run", "git", "push"])
    with pytest.raises(CommandRejected):
        p.validate(["pytest", "&&", "rm"])


def test_prefix_matching_is_by_token_not_substring():
    p = CommandPolicy.from_commands(["uv run pytest"])
    p.validate(["uv", "run", "pytest", "-q"])
    for argv in (["uvx", "run", "pytest"], ["uv", "run", "pytestx"], ["uv"]):
        with pytest.raises(CommandRejected):
            p.validate(argv)


@pytest.mark.parametrize("token", ["git", "gh", "ssh", "scp", "curl", "wget"])
def test_rejects_denied_token_anywhere_in_argv(token):
    p = CommandPolicy.from_commands(["pytest"])
    with pytest.raises(CommandRejected):
        p.validate(["pytest", token])


def test_rejects_empty_and_shell_syntax():
    p = CommandPolicy.from_commands(["pytest"])
    with pytest.raises(CommandRejected):
        p.validate([])
    for argv in (["pytest", "&&", "rm"], ["pytest", ";", "rm"], ["pytest", "|", "rm"]):
        with pytest.raises(CommandRejected):
            p.validate(argv)


def test_from_commands_rejects_empty_and_invalid_quoting():
    with pytest.raises(CommandRejected):
        CommandPolicy.from_commands([""])
    with pytest.raises(CommandRejected):
        CommandPolicy.from_commands(["python -c 'unterminated"])


def test_env_is_sanitized():
    env = sanitized_env({"GH_TOKEN": "x", "SSH_AUTH_SOCK": "y", "PATH": "/bin"})
    assert "GH_TOKEN" not in env and "SSH_AUTH_SOCK" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_SSH_COMMAND"] == "/bin/false"


def test_env_strips_github_token_and_sets_empty_gh_config_dir():
    env = sanitized_env({"GITHUB_TOKEN": "x", "GH_CONFIG_DIR": "/bad", "PATH": "/bin"})
    assert "GITHUB_TOKEN" not in env
    assert env["PATH"] == "/bin"
    assert env["GH_CONFIG_DIR"] != "/bad"
    gh_dir = Path(env["GH_CONFIG_DIR"])
    assert gh_dir.is_dir()
    assert list(gh_dir.iterdir()) == []


def test_env_reuses_one_gh_config_dir():
    first = sanitized_env({})["GH_CONFIG_DIR"]
    second = sanitized_env({})["GH_CONFIG_DIR"]
    assert first == second
    assert Path(first).is_dir()


def test_tool_runs_in_worktree(tmp_path):
    r = R()
    tool = make_run_command_tool(tmp_path, CommandPolicy.from_commands(["pytest"]), r)
    out = tool("pytest -q")
    assert "ok" in out and r.kw["cwd"] == tmp_path


def test_tool_passes_sanitized_env_and_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "secret")
    r = R()
    tool = make_run_command_tool(tmp_path, CommandPolicy.from_commands(["pytest"]), r)
    tool("pytest -q")
    assert r.argv == ("pytest", "-q")
    assert r.kw["check"] is False
    assert r.kw["timeout"] == 600
    assert "GH_TOKEN" not in r.kw["env"]
    assert r.kw["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_tool_uses_custom_timeout(tmp_path):
    r = R()
    policy = CommandPolicy((("pytest",),), timeout_seconds=5)
    make_run_command_tool(tmp_path, policy, r)("pytest")
    assert r.kw["timeout"] == 5


def test_tool_returns_exit_code_and_combined_output(tmp_path):
    class FailingR:
        def run(self, argv, **kw):
            return CommandResult(tuple(argv), 2, "stdout text", "stderr text")

    tool = make_run_command_tool(
        tmp_path, CommandPolicy.from_commands(["pytest"]), FailingR()
    )
    out = tool("pytest")
    assert out.startswith("exit_code=2")
    assert "stdout text" in out and "stderr text" in out


def test_tool_truncates_output_to_last_8000_characters(tmp_path):
    class LongR:
        def run(self, argv, **kw):
            return CommandResult(tuple(argv), 0, "a" * 9000 + "END", "")

    tool = make_run_command_tool(
        tmp_path, CommandPolicy.from_commands(["pytest"]), LongR()
    )
    _, _, output = tool("pytest").partition("\n")
    assert len(output) == 8000
    assert output.endswith("END")


def test_tool_is_callable_langchain_tool(tmp_path):
    tool = make_run_command_tool(tmp_path, CommandPolicy.from_commands(["pytest"]), R())
    direct = tool("pytest -q")
    assert isinstance(tool, StructuredTool)
    assert tool.name == "run_command"
    assert "test" in tool.description.lower()
    assert tool.invoke("pytest -q") == direct


def test_tool_returns_rejection_string_without_running(tmp_path):
    r = R()
    tool = make_run_command_tool(tmp_path, CommandPolicy.from_commands(["pytest"]), r)
    out = tool("git push")
    assert out.startswith("exit_code=rejected")
    assert "git" in out
    assert r.kw is None


def test_tool_returns_timeout_with_partial_output(tmp_path):
    class TimeoutR:
        def run(self, argv, **kw):
            raise subprocess.TimeoutExpired(
                tuple(argv),
                kw["timeout"],
                output="partial stdout",
                stderr="partial stderr",
            )

    tool = make_run_command_tool(
        tmp_path, CommandPolicy.from_commands(["pytest"]), TimeoutR()
    )
    out = tool("pytest -q")
    assert out.startswith("exit_code=timeout")
    assert "partial stdout" in out and "partial stderr" in out


def test_tool_returns_127_for_missing_binary(tmp_path):
    class MissingR:
        def run(self, argv, **kw):
            raise FileNotFoundError("no such binary: pytest")

    tool = make_run_command_tool(
        tmp_path, CommandPolicy.from_commands(["pytest"]), MissingR()
    )
    out = tool("pytest -q")
    assert out.startswith("exit_code=127")
    assert "no such binary: pytest" in out


class StubGitHub:
    def __init__(self):
        self.created = []
        self.pulls = []
        self.recent_limit = None
        self.excluded = ()

    def create_pr(self, *, title, body, branch, base, labels=()):
        self.created.append((title, body, branch, base, tuple(labels)))
        return "https://x/pull/1"

    def recent_merged_pulls(self, limit, *, exclude_labels=()):
        self.recent_limit = limit
        self.excluded = tuple(exclude_labels)
        return self.pulls[:limit]


def test_open_pull_request_passes_the_text_through(monkeypatch):
    github = StubGitHub()
    tool = make_open_pull_request_tool(
        github, branch="fix/callback", base="main", labels=("agent:generated",)
    )

    url = tool.invoke({"title": "anything: at all", "body": "no template"})

    assert url == "https://x/pull/1"
    assert github.created == [
        (
            "anything: at all",
            "no template",
            "fix/callback",
            "main",
            ("agent:generated",),
        )
    ]


def test_open_pull_request_reports_the_created_url(monkeypatch):
    github = StubGitHub()
    seen = []
    tool = make_open_pull_request_tool(
        github,
        branch="fix/callback",
        base="main",
        labels=(),
        on_created=seen.append,
    )

    url = tool.invoke({"title": "t", "body": "b"})

    assert seen == [url]


def test_open_pull_request_returns_a_github_error_as_text(monkeypatch):
    github = StubGitHub()

    def boom(**kwargs):
        raise GitHubError("label not found")

    github.create_pr = boom
    tool = make_open_pull_request_tool(
        github, branch="fix/callback", base="main", labels=()
    )

    assert tool.invoke({"title": "t", "body": "b"}) == "error: label not found"


def test_recent_pull_requests_formats_and_caps_the_examples(monkeypatch):
    github = StubGitHub()
    github.pulls = [
        PullRequestSummary(number=8, title="test: tidy", body="Body 8"),
        PullRequestSummary(number=7, title="docs: rules", body="Body 7"),
    ]
    tool = make_recent_pull_requests_tool(github, exclude_labels=("agent:generated",))

    text = tool.invoke({"limit": 99})

    assert "#8 test: tidy" in text
    assert "Body 7" in text
    assert github.recent_limit == 5
    assert github.excluded == ("agent:generated",)


def test_worktree_diff_tool_returns_a_bounded_diff():
    tool = make_worktree_diff_tool(lambda: "diff --git a/a.txt b/a.txt\n")
    assert tool.name == "worktree_diff"
    assert "diff --git" in tool.invoke({})


def test_worktree_diff_tool_truncates_a_long_diff():
    tool = make_worktree_diff_tool(lambda: "a" * 30_000 + "END")

    out = tool.invoke({})

    assert len(out) == 20_000
    assert "END" in out
    assert "truncated" in out


def test_worktree_diff_tool_leaves_a_short_diff_alone():
    diff = "diff --git a/a.txt b/a.txt\n"
    tool = make_worktree_diff_tool(lambda: diff)

    assert tool.invoke({}) == diff


_GIT_REDIRECTIONS = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CEILING_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_NAMESPACE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
    "GIT_WORK_TREE",
)


@pytest.mark.parametrize("name", _GIT_REDIRECTIONS)
def test_env_strips_git_repository_redirections(name):
    env = sanitized_env({name: "inherited", "PATH": "/bin"})
    assert name not in env
    assert env["PATH"] == "/bin"


def test_env_keeps_non_redirection_git_settings():
    env = sanitized_env({"GIT_CONFIG_GLOBAL": "/tmp/gitconfig"})
    assert env["GIT_CONFIG_GLOBAL"] == "/tmp/gitconfig"
