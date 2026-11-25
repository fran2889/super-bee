"""Conversions and small helpers shared by the workflow nodes."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from coder_bee.agents import AgentContext
from coder_bee.github import Comment, Issue
from coder_bee.gitops import slugify
from coder_bee.schemas import BrainstormResult
from coder_bee.services import Services
from coder_bee.state import GraphState

DESIGN_DIRECTORY = Path("docs/superpowers/specs")
PLAN_DIRECTORY = Path("docs/superpowers/plans")


def issue_from_state(state: GraphState) -> Issue:
    """Rebuild the issue record carried in ``state``.

    The checkpointed payload keeps every comment, including the agent's own
    marker questions; the prompt builder filters those out. Human answers are
    also tracked separately in ``human_answers``.
    """
    data = state["issue"]
    return Issue(
        number=data["number"],
        title=data["title"],
        body=data["body"],
        url=data["url"],
        state=data["state"],
        labels=tuple(data["labels"]),
        comments=tuple(comment_from_state(item) for item in data.get("comments", ())),
    )


def comment_from_state(data: dict[str, Any]) -> Comment:
    return Comment(
        author=data["author"],
        body=data["body"],
        url=data["url"],
        created_at=data["created_at"],
    )


def agent_context(services: Services, state: GraphState) -> AgentContext:
    """Build the per-run context every agent phase receives."""
    return AgentContext(
        issue=issue_from_state(state),
        human_answers=tuple(
            comment_from_state(answer) for answer in state.get("human_answers", [])
        ),
        previous_questions=state.get("previous_questions", ""),
        instructions=services.config.instructions,
        worktree=Path(state["worktree_path"]),
    )


def brainstorm_from_state(state: GraphState) -> BrainstormResult:
    """Revalidate the brainstorm model dumped into ``state``."""
    return BrainstormResult.model_validate(state["brainstorm"])


def document_path(state: GraphState, kind: str) -> Path:
    """Return the worktree path for a ``design`` or ``plan`` document."""
    directory = DESIGN_DIRECTORY if kind == "design" else PLAN_DIRECTORY
    slug = slugify(state["issue"]["title"])
    return (
        Path(state["worktree_path"])
        / directory
        / f"{datetime.now(UTC).date().isoformat()}-{slug}-{kind}.md"
    )


def write_document(path: Path, text: str) -> None:
    """Write an agent-produced Markdown document with one trailing newline."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.rstrip() + "\n", encoding="utf-8")
