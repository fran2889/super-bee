# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Implement the planned change, or address blocking review findings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from super_bee.nodes._common import (
    agent_context,
    blocking_findings,
    commit_phase,
    review_from_state,
)
from super_bee.schemas import ImplementationReport, TaskEvidence
from super_bee.services import Services
from super_bee.state import GraphState, TestEvidence


def implement_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Run the implementation agent and commit exactly one graph-owned change."""
    number = state["issue"]["number"]
    findings = blocking_findings(review_from_state(state))
    prior_report = _prior_report(state)
    verification_failure = _verification_failure(state)
    implement_base = services.git.head()
    report = services.agents.implement(
        agent_context(services, state),
        Path(state["design_path"]).read_text(encoding="utf-8"),
        Path(state["plan_path"]).read_text(encoding="utf-8"),
        implement_base_sha=implement_base,
        diff=lambda: services.git.worktree_diff(implement_base),
        findings=findings,
        prior_report=prior_report,
        verification_failure=verification_failure,
    )
    problems = validate_report(report)
    if problems:
        return {"error": f"implement: invalid report: {'; '.join(problems)}"}
    if findings or verification_failure is not None:
        message = f"fix: address review findings for issue #{number}"
    else:
        message = f"feat: implement issue #{number}"
    commit_phase(services, implement_base, message)
    return {
        "implementation_report": report.model_dump(),
        "decisions": _merge_rulings(state, report),
    }


def validate_report(report: ImplementationReport) -> list[str]:
    """Return every reason the controller's report cannot be committed.

    A report must cover at least one task. Every task needs a title and a
    status; a ``done`` task needs command evidence with a non-empty command and
    an integer return code. A ``blocked`` task always stops the phase, and its
    reason is included when it has one.
    """
    if not report.tasks:
        return ["the report has no tasks"]

    problems: list[str] = []
    for index, task in enumerate(report.tasks, start=1):
        label = f"task {task.title!r}" if task.title.strip() else f"task {index}"
        if not task.title.strip():
            problems.append(f"{label} has an empty title")
        if not task.status:
            problems.append(f"{label} has no status")
        if task.status == "done" and not _has_command_evidence(task):
            problems.append(
                f"{label} is done but has no command evidence with a "
                "non-empty command and an integer return code"
            )
        if task.status == "blocked":
            reason = task.reason.strip()
            if reason:
                problems.append(f"{label} is blocked: {reason}")
            else:
                problems.append(f"{label} is blocked but has no reason")
    return problems


def _has_command_evidence(task: TaskEvidence) -> bool:
    return any(command.command.strip() for command in task.commands)


def _prior_report(state: GraphState) -> ImplementationReport | None:
    report = state.get("implementation_report")
    return ImplementationReport.model_validate(report) if report else None


def _verification_failure(state: GraphState) -> TestEvidence | None:
    evidence = state.get("test_evidence")
    if evidence and evidence.get("returncode") != 0:
        return evidence
    return None


def _merge_rulings(
    state: GraphState, report: ImplementationReport
) -> list[dict[str, Any]]:
    decisions = [dict(decision) for decision in state.get("decisions", [])]
    seen = {
        (
            str(decision.get("topic", "")).casefold(),
            str(decision.get("chosen", "")).casefold(),
        )
        for decision in decisions
    }
    for ruling in report.rulings:
        key = (ruling.topic.casefold(), ruling.chosen.casefold())
        if key in seen:
            continue
        seen.add(key)
        decisions.append(ruling.model_dump())
    return decisions
