"""Record a failed run and remove its local work."""

from __future__ import annotations

from typing import Any

from coder_bee.nodes._common import cleanup_worktree
from coder_bee.services import Services
from coder_bee.state import GraphState

FAILED_MARKER = "<!-- coder-bee:failed -->"
_OUTPUT_TAIL_CHARS = 2_000


def fail_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Comment the failure, mark the issue failed, and clean up without requeue."""
    number = state["issue"]["number"]
    error = state.get("error") or "the run failed without a recorded error"
    services.github.upsert_issue_comment(number, _comment(state, error), FAILED_MARKER)
    services.github.mark_failed(number, services.config.labels)
    cleanup_worktree(services, state)
    return {"outcome": "failed", "error": error}


def _comment(state: GraphState, error: str) -> str:
    lines = [
        "## Agent failed",
        "",
        "The run stopped before opening a pull request.",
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
