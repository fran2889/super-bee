"""Vendor pinned copies of the superpowers skills into the repository."""

from __future__ import annotations

import argparse
import shutil
from datetime import UTC, datetime
from pathlib import Path

UPSTREAM_URL = "https://github.com/obra/superpowers"

SKILL_NAMES = (
    "brainstorming",
    "writing-plans",
    "executing-plans",
    "test-driven-development",
    "verification-before-completion",
    "requesting-code-review",
    "receiving-code-review",
    "using-git-worktrees",
    "finishing-a-development-branch",
    "subagent-driven-development",
    "using-superpowers",
)


def _source_markdown(ref: str) -> str:
    synced_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        "# Vendored skills\n\n"
        "These skills are copied, not linked, from the upstream repository.\n"
        "Do not edit them by hand; regenerate them with the sync script.\n\n"
        f"- Upstream: {UPSTREAM_URL}\n"
        f"- Ref: {ref}\n"
        "- License: MIT\n"
        "- Copyright (c) 2025 Jesse Vincent\n"
        f"- Synced at: {synced_at}\n\n"
        "Regenerate with:\n\n"
        "```bash\n"
        f"uv run python scripts/sync_skills.py --ref {ref}\n"
        "```\n"
    )


def sync_skills(source: Path, dest: Path, ref: str) -> None:
    """Copy ``SKILL_NAMES`` from ``source`` into ``dest`` and record ``ref``.

    Raises :class:`FileNotFoundError` when a source skill has no ``SKILL.md``.
    Existing destination copies are replaced so stale files do not survive.
    """
    source = Path(source)
    dest = Path(dest)

    for name in SKILL_NAMES:
        if not (source / name / "SKILL.md").is_file():
            raise FileNotFoundError(
                f"missing SKILL.md for skill {name!r} in {source / name}"
            )

    dest.mkdir(parents=True, exist_ok=True)
    for name in SKILL_NAMES:
        target = dest / name
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.exists():
            shutil.rmtree(target)
        shutil.copytree(source / name, target)

    (dest / "SOURCE.md").write_text(_source_markdown(ref), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        type=Path,
        default=Path.home() / ".agents" / "skills",
        help="directory holding the installed skills",
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=Path("src/super_bee/skills"),
        help="destination for vendored skills",
    )
    parser.add_argument("--ref", required=True, help="upstream commit to pin")
    args = parser.parse_args(argv)

    sync_skills(args.source, args.dest, args.ref)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
