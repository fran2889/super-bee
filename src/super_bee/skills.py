# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Resolve and verify the vendored superpowers skill tree.

The skills are vendored from upstream at a pinned commit and shipped inside the
package. A ``MANIFEST.json`` records the upstream URL, the pinned ref, the top-
level skill directories, and a SHA-256 digest for every other file. Loading that
manifest returns those recorded fields; verifying it walks the tree and rejects
anything that has drifted from the recorded state, so a broken or tampered
vendored tree fails loudly at startup instead of surfacing a subtle agent
misbehavior later.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any, cast

from super_bee.errors import SuperBeeError

_METADATA = {"MANIFEST.json", "SOURCE.md"}
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class SkillIntegrityError(SuperBeeError):
    """Raised when the vendored skill tree does not match its manifest."""


@dataclass(frozen=True)
class SkillManifest:
    """The upstream source and file digests recorded for the vendored skills."""

    upstream: str
    ref: str
    skills: tuple[str, ...]
    files: dict[str, str]


def skills_dir() -> Path:
    """Return the packaged directory that holds the vendored skill tree."""
    # importlib.resources returns a Traversable; for an installed package this is
    # a concrete filesystem Path, which is the tree the manifest verifier walks.
    return cast(Path, files("super_bee").joinpath("skills"))


def load_manifest(root: Path | None = None) -> SkillManifest:
    """Read and validate ``<root>/MANIFEST.json``.

    ``root`` defaults to :func:`skills_dir`. Raises :class:`SkillIntegrityError`
    when the file cannot be read or parsed, or when a recorded field is missing
    or the wrong shape.
    """
    root = skills_dir() if root is None else Path(root)
    path = root / "MANIFEST.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return _manifest_from_data(path.name, data)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SkillIntegrityError(f"invalid {path.name}: {exc}") from exc


def _manifest_from_data(name: str, data: Any) -> SkillManifest:
    if not isinstance(data, dict):
        raise SkillIntegrityError(f"invalid {name}: expected a JSON object")
    upstream = data["upstream"]
    ref = data["ref"]
    skills = data["skills"]
    files = data["files"]
    if not isinstance(upstream, str):
        raise SkillIntegrityError(f"invalid {name}: upstream must be a string")
    if not isinstance(ref, str) or _HEX40.fullmatch(ref) is None:
        raise SkillIntegrityError(
            f"invalid {name}: ref must be 40 hexadecimal characters"
        )
    if not isinstance(skills, list) or any(
        not isinstance(skill, str) for skill in skills
    ):
        raise SkillIntegrityError(f"invalid {name}: skills must be a list of strings")
    if not isinstance(files, dict) or any(
        not isinstance(path, str)
        or not isinstance(digest, str)
        or _SHA256.fullmatch(digest) is None
        for path, digest in files.items()
    ):
        raise SkillIntegrityError(
            f"invalid {name}: files must map paths to SHA-256 hex strings"
        )
    return SkillManifest(upstream=upstream, ref=ref, skills=tuple(skills), files=files)


def verify_manifest(root: Path | None = None) -> None:
    """Verify that ``root`` matches its manifest exactly.

    ``root`` defaults to :func:`skills_dir`. Raises :class:`SkillIntegrityError`
    on the first discrepancy found, in the order: a symlink anywhere in the
    tree, a ``SOURCE.md`` that does not record the manifest ref, a file set that
    differs from the manifest, a file whose digest differs, or top-level
    directories that differ from the recorded skills.
    """
    root = skills_dir() if root is None else Path(root)

    for path in root.rglob("*"):
        if path.is_symlink():
            raise SkillIntegrityError(
                f"vendored skill tree must not contain symlinks: {path}"
            )

    manifest = load_manifest(root)

    source = root / "SOURCE.md"
    try:
        source_text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SkillIntegrityError(f"cannot read {source.name}: {exc}") from exc
    if f"- Ref: {manifest.ref}" not in source_text:
        raise SkillIntegrityError(f"{source.name} does not record the manifest ref")

    actual = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and path.relative_to(root).as_posix() not in _METADATA
    }
    expected = set(manifest.files)
    if actual != expected:
        missing = sorted(expected - actual)
        if missing:
            raise SkillIntegrityError(
                f"vendored skill tree is missing files: {', '.join(missing)}"
            )
        unexpected = sorted(actual - expected)
        raise SkillIntegrityError(
            f"vendored skill tree has unexpected files: {', '.join(unexpected)}"
        )

    for relative, digest in manifest.files.items():
        try:
            content = (root / relative).read_bytes()
        except OSError as exc:
            raise SkillIntegrityError(f"cannot read {relative}: {exc}") from exc
        computed = hashlib.sha256(content).hexdigest()
        if computed != digest:
            raise SkillIntegrityError(
                f"hash mismatch for {relative}: expected {digest}, got {computed}"
            )

    top_level = {path.name for path in root.iterdir() if path.is_dir()}
    if top_level != set(manifest.skills):
        raise SkillIntegrityError(
            f"skill directories do not match the manifest: "
            f"expected {sorted(manifest.skills)}, got {sorted(top_level)}"
        )
