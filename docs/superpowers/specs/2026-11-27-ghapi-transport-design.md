# ghapi transport: design

Date: 2026-11-27 Status: implemented

## Intent

Replace `src/coder_bee/github.py`'s hand-built `gh` argv, JSON parsing, REST URL
construction, and pagination with the `ghapi` client. Keep the public `GitHub`
methods, dataclasses, marker constants, and comment helpers unchanged so every
caller sees the same behavior.

## Why

The current wrapper builds strings such as `gh issue view ... --json ...`,
`gh api -X PATCH repos/.../issues/comments/...`, and `--paginate --slurp`
itself. That plumbing is repetitive and easy to get subtly wrong. `ghapi`
provides endpoint methods, dict-like responses, and pagination helpers, so the
module can describe GitHub operations instead of command lines.

## Correction to the premise

`ghapi` 2.x is a direct GitHub REST client; it does **not** shell out to
`gh api`. To keep coder-bee's security model, the default client asks the
already-authenticated `gh` CLI for its token with `gh auth token`, passes that
token to `GhApi` in memory, and never writes it to disk, config, logs, or a
child-process environment. This keeps the existing `gh auth login` flow and the
README's "coder-bee never stores a token itself" guarantee.

## Goals

- Keep every public `GitHub` method and dataclass usable with the same
  signatures and return shapes.
- Keep marker semantics, comment ordering, label transitions, and error
  interpretation unchanged.
- Make the client injectable so tests use a fake and never touch GitHub.
- Remove the transport-only helpers: `_run`, `_json`, `_json_list`,
  `_load_json`, `--paginate --slurp` parsing, and `CommandRunner` use from
  `github.py`.
- Add `ghapi` as a direct dependency.

## Non-goals

- Changing which GitHub operations coder-bee performs.
- Adding a token store, OAuth app, GitHub App, or raw agent `gh`/network access.
- Changing the CLI, graph, node, or prompt behavior.
- Supporting asynchronous GitHub calls. The client is constructed with
  `sync=True`.
- A general-purpose GitHub client abstraction beyond this module's seam.

## Client and test seam

```python
class GitHub:
    def __init__(self, repo: str, client: Any | None = None) -> None:
        self.repo = repo
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = _default_client(self.repo)
        return self._client
```

- `client=None` is the production path. `_default_client` splits `owner/name`,
  resolves the token with `gh auth token`, and returns
  `GhApi(owner=owner, repo=repo, token=token, sync=True)`.
- Client construction is lazy, so constructing `GitHub` does not run `gh`. That
  preserves the CLI's existing error boundary around read-only calls.
- Tests pass a `FakeGhApi` object whose `issues`, `pulls`, and `users` groups
  record calls and return REST-shaped payloads. They assert effects (labels
  applied, comment created or updated, PR created) rather than argv strings.
- No test imports `GhApi` or reaches the network.

## Error mapping

Every client call goes through one helper:

```python
def _call(self, operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except GitHubError:
        raise
    except Exception as exc:
        raise GitHubError(f"GitHub API call failed: {exc}") from exc
```

- `APIError`, transport errors, and malformed responses become `GitHubError`,
  which remains a `CoderBeeError`.
- `recent_merged_pulls` catches `CoderBeeError` and returns `[]`, as today.
- Responses that lack a required URL or numeric REST comment id raise
  `GitHubError` with a specific message.
- A missing `gh` executable or failed `gh auth token` raises `GitHubError` when
  the lazy client is first needed.

## Method mapping

| `GitHub` method        | `ghapi` operation                                                                                | Notes                                                                                                                                                               |
| ---------------------- | ------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `view_issue`           | `issues.get`, `issues.list_comments`                                                             | Comments paginated with `sync_paged`, `per_page=100`. State upper-cased to match `gh issue view`'s `OPEN`/`CLOSED`.                                                 |
| `list_ready`           | `issues.list_for_repo(labels=..., state="open", sort="created", direction="desc", per_page=100)` | Mirrors `gh issue list`'s newest-100 window, filters out pull requests returned by the REST issues endpoint, maps `created_at`/`html_url`, then sorts oldest first. |
| `list_in_progress`     | `issues.list_for_repo(...)`                                                                      | Same filter; returns sorted numbers.                                                                                                                                |
| `ensure_labels`        | `issues.list_labels_for_repo` (paged), `issues.create_label`                                     | Creates only missing names with color `ededed`.                                                                                                                     |
| `claim`                | `issues.list_labels_on_issue`, `issues.set_labels`, `issues.add_assignees`                       | Computes current labels plus/minus the same sets; resolves `@me` to the authenticated login.                                                                        |
| `release`              | `issues.list_labels_on_issue`, `issues.set_labels`                                               | Adds `ready` only when `requeue=True`; always removes `in_progress`.                                                                                                |
| `mark_needs_input`     | same label edit                                                                                  | Adds `needs_input`, removes `in_progress` and `ready`.                                                                                                              |
| `mark_review`          | same label edit                                                                                  | Adds `review`, removes `in_progress` and `ready`.                                                                                                                   |
| `mark_failed`          | same label edit                                                                                  | Adds `failed`, removes `in_progress`.                                                                                                                               |
| `upsert_issue_comment` | `issues.list_comments` (paged), `issues.update_comment` or `issues.create_comment`               | Updates the last comment carrying the marker; returns `html_url`.                                                                                                   |
| `pr_for_branch`        | `pulls.list(head="<owner>:<branch>", state="open", per_page=1)`                                  | Returns first `html_url`, else `None`.                                                                                                                              |
| `create_pr`            | `pulls.create`, then `issues.add_labels` if labels were requested                                | Returns `html_url`; labels are applied immediately after creation.                                                                                                  |
| `recent_merged_pulls`  | `pulls.list(state="closed", sort="created", direction="desc", per_page=window)`                  | Filters `merged_at`, excluded labels, malformed items; caps at `limit`; truncates bodies to 4000 chars.                                                             |
| `upsert_pr_comment`    | issue-comment endpoints with the PR number                                                       | PR conversation comments are issue comments.                                                                                                                        |

The over-fetch window stays `min(limit * 4, 40)`, matching the current
`gh pr list --limit` window. Because REST `state=closed` includes unmerged pull
requests, filtering can yield fewer examples than the window; that matches the
existing contract ("up to `limit`").

## Decisions

- **Use `ghapi` 2.x with `sync=True`.** The rest of coder-bee is synchronous.
- **Resolve auth through `gh auth token`.** `ghapi` does not read `gh`'s config
  store itself. Reading the token into memory at client creation is the smallest
  change that preserves `gh auth login` and avoids persistent token storage.
- **Lazy default client.** Keeps `GitHub(...)` side-effect free and preserves
  the CLI's `CoderBeeError`/`OSError` handling around dry-run listing.
- **`set_labels` for transitions.** The REST add/remove endpoints can fail when
  a label is absent; computing the final label set from the current labels is
  idempotent and preserves unrelated labels. `@me` is resolved to the
  authenticated login because REST does not accept the CLI shorthand.
- **No compatibility shim for `CommandRunner`.** `GitHub` no longer takes a
  runner; call sites construct `GitHub(repo)` or `GitHub(repo, client=fake)`.

## Risks

- `ghapi` is a direct REST client, so GitHub sees API traffic from coder-bee's
  process instead of the `gh` process. Authentication and scopes are the same,
  and no token is persisted, but this is a real transport change.
- `create_pr` now creates the PR and then applies labels in a second call. A
  label failure leaves the PR open without its labels; the caller sees the
  `GitHubError` and the existing publish flow handles the failure.
- The over-fetch sample now includes closed-unmerged PRs, so excluded labels can
  reduce the number of style examples.
- `ghapi` version 2 pulls in `fastcore`, `fastspec`, and `fasttransport`; the
  dependency surface grows.
