"""A thin wrapper over the authenticated ``gh`` CLI and issue-comment helpers.

GitHub is only reached through ``gh``; coder-bee never stores or passes a
personal access token. Methods translate to a single ``gh`` invocation (plus
the occasional lookup) and parse its JSON output into immutable records.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from coder_bee.commands import CommandResult, CommandRunner
from coder_bee.config import LabelSet
from coder_bee.errors import CoderBeeError

NEEDS_INPUT_MARKER = "<!-- coder-bee:needs-input -->"
DECISIONS_MARKER = "<!-- coder-bee:decisions -->"

_ISSUE_FIELDS = "number,title,body,url,state,labels,comments"
_ISSUE_SUMMARY_FIELDS = "number,title,url,createdAt"
_MISSING_LABEL_COLOR = "ededed"


class GitHubError(CoderBeeError):
    """Raised when ``gh`` returns output coder-bee cannot interpret."""


@dataclass(frozen=True, slots=True)
class Comment:
    """An issue or pull-request comment."""

    author: str
    body: str
    url: str
    created_at: str


@dataclass(frozen=True, slots=True)
class Issue:
    """An issue with its labels and comments."""

    number: int
    title: str
    body: str
    url: str
    state: str
    labels: tuple[str, ...]
    comments: tuple[Comment, ...]


@dataclass(frozen=True, slots=True)
class IssueSummary:
    """The listing view of an issue."""

    number: int
    title: str
    url: str
    created_at: str


def human_answers(comments: Sequence[Comment]) -> list[Comment]:
    """Return human comments after the most recent needs-input question.

    Answers from an earlier question cycle are stale: only comments after the
    last :data:`NEEDS_INPUT_MARKER` count. With no question marker every
    comment is treated as context.
    """
    marker_index = _last_marker_index(comments)
    if marker_index is None:
        return list(comments)
    return [
        comment
        for comment in comments[marker_index + 1 :]
        if NEEDS_INPUT_MARKER not in comment.body
    ]


def latest_question_comment(comments: Sequence[Comment]) -> Comment | None:
    """Return the most recent needs-input question, if any."""
    for comment in reversed(comments):
        if NEEDS_INPUT_MARKER in comment.body:
            return comment
    return None


class GitHub:
    """Issue, label, comment, and pull-request operations for one repository."""

    def __init__(self, repo: str, runner: CommandRunner) -> None:
        self.repo = repo
        self.runner = runner

    def view_issue(self, number: int) -> Issue:
        """Fetch an issue with its labels and comments."""
        data = self._json(
            "issue",
            "view",
            str(number),
            "--repo",
            self.repo,
            "--comments",
            "--json",
            _ISSUE_FIELDS,
        )
        labels = tuple(
            _text(label.get("name"))
            for label in _object_list(data.get("labels"), "issue labels")
        )
        comments = tuple(
            _parse_comment(comment)
            for comment in _object_list(data.get("comments"), "issue comments")
        )
        return Issue(
            number=int(data.get("number", number)),
            title=_text(data.get("title")),
            body=_text(data.get("body")),
            url=_text(data.get("url")),
            state=_text(data.get("state")),
            labels=labels,
            comments=comments,
        )

    def list_ready(self, label: str) -> list[IssueSummary]:
        """List open issues carrying ``label``, oldest first."""
        items = self._json_list(
            "issue",
            "list",
            "--repo",
            self.repo,
            "--state",
            "open",
            "--label",
            label,
            "--limit",
            "100",
            "--json",
            _ISSUE_SUMMARY_FIELDS,
        )
        summaries = [
            IssueSummary(
                number=int(item["number"]),
                title=_text(item.get("title")),
                url=_text(item.get("url")),
                created_at=_text(item.get("createdAt")),
            )
            for item in items
        ]
        return sorted(summaries, key=lambda summary: summary.created_at)

    def list_in_progress(self, label: str) -> list[int]:
        """List the numbers of open issues still marked in progress."""
        items = self._json_list(
            "issue",
            "list",
            "--repo",
            self.repo,
            "--state",
            "open",
            "--label",
            label,
            "--limit",
            "100",
            "--json",
            "number",
        )
        return sorted(int(item["number"]) for item in items)

    def ensure_labels(self, labels: LabelSet) -> None:
        """Create any configured label the repository does not have yet."""
        existing = {
            _text(item.get("name"))
            for item in self._json_list(
                "label",
                "list",
                "--repo",
                self.repo,
                "--json",
                "name",
                "--limit",
                "500",
            )
        }
        for name in dict.fromkeys(labels.model_dump().values()):
            if name not in existing:
                self._run(
                    "label",
                    "create",
                    name,
                    "--repo",
                    self.repo,
                    "--color",
                    _MISSING_LABEL_COLOR,
                )

    def claim(self, number: int, labels: LabelSet) -> None:
        """Take ownership of an issue and clear stale agent labels."""
        self._edit_labels(
            number,
            add=(labels.in_progress,),
            remove=(labels.ready, labels.needs_input, labels.failed),
            assignee="@me",
        )

    def release(self, number: int, labels: LabelSet, *, requeue: bool) -> None:
        """Drop the in-progress label, requeueing an issue from the queue."""
        add = (labels.ready,) if requeue else ()
        self._edit_labels(number, add=add, remove=(labels.in_progress,))

    def mark_needs_input(self, number: int, labels: LabelSet) -> None:
        """Pause an issue until a human answers its questions."""
        self._edit_labels(
            number,
            add=(labels.needs_input,),
            remove=(labels.in_progress, labels.ready),
        )

    def mark_review(self, number: int, labels: LabelSet) -> None:
        """Mark an issue as waiting on review of its pull request."""
        self._edit_labels(
            number,
            add=(labels.review,),
            remove=(labels.in_progress, labels.ready),
        )

    def mark_failed(self, number: int, labels: LabelSet) -> None:
        """Mark an issue as failed and release its in-progress state."""
        self._edit_labels(
            number,
            add=(labels.failed,),
            remove=(labels.in_progress,),
        )

    def upsert_issue_comment(self, number: int, body: str, marker: str) -> str:
        """Create or update the last issue comment carrying ``marker``.

        Returns the URL of the created or updated comment.
        """
        payloads = self._issue_comment_payloads(number)
        return self._upsert_comment(
            payloads,
            body,
            marker,
            create_args=(
                "issue",
                "comment",
                str(number),
                "--repo",
                self.repo,
                "--body-file",
                "-",
            ),
        )

    def pr_for_branch(self, branch: str) -> str | None:
        """Return the open pull request for ``branch``, if one exists."""
        items = self._json_list(
            "pr",
            "list",
            "--repo",
            self.repo,
            "--head",
            branch,
            "--state",
            "open",
            "--limit",
            "1",
            "--json",
            "url",
        )
        if not items:
            return None
        url = _text(items[0].get("url"))
        if not url:
            raise GitHubError(f"gh pr list returned no URL for branch {branch!r}")
        return url

    def create_pr(self, *, title: str, body: str, branch: str, base: str) -> str:
        """Open a pull request and return its URL."""
        result = self._run(
            "pr",
            "create",
            "--repo",
            self.repo,
            "--head",
            branch,
            "--base",
            base,
            "--title",
            title,
            "--body-file",
            "-",
            input=body,
        )
        return _printed_url(result, "pull request")

    def upsert_pr_comment(self, pr_url: str, body: str, marker: str) -> str:
        """Create or update the last pull-request comment carrying ``marker``."""
        data = self._json(
            "pr",
            "view",
            pr_url,
            "--comments",
            "--json",
            "comments",
        )
        payloads = _object_list(data.get("comments"), "pull request comments")
        return self._upsert_comment(
            payloads,
            body,
            marker,
            create_args=("pr", "comment", pr_url, "--body-file", "-"),
        )

    def _edit_labels(
        self,
        number: int,
        *,
        add: Sequence[str] = (),
        remove: Sequence[str] = (),
        assignee: str | None = None,
    ) -> None:
        args = ["issue", "edit", str(number), "--repo", self.repo]
        for label in add:
            args += ["--add-label", label]
        for label in remove:
            args += ["--remove-label", label]
        if assignee is not None:
            args += ["--add-assignee", assignee]
        self._run(*args)

    def _issue_comment_payloads(self, number: int) -> list[dict[str, Any]]:
        data = self._json(
            "issue",
            "view",
            str(number),
            "--repo",
            self.repo,
            "--comments",
            "--json",
            "comments",
        )
        return _object_list(data.get("comments"), "issue comments")

    def _upsert_comment(
        self,
        payloads: list[dict[str, Any]],
        body: str,
        marker: str,
        *,
        create_args: tuple[str, ...],
    ) -> str:
        target = _last_marker_payload(payloads, marker)
        if target is None:
            result = self._run(*create_args, input=body)
            return _printed_url(result, "comment")

        comment_id = target.get("id")
        if not isinstance(comment_id, int):
            raise GitHubError("gh returned a comment without a numeric id")
        data = self._json(
            "api",
            f"repos/{self.repo}/issues/comments/{comment_id}",
            "-X",
            "PATCH",
            "-f",
            f"body={body}",
        )
        url = _text(data.get("html_url"))
        if not url:
            raise GitHubError("gh api returned no comment html_url")
        return url

    def _run(self, *args: str, input: str | None = None) -> CommandResult:
        return self.runner.run(("gh", *args), input=input)

    def _json(self, *args: str) -> dict[str, Any]:
        data = self._load_json(*args)
        if not isinstance(data, dict):
            raise GitHubError(f"gh {' '.join(args)} did not return a JSON object")
        return data

    def _json_list(self, *args: str) -> list[dict[str, Any]]:
        return _object_list(self._load_json(*args), f"gh {' '.join(args)} output")

    def _load_json(self, *args: str) -> Any:
        result = self._run(*args)
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise GitHubError(
                f"gh {' '.join(args)} returned invalid JSON: {exc}"
            ) from exc


def _object_list(value: Any, context: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(
        isinstance(item, dict) for item in value
    ):
        raise GitHubError(f"expected a JSON array of objects for {context}")
    return value


def _parse_comment(payload: dict[str, Any]) -> Comment:
    author = payload.get("author")
    login = _text(author.get("login")) if isinstance(author, dict) else ""
    return Comment(
        author=login,
        body=_text(payload.get("body")),
        url=_text(payload.get("url")),
        created_at=_text(payload.get("createdAt")),
    )


def _last_marker_index(comments: Sequence[Comment]) -> int | None:
    for index in range(len(comments) - 1, -1, -1):
        if NEEDS_INPUT_MARKER in comments[index].body:
            return index
    return None


def _last_marker_payload(
    payloads: list[dict[str, Any]], marker: str
) -> dict[str, Any] | None:
    for payload in reversed(payloads):
        if marker in _text(payload.get("body")):
            return payload
    return None


def _printed_url(result: CommandResult, kind: str) -> str:
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        raise GitHubError(f"gh did not print a {kind} URL")
    return lines[-1]


def _text(value: object) -> str:
    return "" if value is None else str(value)
