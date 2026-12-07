# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_provider_integrations_are_declared() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = project["project"]["dependencies"]

    for package in (
        "langchain-anthropic",
        "langchain-google-genai",
        "langchain-openai",
    ):
        assert any(
            dependency == package
            or dependency.startswith(f"{package}>")
            or dependency.startswith(f"{package}=")
            for dependency in dependencies
        ), f"{package} is not a direct dependency"
