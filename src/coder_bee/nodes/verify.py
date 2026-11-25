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

    Verification has its own failure budget, separate from review findings.
    ``max_review_rounds=N`` allows N implementation attempts to fix a failing
    verify command; the N+1st failure is exhausted. The graph commits no work
    from this node unless a command or build script moved ``HEAD``; in that
    case the work is preserved but folded back into the graph-owned commit.
    """
    expected_head = services.git.head()
    evidence = _run_verification(services, state)
    verify_failures = state.get("verify_failures", 0)
    if evidence["returncode"] != 0:
        verify_failures += 1

    if services.git.head() != expected_head:
        services.git.reset_soft(expected_head)
        message = f"test: preserve changes from issue #{state['issue']['number']}"
        services.git.commit_all(
            message,
            author_name=services.config.git_name,
            author_email=services.config.git_email,
        )

    update: dict[str, Any] = {
        "test_evidence": evidence,
        "verify_failures": verify_failures,
        "error": None,
    }
    limit = services.config.max_review_rounds
    if evidence["returncode"] != 0 and verify_failures > limit:
        update["error"] = _exhausted_error(evidence, verify_failures, limit)
    return update


def route_after_verify(state: GraphState, max_review_rounds: int = 2) -> str:
    """Pass to review, loop to implement, or fail when the rounds are spent."""
    if state.get("error"):
        return "failed"
    evidence = state.get("test_evidence") or {}
    if evidence.get("returncode") == 0:
        return "review"
    if state.get("verify_failures", 0) > max_review_rounds:
        return "failed"
    return "implement"


def _exhausted_error(evidence: TestEvidence, failures: int, limit: int) -> str:
    output = evidence.get("output", "").strip()
    tail = f"\n{output[-2_000:]}" if output else ""
    return (
        f"verify: {evidence.get('command', 'verification')} still fails after "
        f"{limit} fix round(s) (max_review_rounds={limit}); "
        f"exit code {evidence.get('returncode')} on failure {failures}{tail}"
    )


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
