# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Parsing and normalization of GitHub issue and repository targets."""

from __future__ import annotations

import re
from dataclasses import dataclass

_OWNER_PATTERN = r"[A-Za-z0-9_.-]+"
_REPO_PATTERN = r"[A-Za-z0-9_.-]+"

_ISSUE_URL_RE = re.compile(
    rf"^https://github\.com/({_OWNER_PATTERN})/({_REPO_PATTERN})/issues/(\d+)$"
)
_REPO_URL_RE = re.compile(
    rf"^https://github\.com/({_OWNER_PATTERN})/({_REPO_PATTERN})$"
)
_SCP_RE = re.compile(rf"^git@github\.com:({_OWNER_PATTERN})/({_REPO_PATTERN})\.git$")
_SLUG_RE = re.compile(rf"^({_OWNER_PATTERN})/({_REPO_PATTERN})$")


@dataclass(frozen=True, slots=True)
class RepoSpec:
    """A GitHub repository, normalized to an owner/name slug."""

    owner: str
    name: str
    slug: str
    clone_url: str


@dataclass(frozen=True, slots=True)
class IssueSpec:
    """A GitHub issue inside a repository."""

    repo: RepoSpec
    number: int
    url: str


Target = IssueSpec | RepoSpec


def _validate_component(value: str, kind: str) -> str:
    """Reject path-like and option-like owner/name components."""
    if value in (".", ".."):
        raise ValueError(f"repository {kind} may not be {value!r}")
    if value.startswith("-"):
        raise ValueError(f"repository {kind} may not start with '-': {value!r}")
    return value


def _repo_spec(owner: str, name: str) -> RepoSpec:
    owner = _validate_component(owner, "owner")
    name = name.removesuffix(".git")
    if not name:
        raise ValueError("repository name is empty")
    name = _validate_component(name, "name")
    return RepoSpec(
        owner=owner,
        name=name,
        slug=f"{owner}/{name}",
        clone_url=f"https://github.com/{owner}/{name}.git",
    )


def parse_target(raw: str) -> Target:
    """Parse an issue URL, repository URL, ``owner/repo`` slug, or SSH remote.

    Only GitHub targets are accepted, and the result is always normalized.
    Raises :class:`ValueError` for anything else.
    """
    match = _ISSUE_URL_RE.fullmatch(raw)
    if match:
        owner, name, raw_number = match.groups()
        repo = _repo_spec(owner, name)
        number = int(raw_number)
        return IssueSpec(
            repo=repo,
            number=number,
            url=f"https://github.com/{repo.slug}/issues/{number}",
        )

    match = _REPO_URL_RE.fullmatch(raw) or _SCP_RE.fullmatch(raw)
    if match:
        owner, name = match.groups()
        return _repo_spec(owner, name)

    match = _SLUG_RE.fullmatch(raw)
    if match:
        owner, name = match.groups()
        return _repo_spec(owner, name)

    raise ValueError(f"unsupported target: {raw!r}")
