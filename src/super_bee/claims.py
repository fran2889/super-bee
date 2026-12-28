# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Local claim sidecars that record why an issue is in progress.

A sidecar is written when an issue is claimed and removed on every terminal
outcome. If a run is killed before it can clean up, the sidecar tells recovery
whether the issue came from the ready queue (and may be requeued) or from an
explicit target (and must not be). A missing sidecar is read as explicit: a
crashed manual run is never silently requeued.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from super_bee.errors import SuperBeeError

ClaimSource = Literal["queue", "explicit"]


class ClaimError(SuperBeeError):
    """Raised when a claim sidecar cannot be read."""


@dataclass(frozen=True, slots=True)
class ClaimRecord:
    """The reason an issue was claimed and where its work lives."""

    issue: int
    source: ClaimSource
    branch: str
    worktree: str
    pr_url: str = ""


class ClaimStore:
    """JSON claim sidecars under ``<root>/<owner>__<repo>/<issue>.json``."""

    def __init__(self, root: Path) -> None:
        """Create a store rooted at ``root`` for per-repository claim files."""
        self.root = Path(root)

    def write(self, repo: str, record: ClaimRecord) -> Path:
        """Atomically write ``record`` for ``repo`` and return its path.

        The write goes through a temporary file in the same directory so a hard
        kill leaves either the previous sidecar or the new one, never a
        truncated JSON document.
        """
        directory = self._directory(repo)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{record.issue}.json"
        payload = {
            "issue": record.issue,
            "source": record.source,
            "branch": record.branch,
            "worktree": str(record.worktree),
            "pr_url": record.pr_url,
        }
        descriptor, temporary = tempfile.mkstemp(
            dir=directory, prefix=f".{record.issue}.", suffix=".tmp"
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        return target

    def read(self, repo: str, issue: int) -> ClaimRecord | None:
        """Return the sidecar for ``issue``, or ``None`` when there is none."""
        path = self._directory(repo) / f"{issue}.json"
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as exc:
            raise ClaimError(f"cannot read claim sidecar {path}: {exc}") from exc

        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ClaimError(f"invalid claim sidecar {path}: {exc}") from exc
        return _record(path, data)

    def remove(self, repo: str, issue: int) -> None:
        """Delete the sidecar for ``issue``; a missing sidecar is fine."""
        try:
            (self._directory(repo) / f"{issue}.json").unlink()
        except FileNotFoundError:
            pass

    def _directory(self, repo: str) -> Path:
        return self.root / repo.replace("/", "__")


def _record(path: Path, data: object) -> ClaimRecord:
    if not isinstance(data, dict):
        raise ClaimError(f"invalid claim sidecar {path}: expected a JSON object")
    issue = data.get("issue")
    source = data.get("source")
    branch = data.get("branch")
    worktree = data.get("worktree")
    pr_url = data.get("pr_url", "")
    if (
        not isinstance(issue, int)
        or isinstance(issue, bool)
        or not isinstance(source, str)
        or not isinstance(branch, str)
        or not isinstance(worktree, str)
        or not isinstance(pr_url, str)
        or source not in ("queue", "explicit")
    ):
        raise ClaimError(f"invalid claim sidecar {path}: missing or invalid fields")
    return ClaimRecord(
        issue=issue,
        source=source,
        branch=branch,
        worktree=worktree,
        pr_url=pr_url,
    )
