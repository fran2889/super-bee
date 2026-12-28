# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""The single, allowlisted command surface exposed to the implementation agent.

Commands are parsed into argv and never run through a shell. A command must
start with an allowlisted prefix, and argv tokens that could reach the network
or a remote repository are rejected outright.
"""

from __future__ import annotations

import atexit
import os
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from langchain_core.tools import BaseTool, StructuredTool, tool

from super_bee.commands import CommandRunner, git_env
from super_bee.errors import SuperBeeError
from super_bee.github import GitHub

_OUTPUT_TAIL_CHARS = 8_000
_DIFF_MAX_CHARS = 20_000
_DIFF_TRUNCATION_MARKER = "\n\n[diff truncated: only the tail is shown]\n"
_DENIED_TOKENS = frozenset({"git", "gh", "ssh", "scp", "curl", "wget"})
_SHELL_METACHARACTERS = (";", "&", "|", ">", "<", "\n", "\r")
_STRIPPED_ENV_KEYS = ("GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK")


class CommandRejected(SuperBeeError):
    """Raised when a command violates the command policy."""


@dataclass(frozen=True, slots=True)
class CommandPolicy:
    """The argv prefixes an agent may run and how long each command may take."""

    allowed_prefixes: tuple[tuple[str, ...], ...]
    timeout_seconds: int = 600

    @classmethod
    def from_commands(cls, commands: Sequence[str]) -> CommandPolicy:
        """Build a policy from human-readable command prefixes."""
        prefixes: list[tuple[str, ...]] = []
        for command in commands:
            try:
                tokens = tuple(shlex.split(command))
            except ValueError as exc:
                raise CommandRejected(
                    f"invalid command prefix {command!r}: {exc}"
                ) from exc
            if not tokens:
                raise CommandRejected(f"command prefix must not be empty: {command!r}")
            prefixes.append(tokens)
        return cls(tuple(prefixes))

    def validate(self, argv: Sequence[str]) -> None:
        """Raise :class:`CommandRejected` unless ``argv`` satisfies the policy.

        Matching is token-prefix based: every token of one allowed prefix must
        equal the corresponding token of ``argv`` in order.
        """
        tokens = tuple(argv)
        if not tokens:
            raise CommandRejected("command must not be empty")

        denied = sorted(_DENIED_TOKENS.intersection(tokens))
        if denied:
            raise CommandRejected(
                f"command contains a disallowed token: {', '.join(denied)}"
            )

        for token in tokens:
            if any(char in token for char in _SHELL_METACHARACTERS):
                raise CommandRejected(
                    f"command token {token!r} contains shell syntax; "
                    "commands run without a shell"
                )

        if not any(tokens[: len(prefix)] == prefix for prefix in self.allowed_prefixes):
            raise CommandRejected(f"command is not allowlisted: {' '.join(tokens)}")


@lru_cache(maxsize=1)
def _gh_config_dir() -> str:
    """Return a process-wide, empty directory to keep ``gh`` from finding auth."""
    path = tempfile.mkdtemp(prefix="super-bee-gh-")
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path


def sanitized_env(base: Mapping[str, str]) -> dict[str, str]:
    """Return ``base`` without credentials or git repository redirections.

    Non-interactive git and gh settings are added to the result.
    """
    env = {
        key: value
        for key, value in git_env(base).items()
        if key not in _STRIPPED_ENV_KEYS
    }
    env["GH_CONFIG_DIR"] = _gh_config_dir()
    env["GIT_SSH_COMMAND"] = "/bin/false"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _output_tail(text: str) -> str:
    return text[-_OUTPUT_TAIL_CHARS:]


def _bounded_diff(text: str) -> str:
    """Return ``text`` whole, or its tail plus a truncation marker.

    A truncated diff is capped at ``_DIFF_MAX_CHARS`` characters including the
    marker, so a large review never overruns the caller's context budget.
    """
    if len(text) <= _DIFF_MAX_CHARS:
        return text
    keep = _DIFF_MAX_CHARS - len(_DIFF_TRUNCATION_MARKER)
    return text[-keep:] + _DIFF_TRUNCATION_MARKER


def _partial_output(exc: subprocess.TimeoutExpired) -> str:
    """Return any stdout/stderr captured before a command timed out."""
    parts: list[str] = []
    for stream in (exc.stdout, exc.stderr):
        if stream is None:
            continue
        # subprocess is called with text=True, so the type is str at runtime,
        # but TimeoutExpired is typed for the bytes case.
        if isinstance(stream, bytes):  # pyright: ignore[reportUnnecessaryIsInstance]
            stream = stream.decode(errors="replace")
        parts.append(stream)
    return "".join(parts)


class _CallableStructuredTool(StructuredTool):
    """A LangChain tool that can also be called directly with its input.

    ``make_run_command_tool`` must return ``Callable[[str], str]`` while still
    handing a regular tool to the agent framework. ``StructuredTool`` is not
    itself callable in langchain-core 1.x, so this subclass restores the direct-
    call contract on top of the normal ``invoke`` behaviour.
    """

    def __call__(self, command: str) -> str:
        return self.invoke(command)


def make_run_command_tool(
    worktree: Path,
    policy: CommandPolicy,
    runner: CommandRunner,
) -> Callable[[str], str]:
    """Return a tool that runs one allowlisted command inside ``worktree``."""

    @tool
    def run_command(command: str) -> str:
        """Run one allowlisted build or test command in the worktree.

        Use this after changing code to run the repository's tests, lint, or
        build, and again after fixing review feedback. Pass a single plain
        command string such as ``uv run pytest -q``. Shell operators are not
        supported and commands must start with an allowlisted prefix.

        Read the result string: it starts with ``exit_code=`` (``rejected``,
        ``timeout``, or ``127`` when no process could start) and then carries
        the final 8,000 characters of output, so failures never abort the run.
        """
        try:
            try:
                argv = tuple(shlex.split(command))
            except ValueError as exc:
                raise CommandRejected(f"invalid command {command!r}: {exc}") from exc

            policy.validate(argv)
            result = runner.run(
                argv,
                cwd=worktree,
                env=sanitized_env(os.environ),
                timeout=policy.timeout_seconds,
                check=False,
            )
        except CommandRejected as exc:
            return f"exit_code=rejected\n{exc}"
        except subprocess.TimeoutExpired as exc:
            return f"exit_code=timeout\n{_output_tail(_partial_output(exc))}"
        except OSError as exc:
            message = str(exc) or type(exc).__name__
            return f"exit_code=127\n{message}"

        combined = result.stdout + result.stderr
        return f"exit_code={result.returncode}\n{_output_tail(combined)}"

    return _CallableStructuredTool(**run_command.model_dump())


def make_worktree_diff_tool(read_diff: Callable[[], str]) -> BaseTool:
    """Return a no-argument, read-only tool exposing the work in progress.

    ``read_diff`` is called with no arguments on every invocation, so the
    controller always sees the current working-tree diff rather than a snapshot
    captured when the tool was built. The tool never edits, commits, or pushes.
    """

    @tool
    def worktree_diff() -> str:
        """Read the diff of the worktree against the base commit.

        Use this to review every change made so far, including files that are
        not yet committed or tracked. The tool takes no arguments and returns
        the complete diff, or a bounded tail with a truncation marker when the
        diff is longer than 20,000 characters.
        """
        return _bounded_diff(read_diff())

    return worktree_diff


def make_open_pull_request_tool(
    github: GitHub,
    *,
    branch: str,
    base: str,
    labels: Sequence[str],
    on_created: Callable[[str], None] | None = None,
) -> BaseTool:
    """Return a tool that opens the pull request for ``branch``.

    The tool validates nothing about the title or body: those follow the
    repository's guidance, which the agent reads. ``on_created`` receives the
    URL as soon as creation succeeds, so the harness can record it before any
    later step can fail.
    """

    @tool
    def open_pull_request(title: str, body: str) -> str:
        """Open the pull request for the current branch.

        Pass the title and body you wrote from the repository's template and
        guidance. Returns the pull request URL, or an ``error:`` string the
        caller can correct and retry.
        """
        try:
            url = github.create_pr(
                title=title,
                body=body,
                branch=branch,
                base=base,
                labels=labels,
            )
        except SuperBeeError as exc:
            return f"error: {exc}"
        if on_created is not None:
            on_created(url)
        return url

    return open_pull_request


def make_recent_pull_requests_tool(
    github: GitHub,
    *,
    exclude_labels: Sequence[str],
) -> BaseTool:
    """Return a read-only tool with recent merged PRs as style examples."""

    @tool
    def recent_merged_pull_requests(limit: int = 3) -> str:
        """Read recent merged pull requests to see the repository's style.

        Returns up to five examples, excluding super-bee's own pull requests.
        """
        pulls = github.recent_merged_pulls(
            max(1, min(limit, 5)), exclude_labels=exclude_labels
        )
        if not pulls:
            return "(no examples available)"
        return "\n\n".join(
            f"#{pull.number} {pull.title}\n\n{pull.body}" for pull in pulls
        )

    return recent_merged_pull_requests
