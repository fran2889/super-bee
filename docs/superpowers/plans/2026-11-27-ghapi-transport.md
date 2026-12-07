# ghapi Transport Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the hand-built `gh` argv/JSON transport in
`src/coder_bee/github.py` with an injectable synchronous `ghapi` client while
preserving the public `GitHub` API and every observable effect.

**Architecture:** `GitHub` keeps its repo slug and lazily builds a
`ghapi.GhApi(owner=..., repo=..., token=..., sync=True)` on first use. The token
comes from `gh auth token` in memory, so the existing `gh auth login` flow and
the no-persistent-token rule survive. Every operation call goes through one
`_call` helper that maps library exceptions to `GitHubError`. Tests inject a
fake client.

**Tech Stack:** Python 3.12, `ghapi` 2.x (`sync=True`), pytest.

**Spec:** `docs/superpowers/specs/2026-11-27-ghapi-transport-design.md`

## Global Constraints

- Public methods, dataclasses, marker constants, `human_answers`, and
  `latest_question_comment` keep their signatures and outputs.
- `view_issue` reads every comment page, not GitHub's default 30.
- `list_ready` returns open issues with the ready label, oldest first, and never
  pull requests.
- `ensure_labels` creates only missing labels with color `ededed`.
- `claim`/`release`/`mark_*` apply the same label sets; `claim` assigns the
  authenticated user.
- Issue/PR comment upserts update the last comment carrying the marker,
  otherwise create one.
- `recent_merged_pulls` over-fetches, filters non-merged and excluded labels,
  caps at `limit`, truncates bodies to 4000 chars, and returns `[]` on failure.
- No raw `ghapi` exception escapes `GitHub`; all remain `GitHubError`.
- No token is written to disk, config, logs, or child environments.
- Tests never hit GitHub and assert effects, not argv strings.

## Review Focus

- A fake client records label sets, comments, and PR creation; no test asserts
  `gh` argv.
- `view_issue` flattens three or more comment pages.
- `list_ready` drops entries with a `pull_request` key and sorts by
  `created_at`.
- A missing marker creates a comment; a present marker patches the last matching
  comment id.
- `claim` resolves `@me` to the authenticated login before `add_assignees`.
- `recent_merged_pulls` drops `merged_at: None` and returns `[]` when the client
  raises.
- A `gh auth token` failure becomes `GitHubError`.

______________________________________________________________________

### Task 1: Write the fake-client tests first

**Files:**

- Modify: `tests/test_github.py`
- Test: `tests/test_github.py`

**Interfaces:**

- Consumes: `GitHub(repo, client=...)`, `Issue`, `IssueSummary`, `Comment`,
  `PullRequestSummary`, markers.

- Produces: a `FakeGhApi` with `issues`, `pulls`, and `users` groups that
  records calls and returns REST-shaped payloads.

- [ ] **Step 1: Replace `FakeRunner` with `FakeGhApi`**

Implement a small endpoint recorder:

```python
class FakeEndpoint:
    def __init__(self, name, api):
        self.name, self.api = name, api

    def __call__(self, *args, **kwargs):
        self.api.calls.append((self.name, args, kwargs))
        return self.api.handle(self.name, *args, **kwargs)


class FakeGhApi:
    def __init__(self):
        self.calls = []
        self.issue = {...}
        self.comment_pages = [[]]
        self.repo_labels = []
        self.issue_labels = []
        self.pulls = []
        self.created_comments = []
        self.updated_comments = []
        self.created_labels = []
        self.set_label_calls = []
        self.assigned = []
        self.authenticated_login = "coder-bee"
        self.fail = None
        self.issues = SimpleNamespace(
            get=FakeEndpoint("issues.get", self),
            list_for_repo=FakeEndpoint("issues.list_for_repo", self),
            list_comments=FakeEndpoint("issues.list_comments", self),
            list_labels_for_repo=FakeEndpoint("issues.list_labels_for_repo", self),
            list_labels_on_issue=FakeEndpoint("issues.list_labels_on_issue", self),
            create_label=FakeEndpoint("issues.create_label", self),
            set_labels=FakeEndpoint("issues.set_labels", self),
            add_assignees=FakeEndpoint("issues.add_assignees", self),
            create_comment=FakeEndpoint("issues.create_comment", self),
            update_comment=FakeEndpoint("issues.update_comment", self),
        )
        self.pulls = SimpleNamespace(
            list=FakeEndpoint("pulls.list", self),
            create=FakeEndpoint("pulls.create", self),
        )
        self.users = SimpleNamespace(
            get_authenticated=FakeEndpoint("users.get_authenticated", self)
        )
```

Use `handle` to serve pages, record creates/updates, and raise a configured
`RuntimeError` when a test asks for a failure path.

- [ ] **Step 2: Rewrite the behavioral tests**

Cover, with the same expected outputs as today:

- `view_issue` maps `html_url`/`created_at`/`user.login`, uppercases state, and
  flattens multiple comment pages.
- `list_ready` sorts by `created_at`, maps `html_url`, and drops pull requests.
- `list_in_progress` returns sorted numbers.
- `ensure_labels` creates only missing names, all with `ededed`.
- `claim` final labels include `in_progress` and exclude stale labels; the
  authenticated login is assigned.
- `release`, `mark_needs_input`, `mark_review`, and `mark_failed` final labels.
- `upsert_issue_comment` creates when absent and updates the last marker
  comment; a missing/non-numeric id raises `GitHubError`.
- `pr_for_branch` returns the first open PR URL or `None`.
- `create_pr` returns the URL, sends title/body/branch/base, and applies labels.
- `recent_merged_pulls` filters unmerged/malformed/excluded items, truncates
  bodies, and returns `[]` on a client failure.
- `upsert_pr_comment` creates/updates on the PR number and rejects foreign or
  non-PR URLs.
- A fake client failure is wrapped as `GitHubError`.
- `human_answers`/`latest_question_comment` tests stay unchanged.

The optional live smoke test should construct `GitHub(repo)` and skip unless
`CODER_BEE_GH_SMOKE_REPO` is set, as today.

- [ ] **Step 3: Run the tests to verify they fail for the right reason**

Run: `uv run pytest tests/test_github.py -q`

Expected: FAIL because `GitHub` still accepts a `CommandRunner` and calls
`runner.run`, not a fake `ghapi` client.

- [ ] **Step 4: Commit the tests**

```bash
git add tests/test_github.py
git commit -m "test(github): cover the ghapi client seam"
```

______________________________________________________________________

### Task 2: Implement the client-backed `GitHub`

**Files:**

- Modify: `src/coder_bee/github.py`

**Interfaces:**

- Consumes: `ghapi.GhApi`, `ghapi.page.sync_paged`, `gh auth token`.

- Produces: `GitHub(repo: str, client: Any | None = None)`;
  `_default_client(repo) -> GhApi`; `_call(operation, *args, **kwargs)`.

- [ ] **Step 1: Replace the imports and constructor**

Remove `json`, `CommandResult`, `CommandRunner`, and the field constants. Add:

```python
import subprocess
from ghapi.all import GhApi
from ghapi.page import sync_paged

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

- [ ] **Step 2: Add auth and error helpers**

```python
def _gh_token() -> str:
    try:
        result = subprocess.run(
            ("gh", "auth", "token"), capture_output=True, text=True, check=False
        )
    except OSError as exc:
        raise GitHubError(f"cannot run gh to read GitHub credentials: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise GitHubError(
            f"gh auth token failed with exit code {result.returncode}"
            + (f": {detail}" if detail else "")
        )
    token = result.stdout.strip()
    if not token:
        raise GitHubError("gh auth token returned no token")
    return token


def _default_client(repo: str) -> GhApi:
    owner, sep, name = repo.partition("/")
    if not sep or not owner or not name or "/" in name:
        raise GitHubError(f"expected a repository in owner/name form, got {repo!r}")
    return GhApi(owner=owner, repo=name, token=_gh_token(), sync=True)
```

`GitHub._call` catches every non-`GitHubError` exception and raises
`GitHubError(f"GitHub API call failed: {exc}")`.

- [ ] **Step 3: Implement each public method with endpoint operations**

Follow the mapping table in the design doc. Use `sync_paged(..., per_page=100)`
for comments and repository labels. Map REST field names:

- issue: `html_url`, `state` upper-cased, `labels[].name`, `created_at`
- comment: `user.login`, `html_url`, `created_at`, numeric `id`
- pull: `html_url`, `merged_at`, `labels[].name`

For label transitions, fetch `issues.list_labels_on_issue`, compute
`(current | added) - removed`, and call `issues.set_labels` only when the set
changes. Resolve `@me` once per instance through
`users.get_authenticated().login` and call `issues.add_assignees`.

For `create_pr`, call `pulls.create(head=..., base=..., title=..., body=...)`,
then `issues.add_labels(issue_number=number, labels=list(labels))` when labels
were requested.

- [ ] **Step 4: Keep the marker helpers**

Leave `AGENT_MARKERS`, `NEEDS_INPUT_MARKER`, `DECISIONS_MARKER`,
`FAILED_MARKER`, `PARTIAL_MARKER`, `human_answers`, `_is_agent_comment`,
`_last_marker_index`, `latest_question_comment`, and `_pr_number` behavior
unchanged. Delete only transport helpers.

- [ ] **Step 5: Run the GitHub tests**

Run: `uv run pytest tests/test_github.py -q`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/coder_bee/github.py
git commit -m "feat(github): use ghapi for REST operations"
```

______________________________________________________________________

### Task 3: Update production call sites and CLI test seam

**Files:**

- Modify: `src/coder_bee/cli.py`
- Modify: `src/coder_bee/graph.py`
- Test: `tests/test_cli.py`

**Interfaces:**

- Consumes: `GitHub(repo, client=None)`.

- Produces: call sites that do not pass a `CommandRunner` to `GitHub`.

- [ ] **Step 1: Update `cli.py`**

Replace `GitHub(repo.slug, command_runner)` with `GitHub(repo.slug)`,
`GitHub(resolution.repo.slug, resolution.runner)` with
`GitHub(resolution.repo.slug)`, and the other `_prepared_repository` call site
the same way. `command_runner` remains for git, agents, and services.

- [ ] **Step 2: Update `graph.py`**

Replace `GitHub(repo.slug, runner)` with `GitHub(repo.slug)`.

- [ ] **Step 3: Update the dry-run missing-`gh` test**

`test_repository_dry_run_reports_a_missing_gh` currently monkeypatches a
`MissingGhRunner`. Give the fake client a `list_ready` endpoint that raises
`GitHubError("gh auth token failed")`, and monkeypatch `cli.GitHub` with
`lambda slug: GitHub(slug, client=fake)`.

- [ ] **Step 4: Run the CLI, graph, and GitHub tests**

Run:
`uv run pytest tests/test_github.py tests/test_cli.py tests/test_graph.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/cli.py src/coder_bee/graph.py tests/test_cli.py
git commit -m "refactor: construct GitHub without the command runner"
```

______________________________________________________________________

### Task 4: Full verification and design status

**Files:**

- Modify: `docs/superpowers/specs/2026-11-27-ghapi-transport-design.md`

- [ ] **Step 1: Run the full suite**

Run: `uv run pytest -q`

Expected: PASS.

- [ ] **Step 2: Check the diff for leftover transport code**

Run:
`rg -n "_run\\(|_json\\(|_load_json|--paginate|--slurp|CommandRunner" src/coder_bee/github.py`

Expected: no matches.

- [ ] **Step 3: Mark the design implemented**

Change `Status: approved` to `Status: implemented`.

- [ ] **Step 4: Commit**

```bash
git add docs/superpowers/specs/2026-11-27-ghapi-transport-design.md
git commit -m "docs: record the ghapi transport design"
```

______________________________________________________________________

## Self-Review

- Spec coverage: dependency and design (Task 2), client seam (Tasks 1-2), error
  mapping (Task 2), call sites (Task 3), full suite (Task 4).
- Behavior coverage: every required method and dataclass is exercised by the
  rewritten tests; the marker helpers stay untouched.
- Testability: all tests inject a fake client; only the opt-in smoke test uses
  the real client.
- Security: the only credential path is `gh auth token` into an in-memory
  `GhApi`; no token is persisted or given to agents.
