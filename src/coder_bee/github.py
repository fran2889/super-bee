"""A thin wrapper over the authenticated ``gh`` CLI and issue-comment helpers.

GitHub is only reached through ``gh``; coder-bee never stores or passes a
personal access token. Methods translate to a single ``gh`` invocation (plus
the occasional lookup) and parse its JSON output into immutable records.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from coder_bee.commands import CommandResult, CommandRunner
from coder_bee.config import LabelSet
from coder_bee.errors import CoderBeeError

NEEDS_INPUT_MARKER = "<!-- coder-bee:needs-input -->"
DECISIONS_MARKER = "<!-- coder-bee:decisions -->"
FAILED_MARKER = "<!-- coder-bee:failed -->"
PARTIAL_MARKER = "<!-- coder-bee:partial -->"
AGENT_MARKERS = (
    NEEDS_INPUT_MARKER,
    DECISIONS_MARKER,
    FAILED_MARKER,
    PARTIAL_MARKER,
)

_ISSUE_FIELDS = "number,title,body,url,state,labels"
_ISSUE_SUMMARY_FIELDS = "number,title,url,createdAt"
_MISSING_LABEL_COLOR = "ededed"
_PR_URL_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([^/]+/[^/]+)/pull/(\d+)(?:[/?#].*)?$"
)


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


@dataclass(frozen=True, slots=True)
class PullRequestSummary:
    """One merged pull request used as a style example."""

    number: int
    title: str
    body: str


def human_answers(comments: Sequence[Comment]) -> list[Comment]:
    """Return human comments after the most recent needs-input question.

    Answers from an earlier question cycle are stale: only comments after the
    last :data:`NEEDS_INPUT_MARKER` count. With no question marker there is
    nothing to answer, so comments stay discussion context and no comment is
    treated as authoritative. Coder-bee's own marker comments (questions,
    decisions, failures, and partial notices) are never human input.
    """
    marker_index = _last_marker_index(comments)
    if marker_index is None:
        return []
    return [
        comment
        for comment in comments[marker_index + 1 :]
        if not _is_agent_comment(comment)
    ]


def _is_agent_comment(comment: Comment) -> bool:
    return any(marker in comment.body for marker in AGENT_MARKERS)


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
        """Fetch an issue with its labels and comments.

        ``gh issue view --json`` cannot be combined with ``--comments``, so
        comments are read from the REST endpoint, which also paginates past
        GitHub's 30-comment default.
        """
        data = self._json(
            "issue",
            "view",
            str(number),
            "--repo",
            self.repo,
            "--json",
            _ISSUE_FIELDS,
        )
        labels = tuple(
            _text(label.get("name"))
            for label in _object_list(data.get("labels"), "issue labels")
        )
        comments = tuple(
            _parse_comment(payload) for payload in self._rest_comment_payloads(number)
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
            remove=(
                labels.ready,
                labels.needs_input,
                labels.failed,
                labels.review,
            ),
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
        target = _last_marker_payload(self._rest_comment_payloads(number), marker)
        if target is not None:
            return self._patch_comment(target, body)
        result = self._run(
            "issue",
            "comment",
            str(number),
            "--repo",
            self.repo,
            "--body-file",
            "-",
            input=body,
        )
        return _printed_url(result, "comment")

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

    def create_pr(
        self,
        *,
        title: str,
        body: str,
        branch: str,
        base: str,
        labels: Sequence[str] = (),
    ) -> str:
        """Open a pull request and return its URL."""
        args = [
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
        ]
        for label in labels:
            args += ["--label", label]
        result = self._run(*args, input=body)
        return _printed_url(result, "pull request")

    def recent_merged_pulls(
        self, limit: int, *, exclude_labels: Sequence[str] = ()
    ) -> list[PullRequestSummary]:
        """Return up to ``limit`` merged PRs without the excluded labels.

        The window is over-fetched and filtered locally so excluded PRs cannot
        crowd out human ones. A ``gh`` failure yields no examples.
        """
        if limit < 1:
            return []
        window = min(limit * 4, 40)
        try:
            items = self._json_list(
                "pr",
                "list",
                "--repo",
                self.repo,
                "--state",
                "merged",
                "--limit",
                str(window),
                "--json",
                "number,title,body,labels",
            )
        except CoderBeeError:
            return []
        excluded = set(exclude_labels)
        pulls: list[PullRequestSummary] = []
        for item in items:
            number = item.get("number")
            labels = item.get("labels")
            if (
                not isinstance(number, int)
                or isinstance(number, bool)
                or not isinstance(labels, list)
            ):
                continue
            names = {
                _text(label.get("name")) for label in labels if isinstance(label, dict)
            }
            if names & excluded:
                continue
            pulls.append(
                PullRequestSummary(
                    number=number,
                    title=_text(item.get("title")),
                    body=_text(item.get("body"))[:4000],
                )
            )
            if len(pulls) == limit:
                break
        return pulls

    def upsert_pr_comment(self, pr_url: str, body: str, marker: str) -> str:
        """Create or update the last pull-request comment carrying ``marker``.

        Pull-request conversation comments are issue comments, so the REST
        issue-comment endpoint performs lookup, update, and creation.
        """
        number = self._pr_number(pr_url)
        target = _last_marker_payload(self._rest_comment_payloads(number), marker)
        if target is not None:
            return self._patch_comment(target, body)

        data = self._json(
            "api",
            "-X",
            "POST",
            f"repos/{self.repo}/issues/{number}/comments",
            "-f",
            f"body={body}",
        )
        url = _text(data.get("html_url"))
        if not url:
            raise GitHubError("gh api returned no comment html_url")
        return url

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

    def _rest_comment_payloads(self, number: int) -> list[dict[str, Any]]:
        """List every comment on an issue or pull request over REST.

        ``--slurp`` makes multi-page output a single JSON document: an array
        of pages, each an array of comments. A single non-slurped page is
        accepted too, so callers can rely on one flat list.
        """
        data = self._load_json(
            "api",
            f"repos/{self.repo}/issues/{number}/comments",
            "--paginate",
            "--slurp",
        )
        if not isinstance(data, list):
            raise GitHubError("gh api did not return a JSON array for issue comments")
        pages = (
            data if data and all(isinstance(page, list) for page in data) else [data]
        )
        payloads: list[dict[str, Any]] = []
        for page in pages:
            payloads.extend(_object_list(page, "issue comments"))
        return payloads

    def _patch_comment(self, payload: dict[str, Any], body: str) -> str:
        data = self._json(
            "api",
            "-X",
            "PATCH",
            f"repos/{self.repo}/issues/comments/{_comment_id(payload)}",
            "-f",
            f"body={body}",
        )
        url = _text(data.get("html_url"))
        if not url:
            raise GitHubError("gh api returned no comment html_url")
        return url

    def _pr_number(self, pr_url: str) -> int:
        match = _PR_URL_RE.fullmatch(pr_url.strip())
        if match is None or match.group(1).lower() != self.repo.lower():
            raise GitHubError(
                f"expected a pull request URL in {self.repo}, got {pr_url!r}"
            )
        return int(match.group(2))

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
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise GitHubError(f"expected a JSON array of objects for {context}")
    return value


def _parse_comment(payload: dict[str, Any]) -> Comment:
    user = payload.get("user")
    login = _text(user.get("login")) if isinstance(user, dict) else ""
    return Comment(
        author=login,
        body=_text(payload.get("body")),
        url=_text(payload.get("html_url")),
        created_at=_text(payload.get("created_at")),
    )


def _comment_id(payload: dict[str, Any]) -> int:
    comment_id = payload.get("id")
    if not isinstance(comment_id, int) or isinstance(comment_id, bool):
        raise GitHubError(
            "gh returned a comment without a numeric REST id; "
            "GraphQL node IDs cannot be used with the REST comments endpoint"
        )
    return comment_id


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
