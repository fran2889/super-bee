# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""The collaborators a workflow run needs, grouped for the graph nodes.

One :class:`Services` instance belongs to exactly one issue: its ``git`` is
scoped to that issue's worktree and must not be shared between workers.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from super_bee.agents import AgentBackend
from super_bee.claims import ClaimStore
from super_bee.commands import CommandRunner
from super_bee.config import ResolvedConfig
from super_bee.github import GitHub
from super_bee.gitops import Git
from super_bee.verify import VerifyCommand


@dataclass(frozen=True, slots=True)
class Services:
    """Everything a run uses to talk to GitHub, git, agents, and tests."""

    config: ResolvedConfig
    github: GitHub
    git: Git
    agents: AgentBackend
    verify: VerifyCommand
    worktree_root: Path
    claim_store: ClaimStore
    runner: CommandRunner
