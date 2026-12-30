# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Subprocess command execution behind a small, testable interface."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from super_bee.errors import SuperBeeError

_REPOSITORY_ENV_VARS = (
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


def git_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return ``base`` without git's repository-redirection variables.

    A git hook exports variables such as ``GIT_DIR`` to its children, and a
    child's ``-C`` or ``cwd`` does not override them. Removing the names here
    keeps the repository named by the caller authoritative. ``base`` defaults to
    the process environment and is never mutated.
    """
    source = os.environ if base is None else base
    return {
        key: value
        for key, value in source.items()
        if key.upper() not in _REPOSITORY_ENV_VARS
    }


@dataclass(frozen=True, slots=True)
class CommandResult:
    """The captured outcome of a command."""

    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def output(self) -> str:
        """Return captured stdout, falling back to stderr, without trailing
        whitespace."""
        return self.stdout.strip() or self.stderr.strip()


class CommandError(SuperBeeError):
    """Raised when a command exits non-zero and ``check`` was requested."""

    def __init__(self, result: CommandResult):
        """Record the failed command result for callers and error output."""
        self.result = result
        detail = result.stderr.strip() or result.stdout.strip()
        message = (
            f"command failed with exit code {result.returncode}: "
            f"{' '.join(result.argv)}"
        )
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


@runtime_checkable
class CommandRunner(Protocol):
    """Runs an argv command and captures its output."""

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
        input: str | None = None,
        check: bool = True,
    ) -> CommandResult:
        """Run ``argv`` and return its captured result."""
        ...


class SubprocessRunner:
    """A :class:`CommandRunner` backed by :func:`subprocess.run`."""

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
        input: str | None = None,
        check: bool = True,
    ) -> CommandResult:
        """Run ``argv`` with captured text streams and optional failure checking."""
        command = tuple(argv)
        completed = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            timeout=timeout,
            input=input,
            text=True,
            capture_output=True,
            check=False,
            shell=False,
        )
        result = CommandResult(
            argv=command,
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )
        if check and result.returncode != 0:
            raise CommandError(result)
        return result
