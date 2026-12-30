# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Vendor pinned copies of the superpowers skills into the repository."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from super_bee.commands import git_env
from super_bee.errors import SuperBeeError
from super_bee.skills import verify_manifest

UPSTREAM_URL = "https://github.com/obra/superpowers"

_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_METADATA = {"MANIFEST.json", "SOURCE.md"}


class SkillSyncError(RuntimeError):
    """Raised when the requested upstream tree cannot be vendored safely."""


def _run(command: list[str]) -> bytes:
    try:
        result = subprocess.run(command, env=git_env(), check=True, capture_output=True)
    except OSError as exc:
        raise SkillSyncError(f"cannot run {command[0]}: {exc}") from exc
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.decode(errors="replace").strip()
        raise SkillSyncError(
            f"{' '.join(command)} failed" + (f": {stderr}" if stderr else "")
        ) from exc
    return result.stdout


def _reject_credentials(upstream: str) -> None:
    """Reject upstream URLs that would commit or log a credential."""
    try:
        parsed = urlsplit(upstream)
    except ValueError as exc:
        raise SkillSyncError(f"invalid upstream URL: {exc}") from exc
    if parsed.password or (parsed.scheme in {"http", "https"} and parsed.username):
        raise SkillSyncError("upstream URL must not embed credentials")


def _git(source: Path, *args: str) -> bytes:
    return _run(["git", "-C", str(source), *args])


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def _source_markdown(
    ref: str,
    skill_count: int,
    file_count: int,
    upstream: str,
    copyright_line: str | None,
) -> str:
    command = f"uv run python scripts/sync_skills.py --ref {ref}"
    if upstream != UPSTREAM_URL:
        command += f" --upstream {upstream}"
    bullets = [f"- Upstream: {upstream}", f"- Ref: {ref}", "- License: MIT"]
    if copyright_line is not None:
        bullets.append(f"- {copyright_line}")
    bullets.extend([f"- Skill directories: {skill_count}", f"- Files: {file_count}"])
    return (
        "# Vendored skills\n\n"
        "These skills are copied, not linked, from the upstream repository.\n"
        "Do not edit them by hand; regenerate them with the sync script.\n\n"
        + "\n".join(bullets)
        + "\n\n"
        "Regenerate with:\n\n"
        "```bash\n"
        f"{command}\n"
        "```\n"
    )


def _copyright_line(license_text: str) -> str | None:
    for line in license_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Copyright"):
            return stripped
    return None


def _committed_entries(source: Path) -> list[tuple[str, str, str, str]]:
    """Return ``(mode, kind, object id, path)`` for every committed entry."""
    entries: list[tuple[str, str, str, str]] = []
    for record in _git(source, "ls-tree", "-r", "-z", "HEAD").split(b"\0"):
        if not record:
            continue
        metadata, path = record.split(b"\t", 1)
        mode, kind, object_id = metadata.decode("ascii").split(" ")
        entries.append(
            (
                mode,
                kind,
                object_id,
                path.decode("utf-8", "surrogateescape"),
            )
        )
    return entries


def _extract_committed_tree(source: Path, destination: Path) -> dict[str, str]:
    """Write the committed bytes of ``skills/`` and ``LICENSE``.

    Reading blobs from the object database, rather than a checkout or
    ``git archive``, keeps the vendored bytes identical to the commit even when
    the maintainer's Git converts line endings on checkout.
    """
    blobs: dict[str, str] = {}
    for mode, kind, object_id, path in _committed_entries(source):
        if path != "LICENSE" and not path.startswith("skills/"):
            continue
        if mode == "120000":
            raise SkillSyncError(f"upstream must not contain a symlink: {path}")
        if kind != "blob":
            raise SkillSyncError(f"upstream entry is not a file: {path}")
        target = destination / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_git(source, "cat-file", "blob", object_id))
        target.chmod(0o755 if mode == "100755" else 0o644)
        blobs[path] = object_id
    return blobs


def _verify_staged_blobs(source: Path, stage: Path, blobs: dict[str, str]) -> None:
    """Require every staged file to be the exact blob recorded in the commit."""
    for relative, object_id in blobs.items():
        # The extraction keeps ``skills/`` so the tree matches the repository;
        # the staged vendor drops that prefix and keeps each skill at the root.
        staged = (
            relative[len("skills/") :] if relative.startswith("skills/") else relative
        )
        actual = (
            _git(source, "hash-object", "--no-filters", str((stage / staged).resolve()))
            .decode()
            .strip()
        )
        if actual != object_id:
            raise SkillSyncError(f"staged file is not the committed blob: {relative}")


def _skill_sources(extracted: Path) -> list[Path]:
    skills_root = extracted / "skills"
    license_path = extracted / "LICENSE"
    if (
        skills_root.is_symlink()
        or license_path.is_symlink()
        or any(path.is_symlink() for path in skills_root.rglob("*"))
    ):
        raise SkillSyncError("upstream skills and LICENSE must not contain a symlink")
    if not license_path.is_file():
        raise SkillSyncError("upstream LICENSE is missing")
    if not skills_root.is_dir():
        raise SkillSyncError("upstream skills directory is missing")

    skills = sorted(path for path in skills_root.iterdir() if path.is_dir())
    for skill in skills:
        if not (skill / "SKILL.md").is_file():
            raise SkillSyncError(f"skill directory {skill.name!r} has no SKILL.md")
    return skills


def _write_manifest(stage: Path, ref: str, skills: list[str], upstream: str) -> None:
    files = {
        path.relative_to(stage).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in stage.rglob("*")
        if path.is_file() and path.relative_to(stage).as_posix() not in _METADATA
    }
    manifest = {
        "upstream": upstream,
        "ref": ref,
        "skills": skills,
        "files": files,
    }
    (stage / "MANIFEST.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    license_text = (stage / "LICENSE").read_text(encoding="utf-8")
    (stage / "SOURCE.md").write_text(
        _source_markdown(
            ref,
            len(skills),
            len(files),
            upstream,
            _copyright_line(license_text),
        ),
        encoding="utf-8",
    )


def sync_skills(
    source: Path, dest: Path, ref: str, upstream: str = UPSTREAM_URL
) -> None:
    """Vendor every skill from ``source`` at the exact committed ``ref``."""
    source = Path(source)
    dest = Path(dest)
    _reject_credentials(upstream)
    if _HEX40.fullmatch(ref) is None:
        raise SkillSyncError("ref must be a full 40-character lowercase commit SHA")

    head = _git(source, "rev-parse", "HEAD").decode().strip()
    if head != ref:
        raise SkillSyncError(f"source HEAD {head} does not match requested ref {ref}")
    status = _git(source, "status", "--porcelain", "--untracked-files=all")
    if status.strip():
        raise SkillSyncError("source checkout must be clean")

    stage = dest.parent / f".{dest.name}.tmp"
    backup = dest.parent / f".{dest.name}.old"
    try:
        with tempfile.TemporaryDirectory(prefix="superpowers-sync-") as temporary:
            extracted = Path(temporary) / "upstream"
            extracted.mkdir()
            blobs = _extract_committed_tree(source, extracted)
            skills = _skill_sources(extracted)

            dest.parent.mkdir(parents=True, exist_ok=True)
            _remove(stage)
            stage.mkdir()
            for skill in skills:
                shutil.copytree(skill, stage / skill.name)
            shutil.copy2(extracted / "LICENSE", stage / "LICENSE")
            _verify_staged_blobs(source, stage, blobs)

            names = [skill.name for skill in skills]
            _write_manifest(stage, ref, names, upstream)
            verify_manifest(stage)

        _remove(backup)
        had_destination = dest.exists() or dest.is_symlink()
        if had_destination:
            dest.rename(backup)
        try:
            stage.rename(dest)
        except Exception:
            if had_destination and not (dest.exists() or dest.is_symlink()):
                backup.rename(dest)
            raise
        if had_destination:
            _remove(backup)
    finally:
        _remove(stage)


def main(argv: list[str] | None = None) -> int:
    """Sync the vendored skills tree to the requested upstream commit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True, help="upstream commit to pin")
    parser.add_argument(
        "--source", type=Path, help="existing clean upstream git checkout"
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=Path("src/super_bee/skills"),
        help="destination for vendored skills",
    )
    parser.add_argument("--upstream", default=UPSTREAM_URL, help="upstream git URL")
    args = parser.parse_args(argv)

    try:
        _reject_credentials(args.upstream)
        if args.source is not None:
            sync_skills(args.source, args.dest, args.ref, upstream=args.upstream)
            return 0

        with tempfile.TemporaryDirectory(prefix="superpowers-clone-") as temporary:
            source = Path(temporary) / "superpowers"
            _run(
                [
                    "git",
                    "clone",
                    "--quiet",
                    "--no-checkout",
                    args.upstream,
                    str(source),
                ]
            )
            _git(source, "checkout", "--quiet", args.ref)
            sync_skills(source, args.dest, args.ref, upstream=args.upstream)
    except (SkillSyncError, SuperBeeError, OSError) as exc:
        print(f"sync_skills: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
