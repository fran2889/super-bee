# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Fail when a built wheel omits or corrupts the vendored skill tree."""

from __future__ import annotations

from super_bee.skills import skills_dir, verify_manifest


def main() -> int:
    """Verify the built wheel contains the vendored skill tree."""
    root = skills_dir()
    for name in ("LICENSE", "SOURCE.md", "MANIFEST.json"):
        path = root / name
        if not path.is_file():
            raise SystemExit(f"missing packaged skill file: {path}")
    verify_manifest(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
