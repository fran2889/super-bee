# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Push the branch, let the agent open the PR, then post the evidence."""

from __future__ import annotations

import html
from typing import Any

from super_bee.claims import ClaimRecord
from super_bee.errors import SuperBeeError
from super_bee.github import (
    DECISIONS_MARKER,
    PARTIAL_MARKER,
    REVIEW_MARKER,
    VERIFICATION_MARKER,
)
from super_bee.nodes._common import agent_context, minor_findings, review_from_state
from super_bee.schemas import Decision, Finding, ImplementationReport, TaskEvidence
from super_bee.services import Services
from super_bee.state import GraphState
from super_bee.tools import make_open_pull_request_tool, make_recent_pull_requests_tool

_COMMENT_ATTEMPTS = 3
DECISION_OPEN_LIMIT = 4


def publish_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Push the branch, let the agent open the PR, then post the evidence.

    An existing PR is reused. A remote branch without an open pull request is
    refused rather than overwritten, and so is a tree that changed after the
    verified head. The claim record keeps the PR URL as soon as creation
    succeeds, so a re-run finds it without a deterministic branch name.
    """
    number = state["issue"]["number"]
    branch = state["branch"]
    pr_url = services.github.pr_for_branch(branch)

    if pr_url is None:
        verified_head = state.get("verified_head")
        if not verified_head or verified_head != services.git.head():
            return {
                "outcome": "failed",
                "error": "publish: the tree changed after verification; refusing to push",
            }
        if services.git.remote_branch_exists(branch):
            return {
                "outcome": "failed",
                "error": (
                    f"remote branch {branch} exists without an open pull request; "
                    "refusing to overwrite it"
                ),
            }
        services.git.push(branch)
        labels = services.config.labels
        tools = [
            make_open_pull_request_tool(
                services.github,
                branch=branch,
                base=services.config.base_branch,
                labels=(labels.generated,),
                on_created=lambda url: _record_pr(services, state, url),
            ),
            make_recent_pull_requests_tool(
                services.github, exclude_labels=(labels.generated,)
            ),
        ]
        final = services.agents.publish(
            agent_context(services, state),
            tools,
            branch=branch,
            base=services.config.base_branch,
        )
        pr_url = services.github.pr_for_branch(branch)
        if pr_url is None:
            return {
                "outcome": "failed",
                "error": (
                    "publish: the agent did not open a pull request: "
                    f"{final.strip() or '(no message)'}"
                ),
            }

    _record_pr(services, state, pr_url)
    services.github.mark_review(number, services.config.labels)

    comments = (
        (_verification_comment, VERIFICATION_MARKER),
        (_review_comment, REVIEW_MARKER),
        (_decisions_comment, DECISIONS_MARKER),
    )
    comment_url = None
    failed = False
    for builder, marker in comments:
        body = builder(state)
        if body is None:
            continue
        url = _post_pr_comment(services, pr_url, body, marker)
        if url is None:
            failed = True
        else:
            comment_url = url
    if failed:
        _note_missing_evidence(services, state)

    return {
        "outcome": "partial" if failed else "pr",
        "pr_url": pr_url,
        "comment_url": comment_url,
    }


def _post_pr_comment(
    services: Services, pr_url: str, body: str, marker: str
) -> str | None:
    for _ in range(_COMMENT_ATTEMPTS):
        try:
            return services.github.upsert_pr_comment(
                pr_url, f"{body}\n\n{marker}\n", marker
            )
        except SuperBeeError:
            continue
    return None


def _record_pr(services: Services, state: GraphState, pr_url: str) -> None:
    number = state["issue"]["number"]
    repo = services.github.repo
    try:
        existing = services.claim_store.read(repo, number)
    except SuperBeeError:
        existing = None
    worktree = state.get("worktree_path") or (existing.worktree if existing else "")
    services.claim_store.write(
        repo,
        ClaimRecord(
            issue=number,
            source=existing.source if existing else state["claim_source"],
            branch=state.get("branch", ""),
            worktree=worktree,
            pr_url=pr_url,
        ),
    )


def _agent_decisions(state: GraphState) -> list[Decision]:
    return [
        decision
        for payload in state.get("decisions", [])
        if (decision := Decision.model_validate(payload)).made_without_user_input
    ]


def _implementation_report(state: GraphState) -> ImplementationReport | None:
    """Revalidate the implementation report carried in ``state``, if any."""
    report = state.get("implementation_report")
    return ImplementationReport.model_validate(report) if report else None


def _verification_comment(state: GraphState) -> str | None:
    evidence = state.get("test_evidence")
    if not evidence:
        return None
    passed = evidence.get("returncode") == 0
    command = _single_line(evidence.get("command", ""))
    lines = [
        "## Verification",
        "",
        f"{'✅' if passed else '❌'} `{command}` {'passed' if passed else 'failed'}",
    ]
    report = _implementation_report(state)
    if report is not None and report.tasks:
        lines += ["", _task_verification_section(report.tasks)]
    return "\n".join(lines)


def _review_comment(state: GraphState) -> str | None:
    sections: list[str] = []
    review = review_from_state(state)
    if review is not None:
        block = [
            "## Review",
            "",
            f"**Verdict:** `{review.verdict}`",
            "",
            "### Summary",
            "",
            review.summary.strip(),
        ]
        minors = minor_findings(review)
        if minors:
            block += ["", "### Non-blocking findings", ""]
            block.append("\n\n".join(_finding_item(item) for item in minors))
        sections.append("\n".join(block))

    report = _implementation_report(state)
    if report is not None and report.deferred_minors:
        sections.append(_deferred_minors_section(report.deferred_minors))
    if report is not None and report.unfinished.strip():
        sections.append(_unfinished_section(report.unfinished))
    if review is not None and review.declined_to_judge:
        sections.append(_declined_to_judge_section(review.declined_to_judge))

    if not sections:
        return None
    return "\n\n".join(sections)


def _decisions_comment(state: GraphState) -> str | None:
    decisions = _agent_decisions(state)
    if not decisions:
        return None
    if len(decisions) <= DECISION_OPEN_LIMIT:
        body = "\n\n---\n\n".join(_open_decision(item) for item in decisions)
    else:
        body = "\n\n".join(_collapsed_decision(item) for item in decisions)
    return "\n".join(
        [
            "## Decisions made without user input",
            "",
            "These were judgment calls with a defensible default; none blocked "
            "implementation.",
            "",
            body,
        ]
    )


def _open_decision(decision: Decision) -> str:
    return f"### {_single_line(decision.topic)}\n\n{_decision_body(decision)}"


def _collapsed_decision(decision: Decision) -> str:
    topic = html.escape(_single_line(decision.topic), quote=False)
    chosen = html.escape(_single_line(decision.chosen), quote=False)
    return "\n".join(
        [
            "<details>",
            f"<summary><strong>{topic}</strong>: {chosen}</summary>",
            "",
            _decision_body(decision),
            "",
            "</details>",
        ]
    )


def _decision_body(decision: Decision) -> str:
    parts: list[str] = []
    context = _single_line(decision.context)
    rationale = _single_line(decision.rationale)
    # Settled decisions carry the question's context as both context and
    # rationale, so render it once rather than in two consecutive paragraphs.
    if context and context != rationale:
        parts += [context, ""]
    parts += [f"**Decision:** {_merged_decision(decision)}", ""]
    alternatives = _alternatives_block(decision.alternatives)
    if alternatives:
        parts.append(alternatives)
    return "\n".join(parts).rstrip()


def _merged_decision(decision: Decision) -> str:
    def sentence(text: str) -> str:
        text = _single_line(text)
        if text and text[-1] not in ".!?":
            text += "."
        return text

    return " ".join(
        sentence(part) for part in (decision.chosen, decision.rationale) if part.strip()
    )


def _alternatives_block(alternatives: list[str]) -> str:
    items = [_single_line(item) for item in alternatives]
    items = [item for item in items if item]
    if not items:
        return ""
    return "\n".join(["**Alternatives considered:**", *(f"- {item}" for item in items)])


def _task_verification_section(tasks: list[TaskEvidence]) -> str:
    lines = ["## Task verification", ""]
    for task in tasks:
        lines.append(f"- **{_single_line(task.title)}**: `{task.status}`")
        if task.reason:
            lines.append(f"  - Reason: {_single_line(task.reason)}")
        for command in task.commands:
            result = "passed" if command.returncode == 0 else "failed"
            lines.append(f"  - `{_single_line(command.command)}` {result}")
        if task.files:
            lines.append("  - Files: " + ", ".join(f"`{path}`" for path in task.files))
        if task.notes:
            lines.append(f"  - Notes: {_single_line(task.notes)}")
    return "\n".join(lines)


def _unfinished_section(unfinished: str) -> str:
    return f"""## Unfinished work

The implementation report records work left undone:

{unfinished.strip()}"""


def _deferred_minors_section(minors: list[Finding]) -> str:
    return "\n".join(
        [
            "## Deferred minors",
            "",
            "These non-blocking findings were left for a later change.",
            "",
            "\n\n".join(_finding_item(finding) for finding in minors),
        ]
    )


def _declined_to_judge_section(questions: list[str]) -> str:
    lines = [
        "## Reviewer declined to judge",
        "",
        "The reviewer left these for a human decision.",
        "",
    ]
    lines.extend(f"- {_single_line(question)}" for question in questions)
    return "\n".join(lines)


def _finding_item(finding: Finding) -> str:
    location = finding.file or ""
    if location and finding.line is not None:
        location = f"{location}:{finding.line}"
    title = f"**[{finding.severity}] {finding.title}**"
    if location:
        title += f" (`{location}`)"
    detail = _single_line(finding.detail)
    return f"- {title}\n  {detail}" if detail else f"- {title}"


def _single_line(value: str) -> str:
    """Collapse whitespace so one value stays on one Markdown line."""
    return " ".join(value.split())


def _note_missing_evidence(services: Services, state: GraphState) -> None:
    number = state["issue"]["number"]
    body = f"""## Evidence comments missing

The pull request is ready for review, but one or more evidence comments could
not be posted after {_COMMENT_ATTEMPTS} attempts. The pull request itself is
complete.

{PARTIAL_MARKER}"""
    try:
        services.github.upsert_issue_comment(number, body, PARTIAL_MARKER)
    except SuperBeeError:
        pass
