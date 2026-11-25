"""Run the repository's verification command as the final deterministic gate."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from coder_bee.services import Services
from coder_bee.state import GraphState, TestEvidence
from coder_bee.tools import sanitized_env

VERIFY_TIMEOUT_SECONDS = 600
_TIMEOUT_RETURNCODE = 124
_MISSING_COMMAND_RETURNCODE = 127
_OUTPUT_TAIL_CHARS = 8_000


def verify_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Run ``services.verify.argv`` directly; the agent never decides the gate.

    A failure consumes one review round. The graph commits no work from this
    node unless a command or build script moved ``HEAD``; in that case the
    work is preserved but folded back into the graph-owned commit.
    """
    expected_head = services.git.head()
    evidence = _run_verification(services, state)
    if evidence["returncode"] != 0:
        review_round = state.get("review_round", 0) + 1
    else:
        review_round = state.get("review_round", 0)

    if services.git.head() != expected_head:
        services.git.reset_soft(expected_head)
        message = f"test: preserve changes from issue #{state['issue']['number']}"
        services.git.commit_all(message)
    return {"test_evidence": evidence, "review_round": review_round}


def route_after_verify(state: GraphState, max_review_rounds: int = 2) -> str:
    """Pass to review, loop to implement, or fail when the rounds are spent."""
    if state.get("error"):
        return "failed"
    evidence = state.get("test_evidence") or {}
    if evidence.get("returncode") == 0:
        return "review"
    if state.get("review_round", 0) >= max_review_rounds:
        return "failed"
    return "implement"


def _run_verification(services: Services, state: GraphState) -> TestEvidence:
    command = services.verify.command
    try:
        result = services.runner.run(
            services.verify.argv,
            cwd=Path(state["worktree_path"]),
            env=sanitized_env(os.environ),
            timeout=VERIFY_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return TestEvidence(
            command=command,
            returncode=_TIMEOUT_RETURNCODE,
            output=_output_tail(_partial_output(exc)),
        )
    except OSError as exc:
        return TestEvidence(
            command=command,
            returncode=_MISSING_COMMAND_RETURNCODE,
            output=str(exc) or type(exc).__name__,
        )

    return TestEvidence(
        command=command,
        returncode=result.returncode,
        output=_output_tail(result.stdout + result.stderr),
    )


def _output_tail(text: str) -> str:
    return text[-_OUTPUT_TAIL_CHARS:].strip()


def _partial_output(exc: subprocess.TimeoutExpired) -> str:
    parts: list[str] = []
    for stream in (exc.stdout, exc.stderr):
        if stream is None:
            continue
        if isinstance(stream, bytes):
            stream = stream.decode(errors="replace")
        parts.append(stream)
    return "".join(parts)
