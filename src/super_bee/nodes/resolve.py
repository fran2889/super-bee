# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Resolve the target issue and collect the human input attached to it."""

from __future__ import annotations

from typing import Any

from super_bee.errors import InputError
from super_bee.github import (
    NEEDS_INPUT_MARKER,
    Comment,
    Issue,
    human_answers,
    latest_question_comment,
)
from super_bee.services import Services
from super_bee.state import GraphState
from super_bee.targets import IssueSpec, parse_target


def resolve_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Read the issue, its human answers, and its previous agent questions.

    A closed issue is invalid input rather than a failed run: the CLI maps
    :class:`InputError` to exit code 2.
    """
    target = parse_target(state["issue_url"])
    if not isinstance(target, IssueSpec):
        raise InputError(
            f"issue_url must point at an issue, got {state['issue_url']!r}"
        )
    issue = services.github.view_issue(target.number)
    if issue.state.upper() != "OPEN":
        raise InputError(f"issue #{issue.number} is not open (state: {issue.state})")

    question = latest_question_comment(issue.comments)
    return {
        "issue": _issue_payload(issue),
        "human_answers": [
            _comment_payload(comment) for comment in human_answers(issue.comments)
        ],
        "previous_questions": _question_text(question),
    }


def _issue_payload(issue: Issue) -> dict[str, Any]:
    return {
        "number": issue.number,
        "title": issue.title,
        "body": issue.body,
        "url": issue.url,
        "state": issue.state,
        "labels": list(issue.labels),
        "comments": [_comment_payload(comment) for comment in issue.comments],
    }


def _comment_payload(comment: Comment) -> dict[str, Any]:
    return {
        "author": comment.author,
        "body": comment.body,
        "url": comment.url,
        "created_at": comment.created_at,
    }


def _question_text(comment: Comment | None) -> str:
    if comment is None:
        return ""
    return comment.body.replace(NEEDS_INPUT_MARKER, "").strip()
