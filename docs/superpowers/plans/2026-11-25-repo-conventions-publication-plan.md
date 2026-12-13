# Repo-conventions publication Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the agent own the branch name, PR title, and PR body, following
each target repository's own guidance, while coder-bee keeps the git and GitHub
primitives and carries no repository style rules.

**Architecture:** `prepare` creates the issue worktree detached at `base_sha`; a
new `name` node asks an agent for a branch and creates it; `publish` pushes the
branch and runs a publication agent with two thin tools (`open_pull_request`,
`recent_merged_pull_requests`). The claim sidecar becomes the run record,
gaining `pr_url`, so a re-run can reuse an open PR without a deterministic
branch name. Verification, review, and decisions move from the PR body into one
upserted PR comment.

**Tech Stack:** Python 3.12, LangGraph, Deep Agents, Pydantic v2, pytest, `gh`
CLI.

**Spec:**
`docs/superpowers/specs/2026-11-25-repo-conventions-publication-design.md`

## Global Constraints

- No repository style rules in Python. No title regex, heading list, character
  cap, citation ban, or commit type table.
- Agents never run `git` or `gh`. The publication agent gets only the tools
  defined in Task 7.
- The naming and publication agents read the worktree read-only.
- The publication agent's worktree mount denies writes for all operations.
- Keep the existing command sandbox in `tools.py` unchanged.
- No backwards-compatibility shims for the `agent/issue-<n>-` branch scheme.
- Run tests with `uv run pytest`; run one test with
  `uv run pytest tests/path.py::test_name -q`.
- Every commit follows Conventional Commits; use the message given in each task.
- Preserve unrelated working-tree changes.

## Review Focus

- A publication agent that returns without opening a PR: the node must fail the
  run and must not mark the issue for review. Task 8 pins it.
- A chosen branch that exists on `origin` but not locally: naming must reject
  it, not create a duplicate. Task 6 pins it.
- `gh` failing while fetching style examples: the tool returns an empty list and
  publication continues. Task 7 pins it.
- A sidecar PR URL pointing at a PR that is now closed or merged: `prepare` must
  start a fresh run, not publish to a dead PR. Task 6 pins it.
- The evidence comment failing after the PR exists: the outcome is `partial`,
  the PR stays open, and the claim record keeps its PR URL. Task 8 pins it.

______________________________________________________________________

### Task 1: Add the `agent:generated` label

**Files:**

- Modify: `src/coder_bee/config.py:46` and `src/coder_bee/config.py:91-104`
- Modify: `README.md` (label table)
- Modify: `.coder-bee.example.yml:36-43`
- Test: `tests/test_config.py`, `tests/test_github.py:276-330`

**Interfaces:**

- Consumes: nothing.

- Produces: `LabelSet.generated: str`, default `"agent:generated"`; `LabelKey`
  includes `"generated"`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_config.py`, add:

```python
def test_generated_label_defaults_and_can_be_overridden():
    assert LabelSet().generated == "agent:generated"
    assert (
        LabelSet().merged_with({"generated": "bot:made"}).generated == "bot:made"
    )
```

In `tests/test_github.py`, update
`test_ensure_labels_creates_only_missing_labels` so the queued output has
`[""] * 5` and the expected created names are:

```python
assert [call[3] for call in r.calls[1:]] == [
    "agent:in-progress",
    "agent:needs-input",
    "agent:review",
    "agent:failed",
    "agent:generated",
]
```

Add `{"name": "agent:generated"}` to the existing-names list in
`test_ensure_labels_creates_nothing_when_all_exist`, and change the dedup test's
`FakeRunner` outputs to `[""] * 6`.

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_config.py::test_generated_label_defaults_and_can_be_overridden tests/test_github.py::test_ensure_labels_creates_only_missing_labels -q`
Expected: FAIL with
`AttributeError: 'LabelSet' object has no attribute 'generated'`.

- [ ] **Step 3: Implement the label**

In `src/coder_bee/config.py`:

```python
LabelKey = Literal[
    "ready", "in_progress", "needs_input", "review", "failed", "generated"
]
```

```python
class LabelSet(BaseModel):
    """The GitHub labels coder-bee applies during a run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ready: LabelName = "agent:ready"
    in_progress: LabelName = "agent:in-progress"
    needs_input: LabelName = "agent:needs-input"
    review: LabelName = "agent:review"
    failed: LabelName = "agent:failed"
    generated: LabelName = "agent:generated"
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_config.py tests/test_github.py -q` Expected:
PASS.

- [ ] **Step 5: Document the label and commit**

Add to the label table in `README.md`:

```markdown
| `agent:generated` | Applied to pull requests coder-bee creates; excluded from style examples. |
```

Add to the commented label block in `.coder-bee.example.yml`:

```yaml
#   generated: agent:generated
```

```bash
git add src/coder_bee/config.py tests/test_config.py tests/test_github.py README.md .coder-bee.example.yml
git commit -m "feat(labels): add a generated label for PR provenance"
```

______________________________________________________________________

### Task 2: Record the PR URL in the claim sidecar

**Files:**

- Modify: `src/coder_bee/claims.py:23-31`, `src/coder_bee/claims.py:53-66`,
  `src/coder_bee/claims.py:110-140`
- Modify: `src/coder_bee/nodes/claim.py:14-24`
- Test: `tests/test_claims.py`, `tests/test_nodes_planning.py:55-85`

**Interfaces:**

- Consumes: nothing.

- Produces: `ClaimRecord.pr_url: str` (default `""`); `ClaimStore.write`
  persists it; `claim_issue` preserves an existing record's `branch`,
  `worktree`, and `pr_url`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_claims.py`:

```python
def test_claim_record_round_trips_the_pr_url(tmp_path):
    store = ClaimStore(tmp_path)
    store.write(
        "acme/widgets",
        ClaimRecord(7, "explicit", "fix/callback", "/w/issue-7", "https://x/pull/1"),
    )

    record = store.read("acme/widgets", 7)

    assert record is not None
    assert record.pr_url == "https://x/pull/1"
```

In `tests/test_nodes_planning.py`, add:

```python
def test_claim_preserves_a_published_record(fakes, state):
    fakes.claims.write(
        REPO,
        ClaimRecord(ISSUE_NUMBER, "queue", "fix/callback", "/w/issue-7", "https://x/pull/1"),
    )

    claim_issue(fakes.services, state)

    record = fakes.claims.read(REPO, ISSUE_NUMBER)
    assert record is not None
    assert (record.branch, record.worktree, record.pr_url) == (
        "fix/callback",
        "/w/issue-7",
        "https://x/pull/1",
    )
```

Use the imports already present in that file (`REPO`, `ISSUE_NUMBER`,
`ClaimRecord`); add `ClaimRecord` to the imports.

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_claims.py::test_claim_record_round_trips_the_pr_url tests/test_nodes_planning.py::test_claim_preserves_a_published_record -q`
Expected: FAIL with
`TypeError: ClaimRecord.__init__() takes 5 positional arguments but 6 were given`.

- [ ] **Step 3: Implement the field and the preservation**

In `claims.py`:

```python
@dataclass(frozen=True, slots=True)
class ClaimRecord:
    """The reason an issue was claimed and where its work lives."""

    issue: int
    source: ClaimSource
    branch: str
    worktree: str
    pr_url: str = ""
```

Add `"pr_url": record.pr_url` to the payload in `write`. In `_record`, read it
defensively:

```python
    pr_url = data.get("pr_url", "")
    if not isinstance(pr_url, str):
        raise ClaimError(f"invalid claim sidecar {path}: missing or invalid fields")
```

and return `ClaimRecord(..., pr_url=pr_url)`.

In `nodes/claim.py`:

```python
def claim_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Label the issue in progress and keep any existing run record.

    The branch, worktree, and PR URL survive a re-run so a published issue can
    be recognised without a deterministic branch name.
    """
    number = state["issue"]["number"]
    repo = services.github.repo
    try:
        existing = services.claim_store.read(repo, number)
    except ClaimError:
        existing = None
    services.github.claim(number, services.config.labels)
    services.claim_store.write(
        repo,
        ClaimRecord(
            issue=number,
            source=state["claim_source"],
            branch=existing.branch if existing else "",
            worktree=existing.worktree if existing else "",
            pr_url=existing.pr_url if existing else "",
        ),
    )
    return {}
```

Import `ClaimError` from `coder_bee.claims`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_claims.py tests/test_nodes_planning.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/claims.py src/coder_bee/nodes/claim.py tests/test_claims.py tests/test_nodes_planning.py
git commit -m "feat(claims): record the pull request URL on the run sidecar"
```

______________________________________________________________________

### Task 3: Detached worktrees and agent-chosen branches

**Files:**

- Modify: `src/coder_bee/gitops.py:42-45`, `src/coder_bee/gitops.py:191-215`
- Test: `tests/test_gitops.py`
- Test double: `tests/conftest.py` (`FakeGit`)

**Interfaces:**

- Consumes: nothing.

- Produces:

  - `Worktree.branch: str | None`
  - `Git.add_worktree(self, path: Path, branch: str | None, base_sha: str) -> Worktree`
  - `Git.create_branch(self, branch: str) -> None`
  - `Git.branch_name_valid(self, branch: str) -> bool`

- [ ] **Step 1: Write the failing tests**

In `tests/test_gitops.py`, follow the existing `make_repo` helper:

```python
def test_add_worktree_can_start_detached(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()

    worktree = g.add_worktree(tmp_path / "wt", None, base)

    assert worktree.branch is None
    assert (tmp_path / "wt" / "a.txt").read_text() == "a"
    assert g.list_worktrees()[-1].branch is None


def test_create_branch_starts_at_the_worktree_head(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    g.add_worktree(tmp_path / "wt", None, base)

    g.create_branch("fix/callback")

    assert g.head() == base
    assert g.branch_exists("fix/callback")


def test_branch_name_valid_rejects_bad_refs(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())

    assert g.branch_name_valid("fix/callback") is True
    assert g.branch_name_valid("fix/../callback") is False
    assert g.branch_name_valid("") is False
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_gitops.py -k "detached or create_branch or branch_name_valid" -q`
Expected: FAIL with `TypeError` for the detached call and `AttributeError` for
the new methods.

- [ ] **Step 3: Implement the git primitives**

Change the dataclass:

```python
@dataclass(frozen=True, slots=True)
class Worktree:
    """An issue worktree checked out at a base commit."""

    path: Path
    branch: str | None
    base_sha: str
```

`add_worktree`:

```python
    def add_worktree(
        self, path: Path, branch: str | None, base_sha: str
    ) -> Worktree:
        """Create a worktree at ``path`` from ``base_sha``.

        With ``branch=None`` the checkout is detached, so a name can be chosen
        before any branch exists.
        """
        path = Path(path)
        args = ["worktree", "add"]
        if branch is None:
            args.append("--detach")
        else:
            args += ["-b", branch]
        args += [str(path), base_sha]
        self._run(*args, cwd=self.repo_dir)
        worktree = Worktree(path=path, branch=branch, base_sha=base_sha)
        self._worktree = worktree
        return worktree
```

```python
    def create_branch(self, branch: str) -> None:
        """Create and switch to ``branch`` at the current worktree HEAD."""
        self._run("switch", "-c", branch)
        if self._worktree is not None:
            self._worktree = replace(self._worktree, branch=branch)

    def branch_name_valid(self, branch: str) -> bool:
        """Return whether ``branch`` is a valid git ref name."""
        if not branch:
            return False
        result = self._run(
            "check-ref-format", "--branch", branch, cwd=self.repo_dir, check=False
        )
        return result.returncode == 0
```

Import `replace` from `dataclasses`.

Update `tests/conftest.py`'s `FakeGit.add_worktree` to accept
`branch: str | None`, record `WorktreeRef(path, branch)`, add the branch only
when it is not `None`, and add `create_branch` / `branch_name_valid`:

```python
    def create_branch(self, branch: str) -> None:
        self.branches.add(branch)
        if self._worktree is not None:
            self._worktree = Worktree(
                path=self._worktree.path, branch=branch, base_sha=self._worktree.base_sha
            )

    def branch_name_valid(self, branch: str) -> bool:
        return bool(branch) and ".." not in branch
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_gitops.py -q` Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/gitops.py tests/test_gitops.py tests/conftest.py
git commit -m "feat(git): support detached worktrees and agent-chosen branches"
```

______________________________________________________________________

### Task 4: PR labels and merged-PR style examples

**Files:**

- Modify: `src/coder_bee/github.py:306-322`
- Test: `tests/test_github.py`
- Test double: `tests/conftest.py` (`FakeGitHub`)

**Interfaces:**

- Consumes: `LabelSet.generated` from Task 1.

- Produces:

  - `GitHub.create_pr(*, title, body, branch, base, labels: Sequence[str] = ()) -> str`
  - `PullRequestSummary(number: int, title: str, body: str)`
  - `GitHub.recent_merged_pulls(limit: int, *, exclude_labels: Sequence[str] = ()) -> list[PullRequestSummary]`

- [ ] **Step 1: Write the failing tests**

In `tests/test_github.py`, using the existing `FakeRunner`:

```python
def test_create_pr_passes_labels():
    r = FakeRunner(["https://github.com/acme/widgets/pull/12"])

    url = GitHub("acme/widgets", r).create_pr(
        title="fix: callback",
        body="body",
        branch="fix/callback",
        base="main",
        labels=("agent:generated",),
    )

    assert url == "https://github.com/acme/widgets/pull/12"
    assert r.calls[0][-2:] == ("--label", "agent:generated")


def test_recent_merged_pulls_excludes_generated_and_overfetches():
    payload = json.dumps(
        [
            {"number": 9, "title": "own", "body": "b", "labels": [{"name": "agent:generated"}]},
            {"number": 8, "title": "human", "body": "b2", "labels": []},
            {"number": 7, "title": "human 2", "body": "b3", "labels": []},
        ]
    )
    r = FakeRunner([payload])

    pulls = GitHub("acme/widgets", r).recent_merged_pulls(
        2, exclude_labels=("agent:generated",)
    )

    assert [pull.number for pull in pulls] == [8, 7]
    assert r.calls[0][:5] == ("gh", "pr", "list", "--repo", "acme/widgets")
    assert "--state" in r.calls[0] and "merged" in r.calls[0]
    assert "--limit" in r.calls[0]
```

```python
def test_recent_merged_pulls_degrades_to_empty_on_failure(monkeypatch):
    r = FakeRunner([])

    def boom(*args, **kwargs):
        raise GitHubError("gh failed")

    monkeypatch.setattr(GitHub, "_run", boom)

    assert GitHub("acme/widgets", r).recent_merged_pulls(3) == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_github.py -k "labels or recent_merged" -q`
Expected: FAIL with
`TypeError: create_pr() got an unexpected keyword argument 'labels'` and
`AttributeError: 'GitHub' object has no attribute 'recent_merged_pulls'`.

- [ ] **Step 3: Implement the primitives**

Add near the other small records:

```python
@dataclass(frozen=True, slots=True)
class PullRequestSummary:
    """One merged pull request used as a style example."""

    number: int
    title: str
    body: str
```

`create_pr`:

```python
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
            "pr", "create", "--repo", self.repo,
            "--head", branch, "--base", base,
            "--title", title, "--body-file", "-",
        ]
        for label in labels:
            args += ["--label", label]
        result = self._run(*args, input=body)
        return _printed_url(result, "pull request")
```

`recent_merged_pulls`:

```python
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
                "pr", "list", "--repo", self.repo,
                "--state", "merged", "--limit", str(window),
                "--json", "number,title,body,labels",
            )
        except CoderBeeError:
            return []
        excluded = set(exclude_labels)
        pulls = []
        for item in items:
            names = {_text(label.get("name")) for label in item.get("labels") or []}
            if names & excluded:
                continue
            pulls.append(
                PullRequestSummary(
                    number=int(item["number"]),
                    title=_text(item.get("title")),
                    body=_text(item.get("body")),
                )
            )
            if len(pulls) == limit:
                break
        return pulls
```

Import `Sequence` from `collections.abc` and `dataclass` from `dataclasses` in
`github.py`.

Update `FakeGitHub.create_pr` to accept and record `labels`, and add a
`recent_pulls` list plus `recent_merged_pulls`:

```python
    def create_pr(self, *, title, body, branch, base, labels=()):
        self.created_prs.append(
            {"title": title, "branch": branch, "base": base, "labels": list(labels)}
        )
        self.pr_bodies.append(body)
        self.pr_url = f"https://github.com/{REPO}/pull/{len(self.created_prs) + 10}"
        return self.pr_url

    def recent_merged_pulls(self, limit, *, exclude_labels=()):
        return [pull for pull in self.recent_pulls][:limit]
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_github.py -q` Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/github.py tests/test_github.py tests/conftest.py
git commit -m "feat(github): label created PRs and read merged PRs as examples"
```

______________________________________________________________________

### Task 5: The naming agent contract

**Files:**

- Modify: `src/coder_bee/schemas.py`
- Modify: `src/coder_bee/prompts.py`
- Modify: `src/coder_bee/agents.py:52-77`, `src/coder_bee/agents.py:120-170`
- Test: `tests/test_prompts.py`, `tests/test_agents.py`
- Test double: `tests/conftest.py` (`FakeAgents`)

**Interfaces:**

- Consumes: `AgentContext` (unchanged).

- Produces:

  - `NameResult(branch: str, rationale: str)`
  - `AgentBackend.name(self, ctx: AgentContext, previous: str = "", reason: str = "") -> NameResult`
  - `prompts.name_prompt(issue: Issue, instructions: str = "", previous: str = "", reason: str = "") -> str`
  - `DeepAgentBackend.name` mounts the worktree read-only.

- [ ] **Step 1: Write the failing tests**

In `tests/test_prompts.py`:

```python
def test_name_prompt_points_at_repository_guidance_and_carries_a_rejection():
    issue = Issue(
        number=7,
        title="Fix OAuth redirect",
        body="Sessions drop on return.",
        url="https://github.com/acme/widgets/issues/7",
        state="OPEN",
        labels=("bug",),
        comments=(),
    )

    prompt = prompts.name_prompt(issue, "repo instructions", "agent/issue-7-x", "not valid")

    assert "AGENTS.md" in prompt
    assert "CONTRIBUTING.md" in prompt
    assert "agent/issue-7-x" in prompt
    assert "not valid" in prompt
    assert "fix/" not in prompt
```

In `tests/test_agents.py`, add `NameResult` to the `coder_bee.schemas` import
and mirror `test_brainstorm_uses_structured_output_and_skill_route`:

```python
def test_name_uses_structured_output_and_denies_writes(monkeypatch, tmp_path):
    seen = {}
    result = NameResult(branch="fix/callback", rationale="Matches the repo.")

    class FakeAgent:
        def invoke(self, payload):
            seen["payload"] = payload
            return {"structured_response": result}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills", runner=None, session_id="s"
    )
    out = backend.name(ctx(tmp_path), "agent/issue-7-x", "already exists")

    assert out is result
    assert seen["response_format"].__name__ == "NameResult"
    denied = {(p.mode, tuple(p.operations), tuple(p.paths)) for p in seen["permissions"]}
    assert ("deny", ("write",), ("/**",)) in denied
    prompt = seen["payload"]["messages"][-1]["content"]
    assert "agent/issue-7-x" in prompt
    assert "already exists" in prompt
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_prompts.py tests/test_agents.py -k "name" -q`
Expected: FAIL with `ImportError` / `AttributeError` for `NameResult`,
`name_prompt`, and `name`.

- [ ] **Step 3: Implement the schema, prompt, and backend method**

`schemas.py`:

```python
class NameResult(BaseModel):
    """The branch name a repository's conventions call for."""

    branch: str = Field(description="Branch name, in the repository's convention.")
    rationale: str = Field(description="Why this name fits the repository.")
```

`prompts.py`:

```python
def name_prompt(
    issue: Issue,
    instructions: str = "",
    previous: str = "",
    reason: str = "",
) -> str:
    """Build the prompt for the branch-naming phase."""
    rejection = ""
    if previous:
        rejection = f"""## Rejected name

`{previous}` was rejected: {reason}. Choose a different name.
"""
    return f"""# Choose the branch name: {issue.title}

You are the coder-bee naming agent. The repository is mounted read-only at your
workspace root. Choose the branch name this repository's own guidance calls for.
Start with `AGENTS.md` and `CONTRIBUTING.md`; follow their branch, type, and
naming rules. Do not invent a convention the repository does not state.

{_issue_section(issue)}

{rejection}{_instructions_section(instructions)}

## What to return

Return one `NameResult` with the branch and a one-line rationale.
"""
```

`agents.py`, protocol:

```python
    def name(
        self, ctx: AgentContext, previous: str = "", reason: str = ""
    ) -> NameResult: ...
```

`DeepAgentBackend`:

```python
    def name(
        self, ctx: AgentContext, previous: str = "", reason: str = ""
    ) -> NameResult:
        prompt = prompts.name_prompt(
            ctx.issue, ctx.instructions, previous, reason
        )
        agent = self._agent(
            ctx,
            response_format=NameResult,
            read_only_worktree=True,
        )
        result = self._invoke(agent, prompt)
        structured = result.get("structured_response")
        if not isinstance(structured, NameResult):
            raise AgentError("naming agent returned no structured response")
        return structured
```

Extend `_agent`:

```python
    def _agent(
        self,
        ctx: AgentContext,
        *,
        response_format: type[Any] | None = None,
        tools: Sequence[Any] | None = None,
        read_only_worktree: bool = False,
    ) -> Any:
        permissions = list(SKILLS_READ_ONLY)
        if read_only_worktree:
            permissions.append(
                FilesystemPermission(
                    operations=["write"], paths=["/**"], mode="deny"
                )
            )
        kwargs: dict[str, Any] = {
            "model": self._chat_model(self.config.model),
            "backend": self._backend(ctx.worktree),
            "skills": [SKILLS_PATH],
            "permissions": permissions,
        }
        ...
```

Update `FakeAgents`:

```python
        self.name_result = NameResult(branch="fix/oauth-redirect-callback", rationale="Repo style.")
        self.name_calls: list[tuple[str, str]] = []

    def name(self, ctx, previous="", reason=""):
        self.calls.append(("name", ctx))
        self.name_calls.append((previous, reason))
        return self.name_result
```

Import `NameResult` in `tests/conftest.py`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_prompts.py tests/test_agents.py -q` Expected:
PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/schemas.py src/coder_bee/prompts.py src/coder_bee/agents.py tests/test_prompts.py tests/test_agents.py tests/conftest.py
git commit -m "feat(agents): add a naming agent that reads the repository guidance"
```

______________________________________________________________________

### Task 6: Detached prepare and the `name` node

**Files:**

- Modify: `src/coder_bee/nodes/prepare.py`
- Create: `src/coder_bee/nodes/name.py`
- Modify: `src/coder_bee/graph.py:120-140`
- Test: `tests/test_nodes_planning.py`, `tests/test_graph.py`
- Test double: `tests/conftest.py`

**Interfaces:**

- Consumes: `ClaimRecord` (Task 2), `Git.add_worktree(..., branch=None, ...)`,
  `create_branch`, `branch_name_valid` (Task 3), `AgentBackend.name` (Task 5).

- Produces:

  - `prepare_worktree` creates a detached worktree and returns
    `{"branch": "", "worktree_path": str, "worktree_base_sha": str, "existing_pr_url": None}`.
  - `route_after_prepare(state) -> Literal["publish", "name", "failed"]`
  - `name_branch(services, state) -> {"branch": str}`

- [ ] **Step 1: Write the failing tests**

In `tests/test_nodes_planning.py`, add these imports and local constants at the
top (the file does not import the conftest constants today):

```python
from coder_bee.claims import ClaimRecord
from coder_bee.gitops import WorktreeRef
from coder_bee.nodes.name import name_branch
from coder_bee.nodes.prepare import prepare_worktree, route_after_prepare
from coder_bee.schemas import NameResult

REPO = "acme/widgets"
ISSUE_NUMBER = 7
ISSUE_SLUG = "fix-oauth-redirect-callback"
```

Then add the tests:

```python
def test_prepare_starts_a_detached_worktree(fakes, state):
    result = prepare_worktree(fakes.services, state)

    assert result["branch"] == ""
    assert result["worktree_path"].endswith(f"issue-{ISSUE_NUMBER}-{ISSUE_SLUG}")
    assert fakes.git.worktrees[-1].branch is None
    assert route_after_prepare(result) == "name"


def test_prepare_reuses_a_published_record(fakes, state):
    fakes.claims.write(
        REPO,
        ClaimRecord(ISSUE_NUMBER, "queue", "fix/callback", "", "https://x/pull/1"),
    )
    fakes.github.pr_url = "https://x/pull/1"

    result = prepare_worktree(fakes.services, state)

    assert result == {"branch": "fix/callback", "existing_pr_url": "https://x/pull/1"}


def test_prepare_starts_fresh_when_the_recorded_pr_is_gone(fakes, state):
    fakes.claims.write(
        REPO,
        ClaimRecord(ISSUE_NUMBER, "queue", "fix/callback", "", "https://x/pull/1"),
    )
    fakes.github.pr_url = None

    result = prepare_worktree(fakes.services, state)

    assert result["branch"] == ""
    assert result["existing_pr_url"] is None


def test_prepare_removes_a_crashed_run_and_starts_detached(fakes, state):
    stale = fakes.services.worktree_root / f"issue-{ISSUE_NUMBER}-old"
    fakes.git.worktrees.append(WorktreeRef(stale, "fix/old"))
    fakes.git.branches.add("fix/old")
    fakes.claims.write(
        REPO, ClaimRecord(ISSUE_NUMBER, "queue", "fix/old", str(stale), "")
    )
    fakes.github.pr_url = None

    result = prepare_worktree(fakes.services, state)

    assert stale in fakes.git.removed
    assert "fix/old" not in fakes.git.branches
    assert result["branch"] == ""


def test_name_creates_the_agent_branch_and_records_it(fakes, state):
    state["branch"] = ""
    out = name_branch(fakes.services, state)

    assert out == {"branch": "fix/oauth-redirect-callback"}
    assert "fix/oauth-redirect-callback" in fakes.git.branches
    record = fakes.claims.read(REPO, ISSUE_NUMBER)
    assert record is not None
    assert record.branch == "fix/oauth-redirect-callback"
    assert record.worktree == state["worktree_path"]


def test_name_retries_with_the_rejection_reason(fakes, state):
    state["branch"] = ""
    fakes.git.remote_branches.add("fix/taken")
    fakes.agents.name_result = NameResult(branch="fix/taken", rationale="first")
    real_name = fakes.agents.name
    calls = []

    def name(ctx, previous="", reason=""):
        calls.append((previous, reason))
        if len(calls) == 1:
            return NameResult(branch="fix/taken", rationale="first")
        return NameResult(branch="fix/callback", rationale="second")

    fakes.agents.name = name

    out = name_branch(fakes.services, state)

    assert out == {"branch": "fix/callback"}
    assert calls[1][0] == "fix/taken"
    assert "already exists" in calls[1][1]


def test_name_falls_back_after_two_rejections(fakes, state):
    state["branch"] = ""
    fakes.agents.name_result = NameResult(branch="", rationale="bad")

    out = name_branch(fakes.services, state)

    assert out == {"branch": f"agent/issue-{ISSUE_NUMBER}-{ISSUE_SLUG}"}
```

In `tests/test_graph.py`, update `BRANCH = "fix/oauth-redirect-callback"`, add
`labels` to the expected `created_prs` entry (`["agent:generated"]`), and
replace the success assertion `fakes.claims.read(REPO, 7) is None` with:

```python
    record = fakes.claims.read(REPO, 7)
    assert record is not None
    assert record.branch == BRANCH
    assert record.pr_url == fakes.github.pr_url
```

Extend `test_rerun_after_a_pr_reuses_it_without_implementing_or_failing` with:

```python
    assert fakes.agents.name_calls == [("", "")]
```

The second run must not re-implement or re-review, which the existing assertions
already cover.

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_nodes_planning.py -k "prepare or name" tests/test_graph.py -q`
Expected: FAIL because `prepare_worktree` still creates a branch,
`route_after_prepare` returns `brainstorm`, and `name_branch` does not exist.

- [ ] **Step 3: Implement the node and the routing**

Rewrite `nodes/prepare.py`:

```python
"""Create the issue worktree the agents read and write."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from coder_bee.claims import ClaimError, ClaimRecord
from coder_bee.gitops import slugify
from coder_bee.services import Services
from coder_bee.state import GraphState


def prepare_worktree(services: Services, state: GraphState) -> dict[str, Any]:
    """Reuse a published PR, or start a detached worktree from the base commit.

    A sidecar with an open PR skips implementation. Anything else is a leftover
    from an earlier run: it is removed and recreated, so a crash restarts clean.
    """
    issue = state["issue"]
    number = issue["number"]
    repo = services.github.repo
    record = _record(services, repo, number)

    if record is not None and record.pr_url and record.branch:
        pr_url = services.github.pr_for_branch(record.branch)
        if pr_url is not None:
            return {"branch": record.branch, "existing_pr_url": pr_url}

    _remove_recorded(services, record)
    _remove_issue_worktrees(services, number)
    services.git.prune()

    base_sha = services.git.resolve_base(services.config.base_branch)
    path = Path(services.worktree_root) / f"issue-{number}-{slugify(issue['title'])}"
    worktree = services.git.add_worktree(path, None, base_sha)
    return {
        "branch": "",
        "worktree_path": str(worktree.path),
        "worktree_base_sha": worktree.base_sha,
        "existing_pr_url": None,
    }


def _record(services: Services, repo: str, number: int) -> ClaimRecord | None:
    try:
        return services.claim_store.read(repo, number)
    except ClaimError:
        return None


def _remove_recorded(services: Services, record: ClaimRecord | None) -> None:
    if record is None:
        return
    if record.worktree:
        target = Path(record.worktree).resolve()
        for worktree in services.git.list_worktrees():
            if worktree.path.resolve() == services.git.repo_dir.resolve():
                continue
            if worktree.path.resolve() == target:
                services.git.remove_worktree(worktree.path)
                break
    if record.branch:
        services.git.delete_branch(record.branch)


def _remove_issue_worktrees(services: Services, number: int) -> None:
    prefix = f"issue-{number}-"
    for worktree in services.git.list_worktrees():
        if worktree.path.name.startswith(prefix):
            services.git.remove_worktree(worktree.path)


def route_after_prepare(state: GraphState) -> Literal["publish", "name", "failed"]:
    """Skip implementation when a published PR is still open; otherwise name it."""
    if state.get("error"):
        return "failed"
    if state.get("existing_pr_url"):
        return "publish"
    return "name"
```

Create `nodes/name.py`:

```python
"""Choose the branch name the repository's own guidance calls for."""

from __future__ import annotations

import logging
from typing import Any

from coder_bee.claims import ClaimError, ClaimRecord
from coder_bee.gitops import slugify
from coder_bee.nodes._common import agent_context
from coder_bee.services import Services
from coder_bee.state import GraphState

logger = logging.getLogger("coder_bee")

_ATTEMPTS = 2


def name_branch(services: Services, state: GraphState) -> dict[str, Any]:
    """Ask the naming agent for a branch, validate it, and create it.

    Only git invariants are checked: a valid ref, not the base branch, and no
    local or remote collision. Two rejections fall back to coder-bee's own
    namespace and log a warning.
    """
    number = state["issue"]["number"]
    ctx = agent_context(services, state)
    previous = ""
    reason = ""

    for _ in range(_ATTEMPTS):
        result = services.agents.name(ctx, previous, reason)
        branch = result.branch.strip()
        reason = _rejection(services, branch)
        if reason is None:
            services.git.create_branch(branch)
            _record(services, state, branch)
            return {"branch": branch}
        previous = branch

    fallback = f"agent/issue-{number}-{slugify(state['issue']['title'])}"
    services.git.delete_branch(fallback)
    services.git.create_branch(fallback)
    _record(services, state, fallback)
    logger.warning(
        "issue=%s naming fell back to %s after two rejections", number, fallback
    )
    return {"branch": fallback}


def _rejection(services: Services, branch: str) -> str | None:
    if not branch:
        return "the name is empty"
    if not services.git.branch_name_valid(branch):
        return "the name is not a valid git branch"
    if branch == services.config.base_branch:
        return "the name is the base branch"
    if services.git.branch_exists(branch):
        return "a local branch already exists with that name"
    if services.git.remote_branch_exists(branch):
        return "a remote branch already exists with that name"
    return None


def _record(services: Services, state: GraphState, branch: str) -> None:
    number = state["issue"]["number"]
    repo = services.github.repo
    try:
        existing = services.claim_store.read(repo, number)
    except ClaimError:
        existing = None
    services.claim_store.write(
        repo,
        ClaimRecord(
            issue=number,
            source=existing.source if existing else state["claim_source"],
            branch=branch,
            worktree=state.get("worktree_path", ""),
            pr_url=existing.pr_url if existing else "",
        ),
    )
```

In `graph.py`, import `name_branch`, register the node, change the prepare
routes, and forward `name` to `brainstorm`:

```python
from coder_bee.nodes.name import name_branch
...
    builder.add_node(
        "name", _logged("name", _guard("name", partial(name_branch, services)))
    )
...
    builder.add_conditional_edges(
        "prepare",
        route_after_prepare,
        {"publish": "publish", "name": "name", "failed": "failed"},
    )
    _forward(builder, "name", "brainstorm")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_nodes_planning.py tests/test_graph.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/nodes/prepare.py src/coder_bee/nodes/name.py src/coder_bee/graph.py tests/test_nodes_planning.py tests/test_graph.py tests/conftest.py
git commit -m "feat(nodes): prepare a detached worktree and name the branch with an agent"
```

______________________________________________________________________

### Task 7: Thin publication tools

**Files:**

- Modify: `src/coder_bee/tools.py`
- Test: `tests/test_tools.py`

**Interfaces:**

- Consumes: `GitHub.create_pr(... labels=...)`,
  `GitHub.recent_merged_pulls(...)` (Task 4).

- Produces:

  - `make_open_pull_request_tool(github: GitHub, *, branch: str, base: str, labels: Sequence[str]) -> Callable[[str, str], str]`
  - `make_recent_pull_requests_tool(github: GitHub, *, exclude_labels: Sequence[str]) -> Callable[[int], str]`

- [ ] **Step 1: Write the failing tests**

In `tests/test_tools.py`, add the factories to the `coder_bee.tools` import,
`GitHubError` from `coder_bee.errors`, and `PullRequestSummary` from
`coder_bee.github`, then use a small stub:

```python
class StubGitHub:
    def __init__(self):
        self.created = []
        self.pulls = []
        self.recent_limit = None
        self.excluded = ()

    def create_pr(self, *, title, body, branch, base, labels=()):
        self.created.append((title, body, branch, base, tuple(labels)))
        return "https://x/pull/1"

    def recent_merged_pulls(self, limit, *, exclude_labels=()):
        self.recent_limit = limit
        self.excluded = tuple(exclude_labels)
        return self.pulls[:limit]


def test_open_pull_request_passes_the_text_through(monkeypatch):
    github = StubGitHub()
    tool = make_open_pull_request_tool(
        github, branch="fix/callback", base="main", labels=("agent:generated",)
    )

    url = tool.invoke({"title": "anything: at all", "body": "no template"})

    assert url == "https://x/pull/1"
    assert github.created == [
        ("anything: at all", "no template", "fix/callback", "main", ("agent:generated",))
    ]


def test_open_pull_request_returns_a_github_error_as_text(monkeypatch):
    github = StubGitHub()

    def boom(**kwargs):
        raise GitHubError("label not found")

    github.create_pr = boom
    tool = make_open_pull_request_tool(
        github, branch="fix/callback", base="main", labels=()
    )

    assert tool.invoke({"title": "t", "body": "b"}) == "error: label not found"


def test_recent_pull_requests_formats_and_caps_the_examples(monkeypatch):
    github = StubGitHub()
    github.pulls = [
        PullRequestSummary(number=8, title="test: tidy", body="Body 8"),
        PullRequestSummary(number=7, title="docs: rules", body="Body 7"),
    ]
    tool = make_recent_pull_requests_tool(github, exclude_labels=("agent:generated",))

    text = tool.invoke({"limit": 99})

    assert "#8 test: tidy" in text
    assert "Body 7" in text
    assert github.recent_limit == 5
    assert github.excluded == ("agent:generated",)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_tools.py -k "open_pull_request or recent_pull" -q`
Expected: FAIL with `ImportError` for the two factories.

- [ ] **Step 3: Implement the tools**

```python
def make_open_pull_request_tool(
    github: GitHub,
    *,
    branch: str,
    base: str,
    labels: Sequence[str],
) -> StructuredTool:
    """Return a tool that opens the pull request for ``branch``.

    The tool validates nothing about the title or body: those follow the
    repository's guidance, which the agent reads.
    """

    @tool
    def open_pull_request(title: str, body: str) -> str:
        """Open the pull request for the current branch.

        Pass the title and body you wrote from the repository's template and
        guidance. Returns the pull request URL, or an ``error:`` string the
        caller can correct and retry.
        """
        try:
            return github.create_pr(
                title=title,
                body=body,
                branch=branch,
                base=base,
                labels=labels,
            )
        except CoderBeeError as exc:
            return f"error: {exc}"

    return open_pull_request


def make_recent_pull_requests_tool(
    github: GitHub,
    *,
    exclude_labels: Sequence[str],
) -> StructuredTool:
    """Return a read-only tool with recent merged PRs as style examples."""

    @tool
    def recent_merged_pull_requests(limit: int = 3) -> str:
        """Read recent merged pull requests to see the repository's style.

        Returns up to five examples, excluding coder-bee's own pull requests.
        """
        pulls = github.recent_merged_pulls(
            max(1, min(limit, 5)), exclude_labels=exclude_labels
        )
        if not pulls:
            return "(no examples available)"
        return "\n\n".join(
            f"# {pull.number} {pull.title}\n\n{pull.body}" for pull in pulls
        )

    return recent_merged_pull_requests
```

Add imports: `GitHub` from `coder_bee.github`; `StructuredTool` is already
imported.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_tools.py -q` Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/tools.py tests/test_tools.py
git commit -m "feat(tools): add open-pull-request and merged-PR example tools"
```

______________________________________________________________________

### Task 8: The publication agent and publish rewrite

**Files:**

- Modify: `src/coder_bee/prompts.py`
- Modify: `src/coder_bee/agents.py`
- Modify: `src/coder_bee/nodes/publish.py`
- Test: `tests/test_prompts.py`, `tests/test_agents.py`,
  `tests/test_nodes_execution.py`, `tests/test_graph.py`
- Test double: `tests/conftest.py`

**Interfaces:**

- Consumes: `make_open_pull_request_tool`, `make_recent_pull_requests_tool`
  (Task 7); `ClaimRecord.pr_url` (Task 2); `review_from_state`,
  `minor_findings`, `blocking_findings` (existing).

- Produces:

  - `AgentBackend.publish(self, ctx: AgentContext, tools: Sequence[Any]) -> str`
  - `prompts.publish_prompt(issue: Issue, instructions: str = "") -> str`
  - `publish_issue` returns
    `{"outcome": "pr" | "partial" | "failed", "pr_url": str | None, "comment_url": str | None}`
    and keeps the claim record.

- [ ] **Step 1: Write the failing tests**

In `tests/test_prompts.py`:

```python
def test_publish_prompt_pre_answers_the_skill_and_forbids_cleanup():
    issue = Issue(
        number=7,
        title="Fix OAuth redirect",
        body="Sessions drop on return.",
        url="https://github.com/acme/widgets/issues/7",
        state="OPEN",
        labels=("bug",),
        comments=(),
    )

    prompt = prompts.publish_prompt(issue)

    assert "finishing-a-development-branch" in prompt
    assert "Option 2" in prompt
    assert "do not merge" in prompt.lower()
    assert "do not delete the branch" in prompt.lower()
    assert "open_pull_request" in prompt
```

In `tests/test_agents.py`, mirror the naming test:

```python
def test_publish_passes_tools_and_returns_the_final_message(monkeypatch, tmp_path):
    seen = {}

    class FakeAgent:
        def invoke(self, payload):
            seen["payload"] = payload
            return {"messages": [AIMessage(content="opened")]}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    tool = object()
    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills", runner=None, session_id="s"
    )
    out = backend.publish(ctx(tmp_path), [tool])

    assert out == "opened"
    assert seen["tools"] == [tool]
    denied = {(p.mode, tuple(p.operations), tuple(p.paths)) for p in seen["permissions"]}
    assert ("deny", ("write",), ("/**",)) in denied
```

In `tests/test_nodes_execution.py`, replace the old body assertions with:

```python
def test_publish_runs_the_agent_with_both_tools(fakes, state):
    register_worktree(fakes, state)

    publish_issue(fakes.services, state)

    assert fakes.git.pushes == [state["branch"]]
    assert len(fakes.agents.publish_tools) == 2


def test_publish_pushes_before_the_agent_runs(fakes, state):
    register_worktree(fakes, state)
    seen = {}

    def publish(ctx, tools):
        seen["pushes"] = list(fakes.git.pushes)
        fakes.github.pr_url = "https://x/pull/1"
        return "opened"

    fakes.agents.publish = publish

    publish_issue(fakes.services, state)

    assert seen["pushes"] == [state["branch"]]


def test_publish_fails_when_the_agent_opens_no_pr(fakes, state):
    register_worktree(fakes, state)
    fakes.agents.publish_opens_pr = False
    fakes.agents.publish_message = "I could not do it."

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "failed"
    assert "did not open a pull request" in out["error"]
    assert "I could not do it." in out["error"]
    assert fakes.github.reviewed == []


def test_publish_posts_evidence_and_keeps_the_record(fakes, state):
    register_worktree(fakes, state)

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "pr"
    comment = fakes.github.pr_comments[-1]
    assert "## Verification" in comment
    assert "## Review" in comment
    assert "## Decisions made without user input" in comment
    record = fakes.claims.read(fakes.github.repo, state["issue"]["number"])
    assert record is not None
    assert record.pr_url == fakes.github.pr_url


def test_publish_skips_empty_evidence_on_reuse(fakes, state):
    register_worktree(fakes, state)
    fakes.github.pr_url = "https://x/pull/1"
    for key in ("test_evidence", "review", "decisions"):
        state.pop(key)

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "pr"
    assert fakes.github.pr_comments == []


def test_publish_comment_failure_is_partial_and_keeps_the_pr(fakes, state):
    register_worktree(fakes, state)
    fakes.github.fail_pr_comment = True

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "partial"
    assert fakes.github.pr_url is not None
    record = fakes.claims.read(fakes.github.repo, state["issue"]["number"])
    assert record is not None and record.pr_url
```

Delete the tests that asserted evidence and review content in the PR body
(`test_publish_body_carries_the_required_evidence`,
`test_publish_lists_minor_findings_as_non_blocking`,
`test_publish_omits_non_blocking_section_without_minor_findings`,
`test_publish_body_fence_survives_backticks_in_evidence`,
`test_publish_only_logs_decisions_made_without_the_user`); their content is now
the comment, covered above. Keep
`test_decisions_table_includes_escaped_alternatives` by pointing it at
`fakes.github.pr_comments[-1]`.

Update `FakeAgents`:

```python
        self.publish_tools: list[object] = []
        self.publish_message = "opened the pull request"
        self.publish_opens_pr = True

    def publish(self, ctx, tools):
        self.calls.append(("publish", ctx))
        self.publish_tools = list(tools)
        if self.publish_opens_pr:
            for tool in tools:
                if getattr(tool, "name", "") == "open_pull_request":
                    tool.invoke({"title": "fix: oauth callback", "body": "## Summary\n\n- x"})
        return self.publish_message
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_prompts.py tests/test_agents.py tests/test_nodes_execution.py -k "publish" -q`
Expected: FAIL because `publish_prompt`, `AgentBackend.publish`, and the new
publish flow do not exist.

- [ ] **Step 3: Implement the prompt, backend method, and node**

`prompts.py`:

```python
def publish_prompt(issue: Issue, instructions: str = "") -> str:
    """Build the prompt for the publication phase."""
    return f"""# Open the pull request: {issue.title}

You are the coder-bee publication agent. Follow
`/skills/finishing-a-development-branch/SKILL.md`, Option 2. The harness has
already completed the skill's earlier steps: the tests passed, the base branch
is known, and the environment is detected. The human partner has chosen
Option 2. Do not ask; open the pull request.

Before writing, read the repository's own guidance in the worktree: `AGENTS.md`,
`CONTRIBUTING.md`, and the pull request template under `.github/`. Follow what
they say about the title, the body, its length, and what it must not cite.
`recent_merged_pull_requests` is available if seeing the repository's current
style helps. Do not copy a plan, design, or review into the body.

{_issue_section(issue)}

## Rules

- Write the title and body yourself; the harness adds no text and validates
  nothing.
- Call `open_pull_request(title, body)` when they are ready. If it returns an
  `error:`, correct the cause and call it again.
- Do not merge, do not delete the branch, do not remove the worktree, and do
  not rerun the verification suite. The harness owns those.
- Do not change code.

{_instructions_section(instructions)}

## What to return

Return a one-line status. The pull request itself is the deliverable.
"""
```

`agents.py`, protocol:

```python
    def publish(self, ctx: AgentContext, tools: Sequence[Any]) -> str: ...
```

`DeepAgentBackend`:

```python
    def publish(self, ctx: AgentContext, tools: Sequence[Any]) -> str:
        prompt = prompts.publish_prompt(ctx.issue, ctx.instructions)
        agent = self._agent(
            ctx, tools=tools, read_only_worktree=True
        )
        return _last_text(self._invoke(agent, prompt))
```

`nodes/publish.py`:

```python
def publish_issue(services: Services, state: GraphState) -> dict[str, Any]:
    """Push the branch, let the agent open the PR, then post the evidence.

    An existing PR is reused. The claim record keeps the PR URL so a re-run
    finds it without a deterministic branch name.
    """
    number = state["issue"]["number"]
    branch = state["branch"]
    pr_url = services.github.pr_for_branch(branch)

    if pr_url is None:
        services.git.push(branch)
        labels = services.config.labels
        tools = [
            make_open_pull_request_tool(
                services.github,
                branch=branch,
                base=services.config.base_branch,
                labels=(labels.generated,),
            ),
            make_recent_pull_requests_tool(
                services.github, exclude_labels=(labels.generated,)
            ),
        ]
        final = services.agents.publish(agent_context(services, state), tools)
        pr_url = services.github.pr_for_branch(branch)
        if pr_url is None:
            return {
                "outcome": "failed",
                "error": (
                    "publish: the agent did not open a pull request: "
                    f"{final.strip() or '(no message)'}"
                ),
            }

    services.github.mark_review(number, services.config.labels)
    body = _evidence_comment(state)
    comment_url = None
    posted = False
    if body is not None:
        for _ in range(_COMMENT_ATTEMPTS):
            try:
                comment_url = services.github.upsert_pr_comment(
                    pr_url, body, DECISIONS_MARKER
                )
                posted = True
                break
            except CoderBeeError:
                continue
        if not posted:
            _note_missing_evidence(services, state)

    _record_pr(services, state, pr_url)
    _remove_published_worktree(services, state)
    return {
        "outcome": "partial" if body is not None and not posted else "pr",
        "pr_url": pr_url,
        "comment_url": comment_url,
    }
```

`_evidence_comment(state) -> str | None`:

```python
def _evidence_comment(state: GraphState) -> str | None:
    sections: list[str] = []
    evidence = state.get("test_evidence")
    if evidence:
        output = evidence.get("output", "").strip()
        block = [
            "## Verification",
            "",
            f"- `verify_command`: `{evidence.get('command', '')}`",
            f"- Result: {'passed' if evidence.get('returncode') == 0 else 'failed'} "
            f"(exit code {evidence.get('returncode', '')})",
        ]
        if output:
            block += ["", _fenced(output)]
        sections.append("\n".join(block))

    review = review_from_state(state)
    if review is not None:
        block = ["## Review", "", f"- Verdict: `{review.verdict}`", f"- Summary: {review.summary.strip()}"]
        minors = minor_findings(review)
        if minors:
            block += ["", "### Non-blocking findings", ""]
            block += [_finding_line(finding) for finding in minors]
        sections.append("\n".join(block))

    decisions = _agent_decisions(state)
    if decisions:
        sections.append(_decisions_section(decisions))

    if not sections:
        return None
    return "\n\n".join(sections) + f"\n\n{DECISIONS_MARKER}\n"
```

Move the existing table rendering into `_decisions_section(decisions)` (same
content as today's `_decisions_comment` minus the marker).

`_note_missing_evidence` is the renamed `_note_missing_decision_log` with text
"The pull request is ready for review, but the evidence comment could not be
posted after N attempts."

`_record_pr`:

```python
def _record_pr(services: Services, state: GraphState, pr_url: str) -> None:
    number = state["issue"]["number"]
    repo = services.github.repo
    try:
        existing = services.claim_store.read(repo, number)
    except CoderBeeError:
        existing = None
    services.claim_store.write(
        repo,
        ClaimRecord(
            issue=number,
            source=existing.source if existing else state["claim_source"],
            branch=state.get("branch", ""),
            worktree=state.get("worktree_path", ""),
            pr_url=pr_url,
        ),
    )
```

Keep `_remove_published_worktree` and `_agent_decisions` as they are. Remove
`_pr_body`, `_section`, `_review_summary`, `_findings_list` and the old
body-only helpers if they are no longer used; keep `_fenced`, `_finding_line`,
`_table_cell`.

- [ ] **Step 4: Run the tests to verify they pass**

Run:
`uv run pytest tests/test_prompts.py tests/test_agents.py tests/test_nodes_execution.py tests/test_graph.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/prompts.py src/coder_bee/agents.py src/coder_bee/nodes/publish.py tests/test_prompts.py tests/test_agents.py tests/test_nodes_execution.py tests/test_graph.py tests/conftest.py
git commit -m "feat(publish): let the agent write the pull request"
```

______________________________________________________________________

### Task 9: Recovery without the branch prefix

**Files:**

- Modify: `src/coder_bee/recovery.py:128-165`
- Modify: `src/coder_bee/gitops.py` (remove `branches_with_prefix`)
- Test: `tests/test_recovery.py`, `tests/test_gitops.py`, `tests/test_cli.py`

**Interfaces:**

- Consumes: `ClaimRecord.branch` (Task 2), worktree paths from `prepare` (Task
  6).

- Produces: `_branch` and `_worktree` identify a run by the sidecar branch, then
  the worktree whose basename starts `issue-<n>-`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_recovery.py`, add `from coder_bee.recovery import _branch` to the
imports and add:

```python
def test_branch_is_found_from_the_worktree_path_without_a_sidecar(git):
    path = git.repo_dir.parent / "issue-7-callback"
    path.mkdir()
    git.worktrees.append(WorktreeRef(path, "fix/callback"))

    assert _branch(git, 7, None) == "fix/callback"


def test_branch_is_empty_for_a_detached_worktree(git):
    path = git.repo_dir.parent / "issue-7-callback"
    path.mkdir()
    git.worktrees.append(WorktreeRef(path, None))

    assert _branch(git, 7, None) == ""
```

Also delete `branches_with_prefix` from the file's `FakeGit`, and update the two
tests that depended on the prefix:

```python
# in test_cleanup_removes_a_real_linked_worktree_before_deleting_its_branch
assert git.branch_exists("agent/issue-7-fix") is False
```

```python
# rename test_cleanup_without_a_claim_finds_the_branch_by_prefix
def test_cleanup_without_a_claim_finds_the_branch_by_worktree_path(git, labels):
    path = git.repo_dir.parent / "issue-7-fix"
    path.mkdir()
    git.worktrees.append(WorktreeRef(path, "fix/callback"))
    github = FakeGitHub()
    cleanup_issue(github, git, labels, 7, None, requeue=False)

    assert github.pr_checks == ["fix/callback"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_recovery.py -k "worktree_path" -q` Expected: FAIL
because `_branch` only scans `agent/issue-<n>-`.

- [ ] **Step 3: Implement path-based recovery**

In `recovery.py`, replace `_branch` and update the `_worktree` docstring;
`_worktree` itself already falls back to the claim path and needs no logic
change:

```python
def _branch(git: Git, issue: int, claim: ClaimRecord | None) -> str:
    if claim is not None and claim.branch:
        return claim.branch
    worktree = _issue_worktree(git, issue)
    return (worktree.branch or "") if worktree is not None else ""


def _issue_worktree(git: Git, issue: int) -> WorktreeRef | None:
    prefix = f"issue-{issue}-"
    root = git.repo_dir.resolve()
    for worktree in git.list_worktrees():
        if worktree.path.resolve() == root:
            continue
        if worktree.path.name.startswith(prefix):
            return worktree
    return None
```

Change the `_worktree` docstring to say the worktree is found by branch, then by
the sidecar path, so a deleted local branch is still covered.

`cleanup_issue` already calls `_branch` then `_worktree`; no other change is
needed there.

Remove `Git.branches_with_prefix` from `gitops.py` and its test in
`tests/test_gitops.py`:

```python
def test_branch_helpers(tmp_path):
    ...
```

Keep the `branch_exists` / `remote_branch_exists` assertions; delete only the
`branches_with_prefix` block. Update `FakeGit` by deleting
`branches_with_prefix` and any test that calls it. Check `tests/test_cli.py` for
direct calls and update them to use the path-based lookup.

- [ ] **Step 4: Run the tests to verify they pass**

Run:
`uv run pytest tests/test_recovery.py tests/test_gitops.py tests/test_cli.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/recovery.py src/coder_bee/gitops.py tests/test_recovery.py tests/test_gitops.py tests/test_cli.py tests/conftest.py
git commit -m "refactor(recovery): identify runs by sidecar and worktree path"
```

______________________________________________________________________

### Task 10: Documentation and full verification

**Files:**

- Modify: `README.md` (publication flow, label table already updated in Task 1)
- Modify:
  `docs/superpowers/specs/2026-11-25-repo-conventions-publication-design.md`
  only if implementation changes a decision (do not rewrite it otherwise)

**Interfaces:**

- Consumes: everything above.

- Produces: no code.

- [ ] **Step 1: Update the README flow**

Make these concrete replacements in `README.md`:

1. In the graph diagram, change the non-PR branch from `-> brainstorm` to
   `-> name -> brainstorm`.
2. Replace "The decision log is not regenerated on this path, so a prior
   `partial` decision log is not repaired." with "The evidence comment is not
   regenerated on this path."
3. Replace "and linked from the PR body." with "Neither document is cited in the
   PR body; the agent reads them only as context."
4. Replace "the PR body also lists non-blocking review findings and verification
   evidence" with "the same PR comment lists non-blocking review findings and
   verification evidence".
5. Add after the description of a run:

```markdown
The branch name, pull request title, and body are written by the agents, which
read the repository's `AGENTS.md`, `CONTRIBUTING.md`, and pull request template.
coder-bee validates no style rule. coder-bee's own pull requests carry
`agent:generated` and are excluded from the style examples the publication agent
can read.
```

- [ ] **Step 2: Run the full suite**

Run: `uv run pytest -q` Expected: PASS, no failures.

- [ ] **Step 3: Check for stale references**

Run:
`grep -rn "branches_with_prefix\|_pr_body\|Deviation from superpowers\|Design and plan" src tests README.md`
Expected: no matches in `src/` or `tests/`; the design doc is allowed to mention
the removed sections.

- [ ] **Step 4: Run the linter if the environment has one**

Run: `uv run ruff check src tests && uv run ruff format --check src tests`
Expected: PASS. If ruff is not installed, record that and continue; the
project's configured gate is `pytest`.

- [ ] **Step 5: Commit**

```bash
git add README.md
git commit -m "docs: describe agent-written pull requests"
```
