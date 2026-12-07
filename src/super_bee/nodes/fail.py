# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Record a failed run and remove its local work."""

from __future__ import annotations

from typing import Any

from super_bee.github import FAILED_MARKER
from super_bee.nodes._common import cleanup_worktree
from super_bee.services import Services
from super_bee.state import GraphState

_OUTPUT_TAIL_CHARS = 2_000


def fail_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Comment the failure, mark the issue failed, and clean up without requeue.

    Reporting is best-effort: cleanup runs even when the comment or label call
    fails, and the original failure stays in the returned error.
    """
    number = state["issue"]["number"]
    error = state.get("error") or "the run failed without a recorded error"
    problems: list[str] = []

    try:
        services.github.upsert_issue_comment(
            number, _comment(state, error), FAILED_MARKER
        )
    except Exception as exc:  # noqa: BLE001 - cleanup must still run
        problems.append(f"failure comment: {type(exc).__name__}: {exc}")

    try:
        services.github.mark_failed(number, services.config.labels)
    except Exception as exc:  # noqa: BLE001 - cleanup must still run
        problems.append(f"failed label: {type(exc).__name__}: {exc}")

    try:
        cleanup_worktree(services, state)
    except Exception as exc:  # noqa: BLE001 - report cleanup failure too
        problems.append(f"cleanup: {type(exc).__name__}: {exc}")

    if problems:
        error = f"{error} ({'; '.join(problems)})"
    return {"outcome": "failed", "error": error}


def _comment(state: GraphState, error: str) -> str:
    run = state.get("thread_id")
    lines = [
        "## Agent failed",
        "",
        "The run stopped before opening a pull request.",
        "",
        f"Run: `{run}`" if run else "Run: `(unknown)`",
        "",
        "```",
        error.strip(),
        "```",
    ]
    evidence = state.get("test_evidence")
    if evidence:
        output = evidence.get("output", "").strip()
        lines += [
            "",
            f"Command: `{evidence.get('command', '')}`",
            f"Exit code: {evidence.get('returncode', '')}",
        ]
        if output:
            lines += ["", "```", output[-_OUTPUT_TAIL_CHARS:], "```"]
    lines += ["", FAILED_MARKER]
    return "\n".join(lines)
