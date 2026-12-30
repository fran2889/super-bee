# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""A thin wrapper over the authenticated GitHub API and issue-comment helpers.

GitHub is reached through :mod:`ghapi` using the token the already-authenticated ``gh``
CLI provides. super-bee reads that token with ``gh auth token`` into memory and never
writes it to disk, config, logs, or a child-process environment. Methods translate to
endpoint calls and parse their responses into immutable records.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ghapi.all import GhApi
from ghapi.page import sync_paged

from super_bee.config import FALLBACK_LABEL_STYLE, LABEL_STYLES, LabelSet
from super_bee.errors import SuperBeeError

NEEDS_INPUT_MARKER = "<!-- super-bee:needs-input -->"
DECISIONS_MARKER = "<!-- super-bee:decisions -->"
VERIFICATION_MARKER = "<!-- super-bee:verification -->"
REVIEW_MARKER = "<!-- super-bee:review -->"
FAILED_MARKER = "<!-- super-bee:failed -->"
PARTIAL_MARKER = "<!-- super-bee:partial -->"
AGENT_MARKERS = (
    NEEDS_INPUT_MARKER,
    DECISIONS_MARKER,
    VERIFICATION_MARKER,
    REVIEW_MARKER,
    FAILED_MARKER,
    PARTIAL_MARKER,
)

_PR_URL_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([^/]+/[^/]+)/pull/(\d+)(?:[/?#].*)?$"
)


class GitHubError(SuperBeeError):
    """Raised when the GitHub API returns output super-bee cannot interpret."""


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

    def __init__(self, repo: str, client: Any | None = None) -> None:
        """Bind the GitHub API client to ``owner/name`` repository ``repo``."""
        self.repo = repo
        self._client = client
        self._login: str | None = None

    @property
    def client(self) -> Any:
        """Return the injected client, or build the real synchronous one lazily."""
        if self._client is None:
            self._client = _default_client(self.repo)
        return self._client

    def view_issue(self, number: int) -> Issue:
        """Fetch an issue with its labels and comments."""
        data = _object(self._call(self.client.issues.get, issue_number=number), "issue")
        labels = tuple(
            _text(label.get("name"))
            for label in _object_list(data.get("labels"), "issue labels")
        )
        comments = tuple(_parse_comment(payload) for payload in self._comments(number))
        return Issue(
            number=int(data.get("number", number)),
            title=_text(data.get("title")),
            body=_text(data.get("body")),
            url=_text(data.get("html_url")),
            state=_text(data.get("state")).upper(),
            labels=labels,
            comments=comments,
        )

    def list_ready(self, label: str) -> list[IssueSummary]:
        """List open issues carrying ``label``, oldest first."""
        items = self._issue_list(label)
        summaries = [
            IssueSummary(
                number=int(item["number"]),
                title=_text(item.get("title")),
                url=_text(item.get("html_url")),
                created_at=_text(item.get("created_at")),
            )
            for item in items
        ]
        return sorted(summaries, key=lambda summary: summary.created_at)

    def list_in_progress(self, label: str) -> list[int]:
        """List the numbers of open issues still marked in progress."""
        return sorted(int(item["number"]) for item in self._issue_list(label))

    def ensure_labels(self, labels: LabelSet) -> None:
        """Create missing labels and align known ones with their style."""
        existing = {
            _text(item.get("name")): item
            for item in self._paged_objects(
                self.client.issues.list_labels_for_repo, "repository labels"
            )
        }
        for name in dict.fromkeys(labels.model_dump().values()):
            style = LABEL_STYLES.get(name)
            current = existing.get(name)
            if current is None:
                create_style = style or FALLBACK_LABEL_STYLE
                self._call(
                    self.client.issues.create_label,
                    name=name,
                    color=create_style.color,
                    description=create_style.description,
                )
            elif style is not None and (
                _text(current.get("color")).lower() != style.color
                or _text(current.get("description")) != style.description
            ):
                self._call(
                    self.client.issues.update_label,
                    name=name,
                    color=style.color,
                    description=style.description,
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
        target = _last_marker_payload(self._comments(number), marker)
        if target is not None:
            return self._update_comment(target, body)
        data = self._call(
            self.client.issues.create_comment, issue_number=number, body=body
        )
        return _comment_url(data)

    def pr_for_branch(self, branch: str) -> str | None:
        """Return the open pull request for ``branch``, if one exists."""
        owner = self.repo.partition("/")[0]
        items = _object_list(
            self._call(
                self.client.pulls.list,
                head=f"{owner}:{branch}",
                state="open",
                per_page=1,
            ),
            "pull requests",
        )
        if not items:
            return None
        url = _text(items[0].get("html_url"))
        if not url:
            raise GitHubError(f"GitHub returned no URL for branch {branch!r}")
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
        data = _object(
            self._call(
                self.client.pulls.create,
                head=branch,
                base=base,
                title=title,
                body=body,
            ),
            "pull request",
        )
        url = _text(data.get("html_url"))
        if not url:
            raise GitHubError("GitHub returned no pull request html_url")
        if labels:
            number = data.get("number")
            if not isinstance(number, int) or isinstance(number, bool):
                raise GitHubError(
                    "GitHub returned a pull request without a numeric number"
                )
            self._call(
                self.client.issues.add_labels,
                issue_number=number,
                labels=list(labels),
            )
        return url

    def recent_merged_pulls(
        self, limit: int, *, exclude_labels: Sequence[str] = ()
    ) -> list[PullRequestSummary]:
        """Return up to ``limit`` merged PRs without the excluded labels.

        The window is over-fetched and filtered locally so unmerged or excluded PRs
        cannot crowd out human ones. A GitHub failure yields no examples.
        """
        if limit < 1:
            return []
        window = min(limit * 4, 40)
        try:
            items = _object_list(
                self._call(
                    self.client.pulls.list,
                    state="closed",
                    sort="created",
                    direction="desc",
                    per_page=window,
                ),
                "pull requests",
            )
        except SuperBeeError:
            return []
        excluded = set(exclude_labels)
        pulls: list[PullRequestSummary] = []
        for item in items:
            number = item.get("number")
            if (
                not item.get("merged_at")
                or not isinstance(number, int)
                or isinstance(number, bool)
            ):
                continue
            try:
                labels = _object_list(item.get("labels"), "pull request labels")
            except GitHubError:
                continue
            names = {_text(label.get("name")) for label in labels}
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

        Pull-request conversation comments are issue comments, so the REST issue-comment
        endpoint performs lookup, update, and creation.
        """
        number = self._pr_number(pr_url)
        target = _last_marker_payload(self._comments(number), marker)
        if target is not None:
            return self._update_comment(target, body)

        data = self._call(
            self.client.issues.create_comment, issue_number=number, body=body
        )
        return _comment_url(data)

    def _issue_list(self, label: str) -> list[dict[str, Any]]:
        """List open issues for ``label``, excluding pull requests."""
        items = _object_list(
            self._call(
                self.client.issues.list_for_repo,
                state="open",
                labels=label,
                sort="created",
                direction="desc",
                per_page=100,
            ),
            "issues",
        )
        return [item for item in items if "pull_request" not in item]

    def _edit_labels(
        self,
        number: int,
        *,
        add: Sequence[str] = (),
        remove: Sequence[str] = (),
        assignee: str | None = None,
    ) -> None:
        current = {
            _text(label.get("name"))
            for label in self._paged_objects(
                self.client.issues.list_labels_on_issue,
                "issue labels",
                issue_number=number,
            )
        }
        desired = (current | set(add)) - set(remove)
        if desired != current:
            self._call(
                self.client.issues.set_labels,
                issue_number=number,
                labels=sorted(desired),
            )
        if assignee is not None:
            login = self._authenticated_login() if assignee == "@me" else assignee
            self._call(
                self.client.issues.add_assignees,
                issue_number=number,
                assignees=[login],
            )

    def _authenticated_login(self) -> str:
        if self._login is None:
            data = _object(
                self._call(self.client.users.get_authenticated),
                "authenticated user",
            )
            login = _text(data.get("login"))
            if not login:
                raise GitHubError("GitHub returned no authenticated user login")
            self._login = login
        return self._login

    def _comments(self, number: int) -> list[dict[str, Any]]:
        """List every comment on an issue or pull request."""
        return self._paged_objects(
            self.client.issues.list_comments,
            "issue comments",
            issue_number=number,
        )

    def _paged_objects(
        self, operation: Any, context: str, **kwargs: Any
    ) -> list[dict[str, Any]]:
        payloads: list[dict[str, Any]] = []
        try:
            for page in sync_paged(operation, per_page=100, **kwargs):
                payloads.extend(_object_list(page, context))
        except GitHubError:
            raise
        except Exception as exc:
            raise GitHubError(f"GitHub API call failed: {exc}") from exc
        return payloads

    def _update_comment(self, payload: dict[str, Any], body: str) -> str:
        data = self._call(
            self.client.issues.update_comment,
            comment_id=_comment_id(payload),
            body=body,
        )
        return _comment_url(data)

    def _pr_number(self, pr_url: str) -> int:
        match = _PR_URL_RE.fullmatch(pr_url.strip())
        if match is None or match.group(1).lower() != self.repo.lower():
            raise GitHubError(
                f"expected a pull request URL in {self.repo}, got {pr_url!r}"
            )
        return int(match.group(2))

    def _call(self, operation: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return operation(*args, **kwargs)
        except GitHubError:
            raise
        except Exception as exc:
            raise GitHubError(f"GitHub API call failed: {exc}") from exc


def _default_client(repo: str) -> GhApi:
    """Build a synchronous client authenticated through the ``gh`` CLI."""
    owner, sep, name = repo.partition("/")
    if not sep or not owner or not name or "/" in name:
        raise GitHubError(f"expected a repository in owner/name form, got {repo!r}")
    return GhApi(owner=owner, repo=name, token=_gh_token(), sync=True)


def _gh_token() -> str:
    """Read the authenticated ``gh`` token into memory, without persisting it."""
    try:
        result = subprocess.run(
            ("gh", "auth", "token"),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise GitHubError(f"cannot run gh to read GitHub credentials: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        message = f"gh auth token failed with exit code {result.returncode}"
        raise GitHubError(f"{message}: {detail}" if detail else message)
    token = result.stdout.strip()
    if not token:
        raise GitHubError("gh auth token returned no token")
    return token


def _object(value: Any, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GitHubError(f"expected a JSON object for {context}")
    return value


def _object_list(value: Any, context: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, (str, bytes, Mapping)):
        raise GitHubError(f"expected a JSON array of objects for {context}")
    try:
        items = list(value)
    except TypeError as exc:
        raise GitHubError(f"expected a JSON array of objects for {context}") from exc
    if not all(isinstance(item, dict) for item in items):
        raise GitHubError(f"expected a JSON array of objects for {context}")
    return items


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
            "GitHub returned a comment without a numeric REST id; "
            "GraphQL node IDs cannot be used with the REST comments endpoint"
        )
    return comment_id


def _comment_url(payload: Any) -> str:
    url = _text(_object(payload, "comment").get("html_url"))
    if not url:
        raise GitHubError("GitHub returned no comment html_url")
    return url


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


def _text(value: object) -> str:
    return "" if value is None else str(value)
