"""The single, allowlisted command surface exposed to the implementation agent.

Commands are parsed into argv and never run through a shell. A command must
start with an allowlisted prefix, and argv tokens that could reach the network
or a remote repository are rejected outright.
"""

from __future__ import annotations

import os
import shlex
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from langchain_core.tools import StructuredTool, tool

from coder_bee.commands import CommandRunner
from coder_bee.errors import CoderBeeError

_OUTPUT_TAIL_CHARS = 8_000
_DENIED_TOKENS = frozenset({"git", "gh", "ssh", "scp", "curl", "wget"})
_SHELL_METACHARACTERS = (";", "&", "|", ">", "<", "\n", "\r")
_STRIPPED_ENV_KEYS = ("GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK")


class CommandRejected(CoderBeeError):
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
            raise CommandRejected(
                f"command is not allowlisted: {' '.join(tokens)}"
            )


@lru_cache(maxsize=1)
def _gh_config_dir() -> str:
    """Return a process-wide, empty directory to keep ``gh`` from finding auth."""
    return tempfile.mkdtemp(prefix="coder-bee-gh-")


def sanitized_env(base: Mapping[str, str]) -> dict[str, str]:
    """Return ``base`` without credentials and with non-interactive git/gh settings."""
    env = {
        key: value
        for key, value in base.items()
        if key not in _STRIPPED_ENV_KEYS
    }
    env["GH_CONFIG_DIR"] = _gh_config_dir()
    env["GIT_SSH_COMMAND"] = "/bin/false"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


class _CallableStructuredTool(StructuredTool):
    """A LangChain tool that can also be called directly with its input.

    ``make_run_command_tool`` must return ``Callable[[str], str]`` while still
    handing a regular tool to the agent framework. ``StructuredTool`` is not
    itself callable in langchain-core 1.x, so this subclass restores the
    direct-call contract on top of the normal ``invoke`` behaviour.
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
        supported, commands must start with an allowlisted prefix, and the
        output is limited to the final 8,000 characters.
        """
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
        combined = result.stdout + result.stderr
        return f"exit_code={result.returncode}\n{combined[-_OUTPUT_TAIL_CHARS:]}"

    return _CallableStructuredTool(**run_command.model_dump())
