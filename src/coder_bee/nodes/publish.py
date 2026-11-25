"""Open or reuse the pull request and record the decisions it needs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from coder_bee.claims import ClaimRecord
from coder_bee.errors import CoderBeeError
from coder_bee.github import DECISIONS_MARKER, PARTIAL_MARKER
from coder_bee.nodes._common import minor_findings, review_from_state
from coder_bee.schemas import Decision, Finding
from coder_bee.services import Services
from coder_bee.state import GraphState

_COMMENT_ATTEMPTS = 3


def publish_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Push the branch, open or reuse its PR, and mark the issue for review.

    An existing open PR is reused without pushing. A remote branch with no PR
    belongs to someone else: the run fails instead of overwriting it.
    """
    number = state["issue"]["number"]
    branch = state["branch"]
    pr_url = services.github.pr_for_branch(branch)

    if pr_url is None:
        if services.git.remote_branch_exists(branch):
            return {
                "outcome": "failed",
                "error": (
                    f"remote branch {branch} exists without an open pull request; "
                    "refusing to overwrite it"
                ),
            }
        services.git.push(branch)
        pr_url = services.github.create_pr(
            title=f"{state['issue']['title']} (#{number})",
            body=_pr_body(services, state),
            branch=branch,
            base=services.config.base_branch,
            labels=(services.config.labels.generated,),
        )

    services.github.mark_review(number, services.config.labels)
    decisions = _agent_decisions(state)
    comment_url = None
    if decisions:
        comment_url = _post_decisions(services, state, pr_url, decisions)
        if comment_url is None:
            _remove_published_worktree(services, state)
            _record_pr(services, state, pr_url)
            return {"outcome": "partial", "pr_url": pr_url, "comment_url": None}

    _remove_published_worktree(services, state)
    _record_pr(services, state, pr_url)
    return {"outcome": "pr", "pr_url": pr_url, "comment_url": comment_url}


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
            worktree=state.get("worktree_path", ""),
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


def _post_decisions(
    services: Services,
    state: GraphState,
    pr_url: str,
    decisions: list[Decision],
) -> str | None:
    body = _decisions_comment(decisions)
    for _ in range(_COMMENT_ATTEMPTS):
        try:
            return services.github.upsert_pr_comment(pr_url, body, DECISIONS_MARKER)
        except CoderBeeError:
            continue
    _note_missing_decision_log(services, state)
    return None


def _note_missing_decision_log(services: Services, state: GraphState) -> None:
    number = state["issue"]["number"]
    body = f"""## Decision log missing

The pull request is ready for review, but the decision log could not be posted
after {_COMMENT_ATTEMPTS} attempts. The pull request itself is complete.

{PARTIAL_MARKER}"""
    try:
        services.github.upsert_issue_comment(number, body, PARTIAL_MARKER)
    except CoderBeeError:
        pass


def _decisions_comment(decisions: list[Decision]) -> str:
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


def _pr_body(services: Services, state: GraphState) -> str:
    issue = state["issue"]
    brainstorm = state.get("brainstorm") or {}
    evidence = state.get("test_evidence") or {}
    returncode = evidence.get("returncode", 0)
    command = evidence.get("command") or services.verify.command
    review = review_from_state(state)
    sections = [
        f"Closes #{issue['number']}",
        f"Implements [{issue['title']}]({issue['url']}).",
        _section("Summary", brainstorm.get("summary") or "(no summary)"),
        _section("Approach", brainstorm.get("approach") or "(no approach)"),
        _section(
            "Design and plan",
            "\n".join(
                [
                    f"- Design: `{_relative_path(state, 'design_path')}`",
                    f"- Plan: `{_relative_path(state, 'plan_path')}`",
                ]
            ),
        ),
        _section(
            "Verification",
            "\n".join(
                [
                    f"- `verify_command`: `{command}`",
                    (
                        f"- Result: {'passed' if returncode == 0 else 'failed'} "
                        f"(exit code {returncode})"
                    ),
                    "",
                    _fenced(evidence.get("output", "").strip() or "(no output)"),
                ]
            ),
        ),
        _section("Review", _review_summary(review)),
        _section(
            "Deviation from superpowers",
            "`brainstorming` normally gates implementation on human approval of "
            "the design. coder-bee replaces that gate with deferred approval at "
            "pull-request review: the design and plan are committed to this "
            "branch and linked here, so the reviewer approves them together "
            "with the code.",
        ),
    ]
    minors = minor_findings(review)
    if minors:
        sections.append(_section("Non-blocking findings", _findings_list(minors)))
    return "\n\n".join(sections) + "\n"


def _section(title: str, body: str) -> str:
    return f"## {title}\n\n{body.strip()}"


def _fenced(text: str, language: str = "") -> str:
    """Wrap text in a fence longer than any backtick run it contains."""
    longest = max((len(run) for run in _backtick_runs(text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"


_BACKTICKS = re.compile(r"`+")


def _backtick_runs(text: str) -> list[str]:
    return _BACKTICKS.findall(text)


def _review_summary(review) -> str:
    if review is None:
        return "No review result was recorded."
    return f"- Verdict: `{review.verdict}`\n- Summary: {review.summary.strip()}"


def _findings_list(findings: list[Finding]) -> str:
    return "\n".join(f"- {_finding_line(finding)}" for finding in findings)


def _finding_line(finding: Finding) -> str:
    location = finding.file or ""
    if location and finding.line is not None:
        location = f"{location}:{finding.line}"
    prefix = f"`{location}` — " if location else ""
    return f"**[{finding.severity}] {finding.title}** {prefix}{finding.detail.strip()}"


def _relative_path(state: GraphState, key: str) -> str:
    path = Path(state[key])
    try:
        return path.relative_to(Path(state["worktree_path"])).as_posix()
    except ValueError:
        return path.as_posix()
