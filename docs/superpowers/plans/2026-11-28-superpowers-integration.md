# Superpowers Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make coder-bee use the superpowers skills directly for design,
planning, implementation, and verification while keeping the graph's
deterministic lifecycle and gate.

**Architecture:** The graph keeps claiming, the canonical verify gate, terminal
routing, and all git/GitHub writes. The agent-owned phases get richer: design
and plan write their own skill-shaped artifacts, a fresh builder check runs
after design, and `implement` becomes an SDD controller with per-task
implementer and reviewer subagents returning a structured
`ImplementationReport`. `verify` records the exact verified head, and `publish`
refuses a tree that changed after it.

**Tech Stack:** Python 3.12, `uv`, `deepagents` 0.7.x (`create_deep_agent`,
`SubAgent`, `FilesystemPermission`), `langgraph`, `pydantic`, `pytest`.

**Spec:** `docs/superpowers/specs/2026-11-28-superpowers-integration-design.md`

## Global Constraints

- Python 3.12 via `uv run`; run tests with `uv run pytest -q`.
- `max_review_rounds` is an integer 1..5 with default 2; it is the only
  fix-round knob.
- `workers` is 1..8; unchanged by this plan.
- Commands run without a shell through token-prefix matching; denied tokens are
  `git`, `gh`, `ssh`, `scp`, `curl`, `wget`; shell metacharacters are rejected.
- The graph owns every commit, push, label, and comment. The agent never runs
  `git` or `gh`.
- Design path: `docs/superpowers/specs/YYYY-MM-DD-<slug>-design.md`.
- Plan path: `docs/superpowers/plans/YYYY-MM-DD-<slug>-plan.md`.
- Vendored skills stay untouched; no new skill is vendored.
- The canonical verify command is never chosen by the model.
- An explicit `allowed_commands` list always wins. When it is not explicit,
  detected families replace the built-in defaults; when no family is detected,
  the defaults apply. The canonical verify command is always permitted as a
  whole command prefix.

## Review Focus

- A failing suite or a blocked task must never reach `publish`; test the
  compiled graph, not only the node.
- `verified_head` must name the tree that actually passed; a verify command that
  rewrites tracked files must force a re-run or fail.
- The design and plan agents must not write outside their target path; test the
  permission order, not just the presence of a deny rule.
- A builder check with a blocking question must stop via `request_input`; a
  clean one must reach `plan`.
- The allowlist must never lose the canonical verify command and must not add a
  publish-capable prefix; test explicit, detected, and no-family cases.

______________________________________________________________________

### Task 1: Schemas and state

**Files:**

- Modify: `src/coder_bee/schemas.py`
- Modify: `src/coder_bee/state.py`
- Test: `tests/test_schemas.py`, `tests/test_nodes_planning.py`

**Interfaces:**

- Produces:

  - `BuilderAnswer(question: str, answer: str, location: str | None = None)`
  - `BuilderCheckResult(answered: list[BuilderAnswer] = [], minor_decisions: list[Decision] = [], blocking_questions: list[Question] = [])`
  - `CommandEvidence(command: str, returncode: int, output_tail: str = "")`
  - `TaskEvidence(title: str, status: Literal["done", "blocked"], commands: list[CommandEvidence] = [], files: list[str] = [], notes: str = "", reason: str = "")`
  - `TaskReviewResult(spec_compliance: Literal["pass", "fail"], quality: Literal["approve", "changes_requested"], summary: str, findings: list[Finding] = [], declined_to_judge: list[str] = [])`
  - `ImplementationReport(mode: Literal["plan", "fix"] = "plan", tasks: list[TaskEvidence] = [], rulings: list[Decision] = [], deferred_minors: list[Finding] = [], summary: str = "", unfinished: str = "")`
  - `ReviewResult.declined_to_judge: list[str]` (default empty)
  - `GraphState.builder_check: dict`, `GraphState.implementation_report: dict`,
    `GraphState.verified_head: str`

- Consumes: existing `Decision`, `Question`, `Finding`.

- [ ] **Step 1: Write the failing schema tests**

```python
# tests/test_schemas.py
from coder_bee.schemas import (
    BuilderAnswer, BuilderCheckResult, CommandEvidence, ImplementationReport,
    ReviewResult, TaskEvidence,
)


def test_review_result_defaults_declined_to_judge_to_empty():
    result = ReviewResult(verdict="approve", summary="ok", findings=[])
    assert result.declined_to_judge == []


def test_implementation_report_round_trips():
    report = ImplementationReport(
        tasks=[TaskEvidence(
            title="Add the table", status="done",
            commands=[CommandEvidence(command="pytest -q", returncode=0)],
        )],
        summary="done",
    )
    again = ImplementationReport.model_validate(report.model_dump())
    assert again.tasks[0].status == "done"
    assert again.mode == "plan"


def test_builder_check_result_defaults_to_empty_lists():
    result = BuilderCheckResult()
    assert result.answered == [] and result.minor_decisions == []
    assert result.blocking_questions == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_schemas.py -q` Expected: FAIL with `ImportError`
/ `AttributeError` for the new names.

- [ ] **Step 3: Add the models and state fields**

Add the models to `src/coder_bee/schemas.py` after `ReviewResult`, and add
`declined_to_judge` to `ReviewResult`. Add to `GraphState` in
`src/coder_bee/state.py`:

```python
    builder_check: dict[str, Any]
    implementation_report: dict[str, Any]
    verified_head: str
```

Set `"builder_check": {}`, `"implementation_report": {}`, and
`"verified_head": ""` in `initial_state`.

- [ ] **Step 4: Run the tests and the full suite**

Run: `uv run pytest -q` Expected: PASS (the old suite still passes; the new
fields are additive).

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/schemas.py src/coder_bee/state.py tests/test_schemas.py
git commit -m "feat(schemas): add builder-check and implementation-report models"
```

______________________________________________________________________

### Task 2: Stack family detection

**Files:**

- Modify: `src/coder_bee/verify.py`
- Test: `tests/test_verify.py`

**Interfaces:**

- Produces:

  - `Family = Literal["python", "node", "rust", "go", "make", "jvm"]`
  - `FAMILY_COMMANDS: dict[Family, tuple[str, ...]]`
  - `detect_families(repo_root: Path, verify_argv: Sequence[str] = ()) -> frozenset[Family]`

- Consumes: `_read_text`, `_has_package_test_script`, `_TEST_TARGET_RE` in
  `verify.py`.

- [ ] **Step 1: Write the failing detection tests**

```python
# tests/test_verify.py (append)
from coder_bee.verify import FAMILY_COMMANDS, detect_families


def test_python_markers_detect_python(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    assert detect_families(tmp_path) == frozenset({"python"})


def test_node_and_go_markers_union(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts": {"test": "jest"}}')
    (tmp_path / "go.mod").write_text("module x\n")
    assert detect_families(tmp_path) == frozenset({"node", "go"})


def test_verify_argv_detects_a_family_without_markers(tmp_path):
    assert detect_families(tmp_path, ("cargo", "test")) == frozenset({"rust"})
    assert detect_families(tmp_path, ("./gradlew", "test")) == frozenset({"jvm"})


def test_make_needs_a_test_target(tmp_path):
    (tmp_path / "Makefile").write_text("test:\n\tpytest\n")
    assert "make" in detect_families(tmp_path)


def test_unknown_repo_has_no_family(tmp_path):
    assert detect_families(tmp_path) == frozenset()


def test_family_commands_are_token_prefixes():
    assert FAMILY_COMMANDS["go"] == ("go test", "go vet", "go build")
    assert "yarn" not in FAMILY_COMMANDS["node"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_verify.py -q -k "family or markers or unknown_repo"`
Expected: FAIL with `ImportError` for `detect_families`.

- [ ] **Step 3: Implement detection**

Add `Family`, `FAMILY_COMMANDS`, and `detect_families` to `verify.py`. Markers:

```python
_PYTHON_MARKERS = ("uv.lock", "pyproject.toml", "pytest.ini", "tox.ini", "conftest.py")
_JVM_MARKERS = ("gradlew", "build.gradle", "build.gradle.kts", "mvnw", "pom.xml")
```

Detect each marker family, add the verify argv's first token mapping, and return
a `frozenset`. The `make` family requires a `Makefile` with a `test:` target.

- [ ] **Step 4: Run the tests and the full suite**

Run: `uv run pytest -q` Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/verify.py tests/test_verify.py
git commit -m "feat(verify): detect repository families for command allowlists"
```

______________________________________________________________________

### Task 3: Allowlist resolution and explicitness

**Files:**

- Modify: `src/coder_bee/config.py`, `src/coder_bee/cli.py`,
  `src/coder_bee/graph.py`
- Test: `tests/test_config.py`, `tests/test_cli.py`, `tests/test_graph.py`

**Interfaces:**

- Produces:

  - `ResolvedConfig.allowed_commands_explicit: bool = False`
  - `resolve_allowed_commands(config: ResolvedConfig, families: frozenset[Family], verify_argv: Sequence[str]) -> tuple[str, ...]`

- Consumes: `FAMILY_COMMANDS` from Task 2; `CommandPolicy` from `tools.py`.

- [ ] **Step 1: Write the failing config tests**

```python
# tests/test_config.py (append)
from coder_bee.config import (
    DEFAULT_ALLOWED_COMMANDS,
    ResolvedConfig,
    resolve_allowed_commands,
)


def _resolved(commands, *, explicit):
    return ResolvedConfig(
        model="a:b", review_model="a:b", allowed_commands=commands,
        allowed_commands_explicit=explicit,
    )


def test_explicit_commands_win_over_detected_families():
    config = _resolved(("custom test",), explicit=True)
    assert resolve_allowed_commands(
        config, frozenset({"rust"}), ("custom", "test")
    ) == ("custom test",)


def test_detected_families_replace_the_defaults():
    config = _resolved(DEFAULT_ALLOWED_COMMANDS, explicit=False)
    commands = resolve_allowed_commands(config, frozenset({"go"}), ("go", "test"))
    assert commands == ("go test", "go vet", "go build")


def test_no_family_falls_back_to_the_defaults():
    config = _resolved(DEFAULT_ALLOWED_COMMANDS, explicit=False)
    assert resolve_allowed_commands(config, frozenset(), ("pytest", "-q")) == (
        *DEFAULT_ALLOWED_COMMANDS,
    )


def test_verify_command_is_appended_whole_when_not_covered():
    config = _resolved(("pytest",), explicit=True)
    assert resolve_allowed_commands(
        config, frozenset(), ("tool", "--check")
    ) == ("pytest", "tool --check")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_config.py -q -k "allowed"` Expected: FAIL with
`ImportError` for `resolve_allowed_commands` and `allowed_commands_explicit`.

- [ ] **Step 3: Implement the resolver and explicitness**

In `config.py`:

```python
def resolve_allowed_commands(config, families, verify_argv):
    if config.allowed_commands_explicit:
        commands = config.allowed_commands
    elif families:
        commands = tuple(
            command
            for family in sorted(families)
            for command in FAMILY_COMMANDS[family]
        )
    else:
        commands = config.allowed_commands
    return _augment_with_verify(commands, verify_argv)
```

Move the `_augment_allowed_commands` logic into `config.py` as
`_augment_with_verify`. In `resolve_config`, set:

```python
allowed_commands_explicit = (
    repo_config.allowed_commands is not None
    or "allowed_commands" in global_config.model_fields_set
)
```

Replace the bare `"pnpm"` and `"yarn"` entries in `DEFAULT_ALLOWED_COMMANDS`
with `"pnpm test"`, `"pnpm run"`, `"yarn test"`, `"yarn run"`.

In `cli.py`, after `resolve_verify_command` inside `_detection_root`:

```python
families = detect_families(detection_root, verify.argv)
allowed_commands = resolve_allowed_commands(config, families, verify.argv)
```

and drop the old `_augment_allowed_commands` call. In
`graph._services_from_configurable`, after resolving the verify command:

```python
families = detect_families(git.repo_dir, verify.argv)
allowed_commands = resolve_allowed_commands(resolved, families, verify.argv)
resolved = resolved.model_copy(update={"allowed_commands": allowed_commands})
```

- [ ] **Step 4: Update the tests that assumed the old augmentation**

Update `tests/test_cli.py` and `tests/test_graph.py` expectations for the
resolved `allowed_commands` and remove any direct `_augment_allowed_commands`
test. Add a CLI test that a Rust repo gets `cargo clippy` and not `uv sync`.

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest -q` Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/coder_bee/config.py src/coder_bee/cli.py src/coder_bee/graph.py tests
git commit -m "feat(config): resolve command allowlists from detected families"
```

______________________________________________________________________

### Task 4: Verified head and verify re-run

**Files:**

- Modify: `src/coder_bee/gitops.py`, `src/coder_bee/nodes/verify.py`,
  `src/coder_bee/nodes/publish.py`, `tests/conftest.py`
- Test: `tests/test_nodes_execution.py`, `tests/test_graph.py`

**Interfaces:**

- Produces:

  - `Git.status_porcelain() -> str`
  - `verify_issue` returns `verified_head`
  - `publish_issue` returns a failed outcome before push when
    `git.head() != verified_head` and no PR exists

- Consumes: `GraphState.verified_head` from Task 1.

- [ ] **Step 1: Write the failing tests**

```python
def test_verify_records_the_verified_head(fakes, state):
    out = verify_issue(fakes.services, state)
    assert out["verified_head"] == fakes.git.head()


def test_verify_commits_a_dirty_tree_and_reruns_once(fakes, state):
    fakes.git.queue_statuses([" M tests/snap.py", ""])
    fakes.runner.queue_returncodes([0, 0])
    out = verify_issue(fakes.services, state)
    assert fakes.git.commits == ["test: preserve changes from issue #7"]
    assert len(fakes.runner.calls) == 2
    assert out["test_evidence"]["returncode"] == 0
    assert out["verified_head"] == fakes.git.head()


def test_verify_fails_when_the_second_run_still_dirties_the_tree(fakes, state):
    fakes.git.queue_statuses([" M tests/snap.py", " M tests/snap.py"])
    out = verify_issue(fakes.services, state)
    assert "keeps changing the tree" in out["error"]
    assert out["verified_head"] == ""


def test_publish_refuses_a_tree_changed_after_verification(fakes, state):
    register_worktree(fakes, state)
    state["verified_head"] = "old-sha"
    out = publish_issue(fakes.services, state)
    assert out["outcome"] == "failed"
    assert "changed after verification" in out["error"]
    assert fakes.git.pushes == []
    assert fakes.github.created_prs == []


def test_publish_reuses_an_existing_pr_without_the_guard(fakes, state):
    register_worktree(fakes, state)
    fakes.github.pr_url = "https://x/pull/1"
    state.pop("verified_head")
    out = publish_issue(fakes.services, state)
    assert out["outcome"] == "pr"
    assert fakes.git.pushes == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_nodes_execution.py -q -k "verified or dirties or changed_after"`

Expected: FAIL because `verified_head` is not set and publish has no guard.

- [ ] **Step 3: Implement**

Add `Git.status_porcelain`:

```python
def status_porcelain(self) -> str:
    return self._run("status", "--porcelain").stdout.strip()
```

Rewrite `verify_issue`'s post-run handling:

```python
expected_head = services.git.head()
evidence = _run_verification(services, state)
if services.git.status_porcelain():
    services.git.reset_soft(expected_head)
    services.git.commit_all(
        f"test: preserve changes from issue #{number}",
        author_name=..., author_email=...,
    )
    settled = services.git.head()
    evidence = _run_verification(services, state)
    if services.git.status_porcelain() or services.git.head() != settled:
        return {
            "test_evidence": evidence,
            "verify_failures": verify_failures,
            "verified_head": "",
            "error": "verify: the command keeps changing the tree; cannot verify it",
        }
```

Set
`"verified_head": services.git.head() if evidence["returncode"] == 0 else ""` in
the normal return. Compute `verify_failures` from the final `evidence` after any
re-run, not from the first run. In `publish_issue`, after the existing-PR check
and before `push`:

```python
if not state.get("verified_head") or state["verified_head"] != services.git.head():
    return {
        "outcome": "failed",
        "error": "publish: the tree changed after verification; refusing to push",
    }
```

- [ ] **Step 4: Update the fakes and the state fixture**

Add to `FakeGit`:

```python
self.statuses: list[str] = []
def queue_statuses(self, values): self.statuses.extend(values)
def status_porcelain(self): return self.statuses.pop(0) if self.statuses else ""
```

Set `"verified_head": BASE_SHA` in the `state` fixture. Replace
`test_verify_preserves_changes_from_a_moved_head` with the dirty-tree test.
Update any publish tests that create a PR to set `verified_head` (the fixture
covers it).

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest -q` Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/coder_bee/gitops.py src/coder_bee/nodes/verify.py src/coder_bee/nodes/publish.py tests
git commit -m "feat(verify): record the verified head and refuse a changed tree"
```

______________________________________________________________________

### Task 5: Skill-owned design and plan artifacts

**Files:**

- Modify: `src/coder_bee/agents.py`, `src/coder_bee/prompts.py`,
  `src/coder_bee/gitops.py`, `src/coder_bee/nodes/design.py`,
  `src/coder_bee/nodes/plan.py`, `tests/conftest.py`
- Test: `tests/test_agents.py`, `tests/test_prompts.py`,
  `tests/test_nodes_planning.py`, `tests/test_gitops.py`

**Interfaces:**

- Produces:

  - `AgentBackend.design(ctx, brainstorm, path: Path, previous_error: str = "") -> None`
  - `AgentBackend.plan(ctx, brainstorm, design: str, path: Path, previous_error: str = "") -> None`
  - `Git.commit_file(path: Path, message: str, *, author_name: str | None = None, author_email: str | None = None) -> str | None`
  - `prompts.design_prompt(issue, brainstorm, path, instructions="", previous_error="")`
  - `prompts.plan_prompt(issue, brainstorm, design, path, instructions="", previous_error="")`

- Consumes: `document_path`, `DESIGN_DIRECTORY`, `PLAN_DIRECTORY` from
  `nodes/_common.py`.

- [ ] **Step 1: Write the failing node and prompt tests**

```python
def test_design_agent_writes_the_file_and_the_graph_commits_it(fakes, state):
    out = write_design(fakes.services, state)
    assert Path(out["design_path"]).read_text() == fakes.agents.design_document
    assert fakes.git.commits == ["docs: add design for issue #7"]
    assert fakes.agents.design_paths[-1] == Path(out["design_path"])


def test_design_retries_once_when_the_agent_writes_nothing(fakes, state):
    fakes.agents.design_writes_file = False
    with pytest.raises(Exception, match="design"):
        write_design(fakes.services, state)
    assert len(fakes.agents.design_calls) == 2


def test_plan_agent_writes_the_file_and_reads_the_design(fakes, state):
    state.update(write_design(fakes.services, state))
    out = write_plan(fakes.services, state)
    assert Path(out["plan_path"]).read_text() == fakes.agents.plan_document
    assert fakes.agents.calls[-1][-1] == Path(state["design_path"]).read_text()


def test_design_prompt_gives_the_path_and_the_no_human_override():
    prompt = prompts.design_prompt(_issue(), _brainstorm(), Path("/w/design.md"))
    assert "/w/design.md" in prompt
    assert "write" in prompt.lower()
    assert "pull request" in prompt.lower()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_nodes_planning.py tests/test_prompts.py -q -k "design or plan_agent"`
Expected: FAIL with the old signatures.

- [ ] **Step 3: Implement the agent interface and node changes**

In `agents.py`, change `design` and `plan` to call the agent with the path and
return `None`:

```python
def design(self, ctx, brainstorm, path, previous_error=""):
    prompt = prompts.design_prompt(
        ctx.issue, brainstorm, path, ctx.instructions, previous_error
    )
    self._invoke(self._agent(ctx, writable_path=path), prompt)
```

Add `writable_path` to `_agent` and put the allow rule first:

```python
if writable_path is not None:
    relative = "/" + writable_path.relative_to(ctx.worktree).as_posix()
    permissions.insert(0, FilesystemPermission(
        operations=["write"], paths=[relative], mode="allow"
    ))
```

Keep the `/**` deny only for `read_only_worktree`; for design/plan, add a `/**`
deny after the allow so nothing else can be written. In `nodes/design.py`, loop
twice, call the agent, and check the file:

```python
for attempt in range(2):
    services.agents.design(ctx, brainstorm, path, error)
    if path.is_file() and path.read_text(encoding="utf-8").strip():
        break
    error = "the design file is missing or empty; write it to the exact path"
else:
    raise AgentError("design: the agent did not write the design document")
services.git.commit_file(path, f"docs: add design for issue #{number}", ...)
```

Do the same for `plan`, reading the design first. Add `Git.commit_file` that
stages only the relative path and commits with the existing identity logic.

In `prompts.py`, remove "Do not write files" and add:

```text
Write the complete document to `{path}` in the worktree. Do not write any
other file. There is no human in this run: the pull request reviewer approves
the design together with the code. Do not ask for approval.
```

For the plan prompt, add the execution handoff override:

```text
The execution method is already chosen: subagent-driven. Do not ask the human
to review the plan or choose an execution method; the pull request is the review.
```

- [ ] **Step 4: Update the fake agents and the existing tests**

`FakeAgents.design` writes `self.design_document` to `path` when
`design_writes_file` is true and records `design_paths`; `plan` does the same.
Update `test_agents.py` composition tests to assert the new permissions (`allow`
for the exact path before the `/**` deny) and that the prompt includes the path.

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest -q` Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/coder_bee tests
git commit -m "feat(agents): let design and plan write their skill-owned artifacts"
```

______________________________________________________________________

### Task 6: Builder check node

**Files:**

- Modify: `src/coder_bee/agents.py`, `src/coder_bee/prompts.py`,
  `src/coder_bee/graph.py`, `tests/conftest.py`
- Create: `src/coder_bee/nodes/design_check.py`
- Test: `tests/test_agents.py`, `tests/test_prompts.py`,
  `tests/test_nodes_planning.py`, `tests/test_graph.py`

**Interfaces:**

- Produces:

  - `AgentBackend.builder_check(ctx, design: str, design_path: Path) -> BuilderCheckResult`
  - `prompts.builder_check_prompt(issue, design_path, instructions="")`
  - `design_check.check_design(services, state) -> dict`
  - `design_check.route_after_design_check(state) -> Literal["request_input", "plan", "failed"]`

- Consumes: `BuilderCheckResult` from Task 1; `design_path` from Task 5.

- [ ] **Step 1: Write the failing node tests**

```python
def test_builder_check_appends_answers_and_commits(fakes, state):
    fakes.agents.builder_check_result = BuilderCheckResult(
        answered=[BuilderAnswer(question="Which DB?", answer="Postgres", location="Constraints")],
        minor_decisions=[Decision(topic="Table name", chosen="oauth_state", rationale="Matches the repo.")],
    )
    out = check_design(fakes.services, state)
    text = Path(state["design_path"]).read_text()
    assert "## Builder check" in text
    assert "Which DB?" in text and "Postgres" in text
    assert any(d["topic"] == "Table name" for d in out["decisions"])
    assert fakes.git.commits == ["docs: address builder check for issue #7"]
    assert route_after_design_check({**state, **out}) == "plan"


def test_builder_check_blocking_question_routes_to_input(fakes, state):
    fakes.agents.builder_check_result = BuilderCheckResult(
        blocking_questions=[Question(
            question="Which tenant model?", context="It changes the schema.",
            options=["shared", "per-tenant"], has_clear_best_candidate=False,
        )]
    )
    out = check_design(fakes.services, state)
    assert out["open_questions"][0]["question"] == "Which tenant model?"
    assert route_after_design_check({**state, **out}) == "request_input"


def test_builder_check_prompt_wraps_the_pinned_prompt():
    prompt = prompts.builder_check_prompt(_issue(), Path("/w/design.md"))
    assert "builder-check-prompt" in prompt
    assert "answered" in prompt and "minor" in prompt and "theirs" in prompt
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_nodes_planning.py -q -k "builder_check"`
Expected: FAIL with `ModuleNotFoundError` for `coder_bee.nodes.design_check`.

- [ ] **Step 3: Implement the node and the agent method**

`prompts.builder_check_prompt` tells the agent to read
`/skills/brainstorming/builder-check-prompt.md`, use `/w/design.md`, and return
a `BuilderCheckResult` with every question classified into exactly one of
`answered`, `minor_decisions`, or `blocking_questions`; empty piles are empty
lists, not prose.

`DeepAgentBackend.builder_check` builds a read-only agent
(`read_only_worktree=True`), `response_format=BuilderCheckResult`, and returns
`structured_response`.

`nodes/design_check.py`:

```python
def check_design(services, state):
    path = Path(state["design_path"])
    design = path.read_text(encoding="utf-8")
    result = services.agents.builder_check(agent_context(services, state), design, path)
    if result.answered or result.minor_decisions:
        path.write_text(design.rstrip() + "\n\n" + _addendum(result), encoding="utf-8")
        services.git.commit_file(path, f"docs: address builder check for issue #{number}", ...)
    decisions = [*state.get("decisions", []), *[d.model_dump() for d in result.minor_decisions]]
    open_questions = [q.model_dump() for q in result.blocking_questions]
    return {"builder_check": result.model_dump(), "decisions": decisions, "open_questions": open_questions}


def route_after_design_check(state):
    if state.get("error"):
        return "failed"
    if any(not q.get("has_clear_best_candidate", False) for q in state.get("open_questions", [])):
        return "request_input"
    return "plan"
```

Add the node in `graph.py` after `design` and route it:

```python
_forward(builder, "design", "design_check")
builder.add_conditional_edges(
    "design_check", route_after_design_check,
    {"request_input": "request_input", "plan": "plan", "failed": "failed"},
)
```

- [ ] **Step 4: Update the fake agents and the failure-path edge**

`FakeAgents.builder_check` returns `self.builder_check_result` and records
calls. Add the builder-check node to the `_forward`/`_guard` wiring so an
exception routes to `failed`.

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest -q` Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/coder_bee tests
git commit -m "feat(graph): add the brainstorming builder check node"
```

______________________________________________________________________

### Task 7: Working-tree diff tool

**Files:**

- Modify: `src/coder_bee/gitops.py`, `src/coder_bee/tools.py`,
  `tests/conftest.py`
- Test: `tests/test_gitops.py`, `tests/test_tools.py`

**Interfaces:**

- Produces:

  - `Git.worktree_diff(base_sha: str) -> str`
  - `make_worktree_diff_tool(read_diff: Callable[[], str]) -> StructuredTool`

- Consumes: `Git` and the existing `_OUTPUT_TAIL_CHARS` pattern.

- [ ] **Step 1: Write the failing tests**

```python
def test_worktree_diff_includes_uncommitted_and_untracked_files(tmp_path):
    repo = make_repo(tmp_path / "repo")
    g = Git(repo, SubprocessRunner())
    base = g.head()
    (repo / "a.txt").write_text("changed")
    (repo / "new.txt").write_text("new")
    diff = g.worktree_diff(base)
    assert "a.txt" in diff and "new.txt" in diff


def test_worktree_diff_tool_returns_a_bounded_diff():
    tool = make_worktree_diff_tool(lambda: "diff --git a/a.txt b/a.txt\n")
    assert tool.name == "worktree_diff"
    assert "diff --git" in tool.invoke({})
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_gitops.py tests/test_tools.py -q -k "worktree_diff"`
Expected: FAIL with `AttributeError`.

- [ ] **Step 3: Implement**

```python
def worktree_diff(self, base_sha: str) -> str:
    """Return the working-tree diff from base, including untracked files."""
    self._run("add", "-N", "--", ".")
    return self._run("diff", base_sha, "--", ".").stdout
```

`make_worktree_diff_tool` returns a `StructuredTool` with no arguments that
calls `read_diff()`, truncating to a bounded size (20,000 characters) and
appending a truncation marker. Add `FakeGit.worktree_diff` and
`FakeGit.worktree_diff_bases` for the node tests.

- [ ] **Step 4: Run the full suite**

Run: `uv run pytest -q` Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee tests
git commit -m "feat(tools): add a read-only working-tree diff tool"
```

______________________________________________________________________

### Task 8: SDD controller and subagents

**Files:**

- Modify: `src/coder_bee/agents.py`, `src/coder_bee/prompts.py`
- Test: `tests/test_agents.py`, `tests/test_prompts.py`

**Interfaces:**

- Produces:

  - `AgentBackend.implement_sdd(ctx, design, plan, *, implement_base_sha: str, diff: Callable[[], str], findings: Sequence[Finding] = (), prior_report: ImplementationReport | None = None) -> ImplementationReport`
    (temporary name; Task 9 renames it to `implement` and removes the old
    method)
  - `prompts.implement_prompt(issue, design, plan, instructions="", mode="plan", findings=(), prior_report=None)`
  - `prompts.task_implementer_prompt(issue, instructions="")`
  - `prompts.task_reviewer_prompt(issue, instructions="")`

- Consumes: Task 1 schemas, Task 7 `make_worktree_diff_tool`.

- [ ] **Step 1: Write the failing composition tests**

```python
def test_implement_builds_the_sdd_controller_and_subagents(monkeypatch, tmp_path):
    seen = {}
    report = ImplementationReport(summary="done")

    class FakeAgent:
        def invoke(self, payload):
            seen["payload"] = payload
            return {"structured_response": report}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills",
        runner=FakeRunner(), session_id="s",
    )
    out = backend.implement_sdd(
        ctx(tmp_path), design="# Design", plan="# Plan",
        implement_base_sha="base-sha", diff=lambda: "diff --git a/a b/a\n",
    )

    assert out is report
    assert seen["response_format"] is ImplementationReport
    assert [s["name"] for s in seen["subagents"]] == ["task-implementer", "task-reviewer"]
    implementer, reviewer = seen["subagents"]
    assert implementer["model"] is not None
    assert [t.name for t in implementer["tools"]] == ["run_command"]
    assert reviewer["response_format"] is TaskReviewResult
    assert any(
        p.mode == "deny" and "/**" in p.paths for p in reviewer["permissions"]
    )
    assert "/ledger/" in seen["backend"].routes
    prompt = seen["payload"]["messages"][-1]["content"]
    assert "subagent-driven-development" in prompt
    assert "verification-before-completion" in prompt


def test_implement_fix_mode_includes_findings_and_the_prior_report(monkeypatch, tmp_path):
    # same capture pattern; pass findings and prior_report; assert both appear
    ...
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_agents.py -q -k "sdd_controller or fix_mode"`
Expected: FAIL with the old `implement` signature.

- [ ] **Step 3: Implement**

In `agents.py`, add `subagents` and an optional `permissions` override to
`_agent` (the default stays `SKILLS_READ_ONLY`), and build the two `SubAgent`
dicts in `implement_sdd`. The implementer gets `run_command`,
`skills=[SKILLS_PATH]`, and `permissions=list(SKILLS_READ_ONLY)` so it can write
the worktree. The reviewer gets `tools=[]`, `skills=[SKILLS_PATH]`,
`permissions=[*SKILLS_READ_ONLY, deny-write-/**]`, and
`response_format=TaskReviewResult`. The controller gets
`response_format=ImplementationReport`, `tools=[make_worktree_diff_tool(diff)]`,
a `/ledger/` route, and read-only worktree permissions that allow `/ledger/**`
writes first and deny `/**` after it, so it cannot edit code. Create the ledger
directory with `tempfile.mkdtemp`, remove it in a `finally`, and pass
`/ledger/progress.md` in the prompt.

The controller prompt follows `subagent-driven-development`,
`test-driven-development`, and `verification-before-completion`; it carries
`max_review_rounds` as the per-task fix cap and dispatches one implementer per
plan task, then one task reviewer, and re-dispatches a fresh implementer for
fixes. In `fix` mode it dispatches one implementer with the findings and prior
report and returns a merged report. The subagent templates carry the
no-subagents contract.

- [ ] **Step 4: Run the full suite**

Run: `uv run pytest -q` Expected: PASS (the old node still uses the old method
or is updated in Task 9; keep the suite green).

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee tests
git commit -m "feat(agents): run implementation through SDD subagents"
```

______________________________________________________________________

### Task 9: Implement node and report validation

**Files:**

- Modify: `src/coder_bee/nodes/implement.py`, `tests/conftest.py`
- Test: `tests/test_nodes_execution.py`, `tests/test_graph.py`

**Interfaces:**

- Produces:

  - `validate_report(report: ImplementationReport) -> list[str]`
  - `implement_issue` returns `implementation_report` and merges rulings into
    `decisions`

- Consumes: Task 8 `implement`, Task 4 `verified_head`, Task 1
  `ImplementationReport`.

- [ ] **Step 1: Write the failing node tests**

```python
def test_implement_returns_a_valid_report_and_commits(fakes, state):
    out = implement_issue(fakes.services, state)
    assert out["implementation_report"]["tasks"][0]["status"] == "done"
    assert fakes.git.commits == ["feat: implement issue #7"]


def test_implement_rejects_a_done_task_without_evidence(fakes, state):
    fakes.agents.implementation_report = ImplementationReport(
        tasks=[TaskEvidence(title="Add the table", status="done")]
    )
    out = implement_issue(fakes.services, state)
    assert "invalid report" in out["error"]
    assert fakes.git.commits == []


def test_implement_rejects_a_blocked_task(fakes, state):
    fakes.agents.implementation_report = ImplementationReport(
        tasks=[TaskEvidence(title="Add the table", status="blocked", reason="Ambiguous schema")]
    )
    out = implement_issue(fakes.services, state)
    assert "blocked" in out["error"]


def test_implement_merges_rulings_into_the_decision_log(fakes, state):
    fakes.agents.implementation_report = ImplementationReport(
        tasks=[TaskEvidence(title="Add the table", status="done",
                            commands=[CommandEvidence(command="pytest -q", returncode=0)])],
        rulings=[Decision(topic="Column name", chosen="state", rationale="Matches the table.")],
    )
    out = implement_issue(fakes.services, state)
    assert any(d["topic"] == "Column name" for d in out["decisions"])


def test_implement_fix_mode_passes_findings_and_the_prior_report(fakes, state):
    state["review"] = ReviewResult(
        verdict="changes_requested", summary="fix",
        findings=[Finding(severity="major", title="Bug", detail="Broken.")],
    ).model_dump()
    state["implementation_report"] = ImplementationReport(summary="first").model_dump()
    implement_issue(fakes.services, state)
    call = fakes.agents.implement_calls[-1]
    assert call["findings"][0].title == "Bug"
    assert call["prior_report"].summary == "first"
    assert fakes.git.commits == ["fix: address review findings for issue #7"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_nodes_execution.py -q -k "report or blocked or rulings"`
Expected: FAIL because the node still expects a string.

- [ ] **Step 3: Implement**

`implement_issue` reads the design and plan, calls `services.agents.implement`
with `findings`, the prior report from state, and
`diff=lambda: services.git.worktree_diff(implement_base)`. It validates the
report, merges rulings into `state["decisions"]` (deduplicate by topic +
chosen), and commits with `commit_phase`. Rename `implement_sdd` to `implement`,
update the `AgentBackend` protocol, and remove the old string-returning method
and its tests. `validate_report` returns messages for:

- no tasks;
- an empty task title;
- a `done` task with no command evidence;
- a `blocked` task with no reason.

If any problem exists, return `{"error": "implement: invalid report: ..."}` and
do not commit. Blocked tasks are reported by title and reason.

- [ ] **Step 4: Run the full suite**

Run: `uv run pytest -q` Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee tests
git commit -m "feat(implement): validate the implementation report before committing"
```

______________________________________________________________________

### Task 10: Review report input and declined-to-judge

**Files:**

- Modify: `src/coder_bee/agents.py`, `src/coder_bee/prompts.py`,
  `src/coder_bee/nodes/review.py`, `tests/conftest.py`
- Test: `tests/test_agents.py`, `tests/test_prompts.py`,
  `tests/test_nodes_execution.py`

**Interfaces:**

- Produces:

  - `AgentBackend.review(ctx, design, plan, diff, verification_output, report: ImplementationReport | None = None) -> ReviewResult`
  - `prompts.review_prompt(issue, design, plan, diff, verification_output, instructions="", report=None)`

- Consumes: Task 9 `implementation_report`.

- [ ] **Step 1: Write the failing tests**

```python
def test_review_prompt_uses_the_reviewer_template_and_declined_list():
    prompt = prompts.review_prompt(
        _issue(), "# Design", "# Plan", "diff", "ok",
        report=ImplementationReport(summary="task evidence"),
    )
    assert "code-reviewer.md" in prompt
    assert "declined to judge" in prompt.lower()
    assert "spec" in prompt.lower() and "silence" in prompt.lower()
    assert "task evidence" in prompt


def test_review_passes_the_report_to_the_agent(fakes, state):
    state["implementation_report"] = ImplementationReport(summary="report").model_dump()
    review_issue(fakes.services, state)
    assert fakes.agents.reviews[-1][-1].summary == "report"


def test_review_keeps_declined_to_judge_lines(fakes, state):
    fakes.agents.review_result = ReviewResult(
        verdict="approve", summary="ok", findings=[],
        declined_to_judge=["Concurrency is outside the spec."],
    )
    out = review_issue(fakes.services, state)
    assert out["review"]["declined_to_judge"] == ["Concurrency is outside the spec."]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_prompts.py tests/test_nodes_execution.py -q -k "declined"`
Expected: FAIL.

- [ ] **Step 3: Implement**

Add the report parameter to `review` and `review_prompt`; include the report's
summary, task titles/statuses, rulings, and deferred minors in the prompt. Add
the `requesting-code-review/code-reviewer.md` reference, the spec-silence
rubric, and the "declined to judge" output requirement. The node passes the
report from state.

- [ ] **Step 4: Run the full suite**

Run: `uv run pytest -q` Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee tests
git commit -m "feat(review): add report evidence and declined-to-judge lines"
```

______________________________________________________________________

### Task 11: Publication evidence

**Files:**

- Modify: `src/coder_bee/nodes/publish.py`
- Test: `tests/test_nodes_execution.py`, `tests/test_graph.py`

**Interfaces:**

- Produces: evidence comment sections for task verification, deferred minors,
  and reviewer declined-to-judge lines.

- Consumes: `implementation_report` from Task 9,
  `ReviewResult.declined_to_judge` from Task 10.

- [ ] **Step 1: Write the failing tests**

```python
def test_evidence_comment_lists_task_verification(fakes, state):
    register_worktree(fakes, state)
    state["implementation_report"] = ImplementationReport(
        tasks=[TaskEvidence(title="Add the table", status="done",
                            commands=[CommandEvidence(command="pytest tests/test_db.py -q", returncode=0)])]
    ).model_dump()
    publish_issue(fakes.services, state)
    comment = fakes.github.pr_comments[-1]
    assert "## Task verification" in comment
    assert "Add the table" in comment
    assert "pytest tests/test_db.py -q" in comment


def test_evidence_comment_lists_deferred_minors_and_declined_lines(fakes, state):
    register_worktree(fakes, state)
    state["implementation_report"] = ImplementationReport(
        deferred_minors=[Finding(severity="minor", title="Rename", detail="Shorter name.")]
    ).model_dump()
    state["review"] = ReviewResult(
        verdict="approve", summary="ok", findings=[],
        declined_to_judge=["Concurrency is outside the spec."],
    ).model_dump()
    publish_issue(fakes.services, state)
    comment = fakes.github.pr_comments[-1]
    assert "## Deferred minors" in comment and "Rename" in comment
    assert "## Reviewer declined to judge" in comment
    assert "Concurrency is outside the spec." in comment
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_nodes_execution.py -q -k "task_verification or declined_lines"`
Expected: FAIL.

- [ ] **Step 3: Implement**

Extend `_evidence_comment` to add the three sections when their data exists.
Keep the existing Verification, Review, and Decisions sections. The decisions
table already includes the merged rulings from Task 9.

- [ ] **Step 4: Run the full suite**

Run: `uv run pytest -q` Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/nodes/publish.py tests
git commit -m "feat(publish): surface task evidence and reviewer deferrals"
```

______________________________________________________________________

### Task 12: Graph integration tests

**Files:**

- Test: `tests/test_graph.py`, `tests/conftest.py`

**Interfaces:**

- Consumes: all prior tasks.

- [ ] **Step 1: Write the failing end-to-end tests**

```python
def test_clean_builder_check_reaches_publish(fakes):
    settled(fakes)
    result = run_graph(fakes)
    assert result["outcome"] == "pr"
    assert fakes.agents.builder_check_calls  # the node ran


def test_blocking_builder_check_reaches_needs_input(fakes):
    settled(fakes)
    fakes.agents.builder_check_result = BuilderCheckResult(
        blocking_questions=[Question(
            question="Which tenant model?", context="Schema changes.",
            options=["shared", "per-tenant"], has_clear_best_candidate=False,
        )]
    )
    result = run_graph(fakes)
    assert result["outcome"] == "needs_input"
    assert fakes.github.created_prs == []
    assert fakes.github.needs_input == [7]


def test_blocked_task_report_fails_without_a_pr(fakes):
    settled(fakes)
    fakes.agents.implementation_report = ImplementationReport(
        tasks=[TaskEvidence(title="Add the table", status="blocked", reason="Ambiguous")]
    )
    result = run_graph(fakes)
    assert result["outcome"] == "failed"
    assert fakes.github.created_prs == []
    assert fakes.git.pushes == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_graph.py -q -k "builder_check or blocked_task"`
Expected: FAIL for the new paths.

- [ ] **Step 3: Fix the wiring and the fake state**

Ensure the graph calls `design_check`, the fake builder check returns a clean
result by default, `state` carries `verified_head`, and the publish guard is
reached only after a green verify. The verified-head mismatch itself is covered
by the node test in Task 4; keep the graph tests for the builder check and the
blocked report.

- [ ] **Step 4: Run the full suite**

Run: `uv run pytest -q` Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add tests
git commit -m "test(graph): cover builder checks, blocked reports, and verified heads"
```

______________________________________________________________________

### Task 13: README and docs

**Files:**

- Modify: `README.md`
- Test: `uv run pytest -q` (no test change required)

**Interfaces:** none.

- [ ] **Step 1: Update the flow and phases**

Add `design_check` to the graph diagram and the phase list. Describe the builder
check, its needs-input path, and the deferred PR approval. Describe the SDD
controller, per-task implementer/reviewer subagents, the `ImplementationReport`,
and the `verified_head` guard.

- [ ] **Step 2: Update the command section**

Replace the allowed-commands description with: explicit `allowed_commands` wins;
otherwise the detected family's prefixes replace the defaults; no family falls
back to the defaults; the canonical verify command is always permitted. List the
families and note the `yarn`/`pnpm` publish closure.

- [ ] **Step 3: Update the evidence section**

List the new PR comment sections: task verification, deferred minors, reviewer
declined-to-judge lines.

- [ ] **Step 4: Run the suite and commit**

Run: `uv run pytest -q` Expected: PASS.

```bash
git add README.md
git commit -m "docs: describe the superpowers integration"
```
