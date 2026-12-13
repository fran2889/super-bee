# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Run the repository's verification command as the final deterministic gate."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from super_bee.services import Services
from super_bee.state import GraphState, TestEvidence
from super_bee.tools import sanitized_env

VERIFY_TIMEOUT_SECONDS = 600
_TIMEOUT_RETURNCODE = 124
_MISSING_COMMAND_RETURNCODE = 127
_OUTPUT_TAIL_CHARS = 8_000


def verify_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Run ``services.verify.argv`` directly; the agent never decides the gate.

    Verification has its own failure budget, separate from review findings.
    ``max_review_rounds=N`` allows N implementation attempts to fix a failing
    verify command; the N+1st failure is exhausted. The graph commits no work
    from this node unless the command changes the tracked tree or moves HEAD; in
    that case the changes are preserved in a graph-owned commit and the command
    is re-run once, so the recorded ``verified_head`` describes the tree the
    suite actually passed on.
    """
    number = state["issue"]["number"]
    expected_head = services.git.head()
    evidence = _run_verification(services, state)

    current_head = services.git.head()
    if current_head != expected_head or services.git.status_porcelain():
        if current_head != expected_head:
            services.git.reset_soft(expected_head)
        services.git.commit_tracked(
            f"test: preserve changes from issue #{number}",
            author_name=services.config.git_name,
            author_email=services.config.git_email,
        )
        settled = services.git.head()
        evidence = _run_verification(services, state)
        if services.git.head() != settled or services.git.status_porcelain():
            return {
                "test_evidence": evidence,
                "verify_failures": _failure_count(state, evidence),
                "verified_head": "",
                "error": "verify: the command keeps changing the tree; cannot verify it",
            }

    verify_failures = _failure_count(state, evidence)
    update: dict[str, Any] = {
        "test_evidence": evidence,
        "verify_failures": verify_failures,
        "verified_head": services.git.head() if evidence["returncode"] == 0 else "",
        "error": None,
    }
    limit = services.config.max_review_rounds
    if evidence["returncode"] != 0 and verify_failures > limit:
        update["error"] = _exhausted_error(evidence, verify_failures, limit)
    return update


def _failure_count(state: GraphState, evidence: TestEvidence) -> int:
    failures = state.get("verify_failures", 0)
    return failures + 1 if evidence["returncode"] != 0 else failures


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
        # subprocess is called with text=True, so the type is str at runtime,
        # but TimeoutExpired is typed for the bytes case.
        if isinstance(stream, bytes):  # pyright: ignore[reportUnnecessaryIsInstance]
            stream = stream.decode(errors="replace")
        parts.append(stream)
    return "".join(parts)
