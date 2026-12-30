# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Resolution of the repository verification command.

The command is either configured explicitly (repo-scope ``verify_command``) or
auto-detected from the base checkout. Detection never guesses between unrelated
suites: zero or multiple language candidates is an error the user fixes by
setting ``verify_command``. A Makefile ``test`` target is the repository's
declared gate and always wins over language detection. When detection selects
``make test``, a Makefile ``install`` target is resolved as the setup step and
run before the gate on each verification phase, so the gate sees the environment
the repository's own install target builds. An explicit ``verify_command`` runs
exactly as written and gets no setup step. Repository stack families are
detected separately from markers and the verify command, so a configured verify
command still narrows the command allowlist to the stacks the repository uses.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

_FORBIDDEN_CHARACTERS = (";", "&", "|", ">", "<", "\n", "\r")
_PYTEST_MARKERS = ("pytest.ini", "tox.ini", "conftest.py")
_PYTHON_MARKERS = ("uv.lock", "pyproject.toml", "pytest.ini", "tox.ini", "conftest.py")
_JVM_MARKERS = ("gradlew", "build.gradle", "build.gradle.kts", "mvnw", "pom.xml")
_TEST_TARGET_RE = re.compile(r"(?m)^test\s*:")
_INSTALL_TARGET_RE = re.compile(r"(?m)^install\s*:")
_PYTEST_RE = re.compile(r"\bpytest\b")

_MAKE_TEST_COMMAND = "make test"
_MAKE_INSTALL_COMMAND = "make install"
_MAKE_INSTALL_ARGV = ("make", "install")

Family = Literal["python", "node", "rust", "go", "make", "jvm"]

FAMILY_COMMANDS: dict[Family, tuple[str, ...]] = {
    "python": ("uv run", "pytest", "python -m pytest", "ruff", "mypy"),
    "node": ("npm test", "npm run", "pnpm test", "pnpm run", "yarn test", "yarn run"),
    "rust": ("cargo test", "cargo clippy", "cargo fmt", "cargo build", "cargo check"),
    "go": ("go test", "go vet", "go build"),
    "make": ("make",),
    "jvm": (
        "./gradlew test",
        "./gradlew check",
        "./gradlew build",
        "./mvnw test",
        "./mvnw verify",
        "./mvnw package",
    ),
}

_VERIFY_FAMILIES: dict[str, Family] = {
    "uv": "python",
    "pytest": "python",
    "python": "python",
    "npm": "node",
    "pnpm": "node",
    "yarn": "node",
    "npx": "node",
    "cargo": "rust",
    "go": "go",
    "make": "make",
    "gradlew": "jvm",
    "./gradlew": "jvm",
    "gradle": "jvm",
    "mvnw": "jvm",
    "./mvnw": "jvm",
    "mvn": "jvm",
}


@dataclass(frozen=True, slots=True)
class SetupCommand:
    """A resolved environment-setup command and the argv it runs as."""

    command: str
    argv: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class VerifyCommand:
    """A resolved verification command and the argv it runs as."""

    command: str
    argv: tuple[str, ...]
    source: Literal["config", "detected"]
    setup: SetupCommand | None = None

    @property
    def setup_argv(self) -> tuple[str, ...]:
        """The setup argv, or an empty tuple when there is no setup step."""
        return self.setup.argv if self.setup is not None else ()


class VerifyError(ValueError):
    """Raised when no single verification command can be resolved.

    ``candidates`` lists the commands detection found, so callers can report why
    resolution failed.
    """

    def __init__(self, message: str, candidates: tuple[str, ...] = ()):
        """Record the candidate commands considered during resolution."""
        self.candidates = candidates
        super().__init__(message)


def resolve_verify_command(configured: str | None, repo_root: Path) -> VerifyCommand:
    """Resolve the verification command for ``repo_root``.

    An explicit ``configured`` command always wins over detection and runs
    exactly as written. Otherwise the repository is inspected; exactly one
    language candidate is required, unless a Makefile ``test`` target declares
    the gate. When detection selects ``make test``, a Makefile ``install``
    target becomes the setup command. Raises :class:`VerifyError` for invalid
    commands, no candidate, or several candidates.
    """
    root = Path(repo_root)

    if configured is not None:
        command = configured.strip()
        return VerifyCommand(
            command=command, argv=_parse(command, "configured"), source="config"
        )

    candidates = _detect(root)
    if not candidates:
        raise VerifyError(
            f"no verify command detected in {repo_root}: "
            "set verify_command in .super-bee.yml"
        )
    if len(candidates) > 1:
        listed = ", ".join(candidates)
        raise VerifyError(
            f"ambiguous verify command in {repo_root}: found {listed}; "
            "set verify_command in .super-bee.yml",
            tuple(candidates),
        )

    command = candidates[0]
    argv = _parse(command, "detected")
    return VerifyCommand(
        command=command,
        argv=argv,
        source="detected",
        setup=_detect_setup(root, argv),
    )


def _detect_setup(repo_root: Path, verify_argv: Sequence[str]) -> SetupCommand | None:
    """Resolve ``make install`` as setup when detected ``make test`` is the gate."""
    if tuple(verify_argv[:2]) != ("make", "test"):
        return None
    makefile = _read_text(repo_root / "Makefile")
    if makefile is None or not _INSTALL_TARGET_RE.search(makefile):
        return None
    return SetupCommand(command=_MAKE_INSTALL_COMMAND, argv=_MAKE_INSTALL_ARGV)


def detect_families(
    repo_root: Path, verify_argv: Sequence[str] = ()
) -> frozenset[Family]:
    """Return the stack families present in ``repo_root``.

    Markers describe the repository, and the first token of ``verify_argv`` adds
    the family the verification command runs even without markers. Multiple
    matches union, so a polyglot repository reports every family it has a marker
    or command hint for.
    """
    root = Path(repo_root)
    families: set[Family] = set()

    if any((root / marker).is_file() for marker in _PYTHON_MARKERS):
        families.add("python")

    if (root / "package.json").is_file():
        families.add("node")

    if (root / "Cargo.toml").is_file():
        families.add("rust")

    if (root / "go.mod").is_file():
        families.add("go")

    makefile = _read_text(root / "Makefile")
    if makefile is not None and _TEST_TARGET_RE.search(makefile):
        families.add("make")

    if any((root / marker).is_file() for marker in _JVM_MARKERS):
        families.add("jvm")

    if verify_argv:
        family = _VERIFY_FAMILIES.get(verify_argv[0])
        if family is not None:
            families.add(family)

    return frozenset(families)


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
    """Return the verification command candidates found in ``repo_root``.

    A Makefile ``test`` target is the repository's declared gate, so it wins
    over language detection even when another runner's markers are present.
    Without one, the language candidates are returned and must be unambiguous.
    """
    makefile = _read_text(repo_root / "Makefile")
    if makefile is not None and _TEST_TARGET_RE.search(makefile):
        return [_MAKE_TEST_COMMAND]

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

    return candidates


def _detect_pytest(repo_root: Path) -> str | None:
    """Return the single pytest candidate, preferring a uv project.

    All pytest signals describe the same test suite, so they count as one
    candidate rather than making a repository with a ``conftest.py`` ambiguous.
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
    except OSError, UnicodeDecodeError:
        return None
