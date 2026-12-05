"""Vendor pinned copies of the superpowers skills into the repository."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from super_bee.skills import verify_manifest

UPSTREAM_URL = "https://github.com/obra/superpowers"

_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_METADATA = {"MANIFEST.json", "SOURCE.md"}


class SkillSyncError(RuntimeError):
    """Raised when the requested upstream tree cannot be vendored safely."""


def _run(command: list[str]) -> bytes:
    try:
        result = subprocess.run(command, check=True, capture_output=True)
    except OSError as exc:
        raise SkillSyncError(f"cannot run {command[0]}: {exc}") from exc
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.decode(errors="replace").strip()
        raise SkillSyncError(
            f"{' '.join(command)} failed" + (f": {stderr}" if stderr else "")
        ) from exc
    return result.stdout


def _git(source: Path, *args: str) -> bytes:
    return _run(["git", "-C", str(source), *args])


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def _source_markdown(ref: str, skill_count: int, file_count: int, upstream: str) -> str:
    command = f"uv run python scripts/sync_skills.py --ref {ref}"
    if upstream != UPSTREAM_URL:
        command += f" --upstream {upstream}"
    return (
        "# Vendored skills\n\n"
        "These skills are copied, not linked, from the upstream repository.\n"
        "Do not edit them by hand; regenerate them with the sync script.\n\n"
        f"- Upstream: {upstream}\n"
        f"- Ref: {ref}\n"
        "- License: MIT\n"
        "- Copyright (c) 2025 Jesse Vincent\n"
        f"- Skill directories: {skill_count}\n"
        f"- Files: {file_count}\n\n"
        "Regenerate with:\n\n"
        "```bash\n"
        f"{command}\n"
        "```\n"
    )


def _extract_committed_tree(source: Path, destination: Path) -> None:
    archive = _git(source, "archive", "--format=tar", "HEAD")
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(destination, filter="data")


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


def _write_manifest(stage: Path, ref: str, skills: list[str], upstream: str) -> int:
    paths = sorted(
        (path for path in stage.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(stage).as_posix(),
    )
    files = {
        path.relative_to(stage).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in paths
        if path.name not in _METADATA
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
    (stage / "SOURCE.md").write_text(
        _source_markdown(ref, len(skills), len(files), upstream), encoding="utf-8"
    )
    return len(files)


def sync_skills(
    source: Path, dest: Path, ref: str, upstream: str = UPSTREAM_URL
) -> None:
    """Vendor every skill from ``source`` at the exact committed ``ref``."""
    source = Path(source)
    dest = Path(dest)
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
            _extract_committed_tree(source, extracted)
            skills = _skill_sources(extracted)

            dest.parent.mkdir(parents=True, exist_ok=True)
            _remove(stage)
            stage.mkdir()
            for skill in skills:
                shutil.copytree(skill, stage / skill.name)
            shutil.copy2(extracted / "LICENSE", stage / "LICENSE")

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

    if args.source is not None:
        sync_skills(args.source, args.dest, args.ref, upstream=args.upstream)
        return 0

    with tempfile.TemporaryDirectory(prefix="superpowers-clone-") as temporary:
        source = Path(temporary) / "superpowers"
        _run(["git", "clone", "--quiet", "--no-checkout", args.upstream, str(source)])
        _git(source, "checkout", "--quiet", args.ref)
        sync_skills(source, args.dest, args.ref, upstream=args.upstream)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
