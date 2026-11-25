"""Resolution of the repository verification command.

The command is either configured explicitly (repo-scope ``verify_command``)
or auto-detected from the base checkout. Detection never guesses between
several candidates: zero or multiple candidates is an error the user fixes by
setting ``verify_command``.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

_FORBIDDEN_CHARACTERS = (";", "&", "|", ">", "<", "\n", "\r")
_PYTEST_MARKERS = ("pytest.ini", "tox.ini", "conftest.py")
_TEST_TARGET_RE = re.compile(r"(?m)^test\s*:")
_PYTEST_RE = re.compile(r"\bpytest\b")


@dataclass(frozen=True, slots=True)
class VerifyCommand:
    """A resolved verification command and the argv it runs as."""

    command: str
    argv: tuple[str, ...]
    source: Literal["config", "detected"]


class VerifyError(ValueError):
    """Raised when no single verification command can be resolved.

    ``candidates`` lists the commands detection found, so callers can report
    why resolution failed.
    """

    def __init__(self, message: str, candidates: tuple[str, ...] = ()):
        self.candidates = candidates
        super().__init__(message)


def resolve_verify_command(configured: str | None, repo_root: Path) -> VerifyCommand:
    """Resolve the verification command for ``repo_root``.

    An explicit ``configured`` command always wins over detection. Otherwise
    the repository is inspected; exactly one detection candidate is required.
    Raises :class:`VerifyError` for invalid commands, no candidate, or several
    candidates.
    """
    if configured is not None:
        command = configured.strip()
        return VerifyCommand(
            command=command, argv=_parse(command, "configured"), source="config"
        )

    candidates = _detect(Path(repo_root))
    if not candidates:
        raise VerifyError(
            f"no verify command detected in {repo_root}: "
            "set verify_command in .coder-bee.yml"
        )
    if len(candidates) > 1:
        listed = ", ".join(candidates)
        raise VerifyError(
            f"ambiguous verify command in {repo_root}: found {listed}; "
            "set verify_command in .coder-bee.yml",
            tuple(candidates),
        )

    command = candidates[0]
    return VerifyCommand(
        command=command,
        argv=_parse(command, "detected"),
        source="detected",
    )


def _parse(command: str, origin: str) -> tuple[str, ...]:
    """Split a command with shlex and reject shell syntax."""
    try:
        argv = tuple(shlex.split(command))
    except ValueError as exc:
        raise VerifyError(
            f"invalid {origin} verify command {command!r}: {exc}"
        ) from exc

    if not argv:
        raise VerifyError(f"{origin} verify command must not be empty")

    for token in argv:
        if any(char in token for char in _FORBIDDEN_CHARACTERS):
            raise VerifyError(
                f"{origin} verify command {command!r} contains shell syntax "
                f"in token {token!r}; it runs without a shell"
            )
    return argv


def _detect(repo_root: Path) -> list[str]:
    """Return the verification command candidates found in ``repo_root``."""
    candidates: list[str] = []

    pytest_command = _detect_pytest(repo_root)
    if pytest_command is not None:
        candidates.append(pytest_command)

    if _has_package_test_script(repo_root / "package.json"):
        candidates.append("npm test")

    if (repo_root / "Cargo.toml").is_file():
        candidates.append("cargo test --quiet")

    if (repo_root / "go.mod").is_file():
        candidates.append("go test ./...")

    makefile = _read_text(repo_root / "Makefile")
    if makefile is not None and _TEST_TARGET_RE.search(makefile):
        candidates.append("make test")

    return candidates


def _detect_pytest(repo_root: Path) -> str | None:
    """Return the single pytest candidate, preferring a uv project.

    All pytest signals describe the same test suite, so they count as one
    candidate rather than making a repository with a ``conftest.py``
    ambiguous.
    """
    if (repo_root / "uv.lock").is_file():
        pyproject = _read_text(repo_root / "pyproject.toml")
        if pyproject is not None and _PYTEST_RE.search(pyproject):
            return "uv run pytest -q"

    if any((repo_root / marker).is_file() for marker in _PYTEST_MARKERS):
        return "pytest -q"

    return None


def _has_package_test_script(path: Path) -> bool:
    text = _read_text(path)
    if text is None:
        return False
    try:
        package = json.loads(text)
    except json.JSONDecodeError:
        return False
    if not isinstance(package, dict):
        return False
    scripts = package.get("scripts")
    if not isinstance(scripts, dict):
        return False
    test_script = scripts.get("test")
    return isinstance(test_script, str) and bool(test_script.strip())


def _read_text(path: Path) -> str | None:
    """Read a detection input, treating missing or unreadable files as absent."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
