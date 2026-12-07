# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Fold a fresh-context builder check back into the design document."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from super_bee.nodes._common import agent_context
from super_bee.schemas import BuilderCheckResult
from super_bee.services import Services
from super_bee.state import GraphState


def check_design(services: Services, state: GraphState) -> dict[str, Any]:
    """Run the builder check and commit only the design it amended.

    Answers the document already contains and calls a sensible builder can
    settle are appended to the design. A question a human must decide leaves
    the document untouched and is carried in ``open_questions`` so the existing
    request-input path can post it.
    """
    path = Path(state["design_path"])
    design = path.read_text(encoding="utf-8")
    result = services.agents.builder_check(agent_context(services, state), design, path)

    if result.answered or result.minor_decisions:
        path.write_text(design.rstrip() + "\n\n" + _addendum(result), encoding="utf-8")
        number = state["issue"]["number"]
        services.git.commit_file(
            path,
            f"docs: address builder check for issue #{number}",
            author_name=services.config.git_name,
            author_email=services.config.git_email,
        )

    decisions = [
        *state.get("decisions", []),
        *[decision.model_dump() for decision in result.minor_decisions],
    ]
    open_questions = [
        # The blocking pile is authoritative: a question there stops the run even
        # when the agent mislabels it as having a clear best candidate.
        question.model_copy(update={"has_clear_best_candidate": False}).model_dump()
        for question in result.blocking_questions
    ]
    return {
        "builder_check": result.model_dump(),
        "decisions": decisions,
        "open_questions": open_questions,
    }


def route_after_design_check(state: GraphState) -> str:
    """Continue to the plan unless the builder check needs a human."""
    if state.get("error"):
        return "failed"
    if any(
        not question.get("has_clear_best_candidate", False)
        for question in state.get("open_questions", [])
    ):
        return "request_input"
    return "plan"


def _addendum(result: BuilderCheckResult) -> str:
    """Render the answered and minor piles as a Markdown appendix."""
    lines = ["## Builder check", ""]
    if result.answered:
        lines += ["### Answers folded into the design", ""]
        for answer in result.answered:
            location = f" ({answer.location})" if answer.location else ""
            lines.append(f"- **{answer.question}** — {answer.answer}{location}")
        lines.append("")
    if result.minor_decisions:
        lines += ["### Decisions settled by the builder", ""]
        for decision in result.minor_decisions:
            lines.append(
                f"- **{decision.topic}**: {decision.chosen} — {decision.rationale}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
