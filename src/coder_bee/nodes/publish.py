"""Push the branch, let the agent open the PR, then post the evidence."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from coder_bee.claims import ClaimRecord
from coder_bee.errors import CoderBeeError
from coder_bee.github import DECISIONS_MARKER, PARTIAL_MARKER
from coder_bee.nodes._common import agent_context, minor_findings, review_from_state
from coder_bee.schemas import Decision, Finding, ImplementationReport, TaskEvidence
from coder_bee.services import Services
from coder_bee.state import GraphState
from coder_bee.tools import make_open_pull_request_tool, make_recent_pull_requests_tool

_COMMENT_ATTEMPTS = 3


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
    body = _evidence_comment(state)
    comment_url = None
    posted = False
    if body is not None:
        for _ in range(_COMMENT_ATTEMPTS):
            try:
                comment_url = services.github.upsert_pr_comment(
                    pr_url, body, DECISIONS_MARKER
                )
                posted = True
                break
            except CoderBeeError:
                continue
        if not posted:
            _note_missing_evidence(services, state)

    _remove_published_worktree(services, state)
    return {
        "outcome": "partial" if body is not None and not posted else "pr",
        "pr_url": pr_url,
        "comment_url": comment_url,
    }


def _evidence_comment(state: GraphState) -> str | None:
    sections: list[str] = []
    evidence = state.get("test_evidence")
    if evidence:
        output = evidence.get("output", "").strip()
        block = [
            "## Verification",
            "",
            f"- `verify_command`: `{evidence.get('command', '')}`",
            (
                f"- Result: {'passed' if evidence.get('returncode') == 0 else 'failed'} "
                f"(exit code {evidence.get('returncode', '')})"
            ),
        ]
        if output:
            block += ["", _fenced(output)]
        sections.append("\n".join(block))

    report = _implementation_report(state)
    if report is not None and report.tasks:
        sections.append(_task_verification_section(report.tasks))

    if report is not None and report.unfinished.strip():
        sections.append(_unfinished_section(report.unfinished))

    review = review_from_state(state)
    if review is not None:
        block = [
            "## Review",
            "",
            f"- Verdict: `{review.verdict}`",
            f"- Summary: {review.summary.strip()}",
        ]
        minors = minor_findings(review)
        if minors:
            block += ["", "### Non-blocking findings", ""]
            block += [_finding_line(finding) for finding in minors]
        sections.append("\n".join(block))

    if report is not None and report.deferred_minors:
        sections.append(_deferred_minors_section(report.deferred_minors))

    if review is not None and review.declined_to_judge:
        sections.append(_declined_to_judge_section(review.declined_to_judge))

    decisions = _agent_decisions(state)
    if decisions:
        sections.append(_decisions_section(decisions))

    if not sections:
        return None
    return "\n\n".join(sections) + f"\n\n{DECISIONS_MARKER}\n"


def _record_pr(services: Services, state: GraphState, pr_url: str) -> None:
    number = state["issue"]["number"]
    repo = services.github.repo
    try:
        existing = services.claim_store.read(repo, number)
    except CoderBeeError:
        existing = None
    services.claim_store.write(
        repo,
        ClaimRecord(
            issue=number,
            source=existing.source if existing else state["claim_source"],
            branch=state.get("branch", ""),
            worktree="",
            pr_url=pr_url,
        ),
    )


def _remove_published_worktree(services: Services, state: GraphState) -> None:
    """Remove the issue worktree after publication, keeping its branch for the PR."""
    branch = state.get("branch")
    expected = Path(state["worktree_path"]) if state.get("worktree_path") else None
    target = None
    for worktree in services.git.list_worktrees():
        if worktree.path.resolve() == services.git.repo_dir.resolve():
            continue
        if branch and worktree.branch == branch:
            target = worktree.path
            break
        if expected is not None and worktree.path.resolve() == expected.resolve():
            target = worktree.path
    if target is not None:
        services.git.remove_worktree(target)
    services.git.prune()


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


def _task_verification_section(tasks: list[TaskEvidence]) -> str:
    lines = ["## Task verification", ""]
    for task in tasks:
        lines.append(f"- **{_single_line(task.title)}** — `{task.status}`")
        if task.reason:
            lines.append(f"  - Reason: {_single_line(task.reason)}")
        for command in task.commands:
            result = "passed" if command.returncode == 0 else "failed"
            lines.append(
                f"  - `{_single_line(command.command)}` — {result} "
                f"(exit code {command.returncode})"
            )
        if task.files:
            lines.append(
                "  - Files: " + ", ".join(f"`{path}`" for path in task.files)
            )
        if task.notes:
            lines.append(f"  - Notes: {_single_line(task.notes)}")
    return "\n".join(lines)


def _unfinished_section(unfinished: str) -> str:
    return f"""## Unfinished work

The implementation report records work left undone:

{unfinished.strip()}"""


def _deferred_minors_section(minors: list[Finding]) -> str:
    lines = [
        "## Deferred minors",
        "",
        "These non-blocking findings were left for a later change.",
        "",
    ]
    lines.extend(f"- {_finding_line(finding)}" for finding in minors)
    return "\n".join(lines)


def _declined_to_judge_section(questions: list[str]) -> str:
    lines = [
        "## Reviewer declined to judge",
        "",
        "The reviewer left these for a human decision.",
        "",
    ]
    lines.extend(f"- {_single_line(question)}" for question in questions)
    return "\n".join(lines)


def _single_line(value: str) -> str:
    """Collapse whitespace so one value stays on one Markdown line."""
    return " ".join(value.split())


def _note_missing_evidence(services: Services, state: GraphState) -> None:
    number = state["issue"]["number"]
    body = f"""## Evidence comment missing

The pull request is ready for review, but the evidence comment could not be
posted after {_COMMENT_ATTEMPTS} attempts. The pull request itself is complete.

{PARTIAL_MARKER}"""
    try:
        services.github.upsert_issue_comment(number, body, PARTIAL_MARKER)
    except CoderBeeError:
        pass


def _decisions_section(decisions: list[Decision]) -> str:
    rows = "\n".join(
        "| "
        + " | ".join(
            _table_cell(value)
            for value in (
                decision.topic,
                decision.chosen,
                decision.rationale,
                ", ".join(decision.alternatives) or "—",
            )
        )
        + " |"
        for decision in decisions
    )
    return f"""## Decisions made without user input

Brainstorming settled these without asking. Each was a judgment call with a
defensible default; none blocked implementation.

| Area | Decision | Rationale | Alternatives considered |
|---|---|---|---|
{rows}
"""


def _table_cell(value: str) -> str:
    """Make one Markdown table cell safe: no column breaks or line breaks."""
    return (
        value.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r\n", "<br>")
        .replace("\n", "<br>")
        .replace("\r", "<br>")
        .strip()
    )


def _fenced(text: str, language: str = "") -> str:
    """Wrap text in a fence longer than any backtick run it contains."""
    longest = max((len(run) for run in _backtick_runs(text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"


_BACKTICKS = re.compile(r"`+")


def _backtick_runs(text: str) -> list[str]:
    return _BACKTICKS.findall(text)


def _finding_line(finding: Finding) -> str:
    location = finding.file or ""
    if location and finding.line is not None:
        location = f"{location}:{finding.line}"
    prefix = f"`{location}` — " if location else ""
    return f"**[{finding.severity}] {finding.title}** {prefix}{finding.detail.strip()}"
