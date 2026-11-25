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

    The issue is deliberately not requeued: the user answers and then adds the
    ready label themselves.
    """
    number = state["issue"]["number"]
    body = _comment(services, state)
    comment_url = services.github.upsert_issue_comment(number, body, NEEDS_INPUT_MARKER)
    services.github.mark_needs_input(number, services.config.labels)
    cleanup_worktree(services, state)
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
