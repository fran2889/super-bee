"""The collaborators a workflow run needs, grouped for the graph nodes.

One :class:`Services` instance belongs to exactly one issue: its ``git`` is
scoped to that issue's worktree and must not be shared between workers.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from coder_bee.agents import AgentBackend
from coder_bee.claims import ClaimStore
from coder_bee.commands import CommandRunner
from coder_bee.config import ResolvedConfig
from coder_bee.github import GitHub
from coder_bee.gitops import Git
from coder_bee.verify import VerifyCommand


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
