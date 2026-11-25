"""Stop before implementation when brainstorming needs a human decision."""

from __future__ import annotations

from typing import Any

from coder_bee.github import NEEDS_INPUT_MARKER
from coder_bee.nodes._common import cleanup_worktree
from coder_bee.schemas import Decision, Question
from coder_bee.services import Services
from coder_bee.state import GraphState


def request_input(services: Services, state: GraphState) -> dict[str, Any]:
    """Post the blocking questions, pause the issue, and clean up its worktree.

    Posting and labelling are best-effort: cleanup runs even when either call
    fails. A failed side effect makes the outcome ``failed`` so the graph routes
    the issue to the failure path instead of leaving it silently unlabelled.
    """
    number = state["issue"]["number"]
    comment_url = None
    problems: list[str] = []

    try:
        comment_url = services.github.upsert_issue_comment(
            number, _comment(services, state), NEEDS_INPUT_MARKER
        )
    except Exception as exc:  # noqa: BLE001 - cleanup must still run
        problems.append(f"needs-input comment: {type(exc).__name__}: {exc}")

    try:
        services.github.mark_needs_input(number, services.config.labels)
    except Exception as exc:  # noqa: BLE001 - cleanup must still run
        problems.append(f"needs-input label: {type(exc).__name__}: {exc}")

    try:
        cleanup_worktree(services, state)
    except Exception as exc:  # noqa: BLE001 - report cleanup failure too
        problems.append(f"cleanup: {type(exc).__name__}: {exc}")

    if problems:
        return {
            "outcome": "failed",
            "comment_url": comment_url,
            "error": "; ".join(problems),
        }
    return {"outcome": "needs_input", "comment_url": comment_url}


def _comment(services: Services, state: GraphState) -> str:
    questions = [
        Question.model_validate(question)
        for question in state.get("open_questions", [])
        if not question.get("has_clear_best_candidate", False)
    ]
    settled = [
        Question.model_validate(question)
        for question in state.get("open_questions", [])
        if question.get("has_clear_best_candidate", False)
    ]
    decisions = [
        Decision.model_validate(decision) for decision in state.get("decisions", [])
    ]

    lines = [
        "## Agent needs input",
        "",
        (
            "I stopped before implementation because these questions have no clear "
            "best candidate."
        ),
    ]
    for index, question in enumerate(questions, start=1):
        options = ", ".join(question.options) or "(none)"
        recommendation = question.recommendation or "none"
        lines += [
            "",
            f"### {index}. {question.question}",
            "",
            question.context.strip(),
            "",
            f"Options: {options}",
            "",
            f"Recommendation: {recommendation}",
        ]

    lines += ["", "<details>", "<summary>Decisions already made</summary>", ""]
    if decisions:
        lines += [
            f"- **{decision.topic}**: {decision.chosen} — {decision.rationale}"
            for decision in decisions
        ]
    else:
        lines.append("No decisions were recorded before this question.")
    if settled:
        lines += ["", "Settled without asking:"]
        lines += [
            f"- **{question.question}** — {_settled_choice(question)}"
            for question in settled
        ]
    lines += ["", "</details>"]

    ready = services.config.labels.ready
    lines += [
        "",
        f"To continue, answer in a new comment and add the `{ready}` label.",
        "",
        NEEDS_INPUT_MARKER,
    ]
    return "\n".join(lines)


def _settled_choice(question: Question) -> str:
    return question.recommendation or (
        question.options[0] if question.options else "none"
    )
