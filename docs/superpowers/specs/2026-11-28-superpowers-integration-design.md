# coder-bee × superpowers integration — design

Date: 2026-11-28 Status: approved (2026-11-28)

## Intent

coder-bee runs the obra/superpowers loop unattended. The graph owns lifecycle
and policy; the agent owns judgment. This design closes the gap between the two:
where a skill already defines a step better than a hand-rolled prompt or node,
the skill owns the content; where a deterministic guarantee is required
(terminal outcomes, canonical verification, git and GitHub writes), the graph
keeps it.

Two frictions motivated the change:

- **Output quality.** The loop is thinner than the skills it cites. The
  brainstorming builder check, `writing-plans`' structure,
  `subagent-driven- development`'s per-task review, and
  `verification-before-completion`'s evidence discipline never reach the run.
- **Speed.** One large implementer context does every task. Fresh, cheaper
  per-task contexts should cut turns and cost.

## Goals

- Use `brainstorming` and `writing-plans` directly: the agents write their own
  design and plan artifacts following the skills, and `prompts.py` stops
  restating skill structure.
- Add the brainstorming builder check as a graph step and route its unresolved
  questions through the existing `needs-input` path.
- Replace the single implementer with a subagent-driven controller: per-task
  implementer and task reviewer subagents, model tiers, a ledger, and per-task
  TDD evidence.
- Make verification thorough: per-task evidence from
  `verification-before-completion`, plus the canonical full-suite gate.
- Make "a green run only proves the tree it ran on" explicit with
  `verified_head`.
- Add the reviewer's "declined to judge" list and the spec-silence rubric.
- Detect the stack family and add curated command prefixes so the agent can run
  the focused commands the skills call for.
- Keep the graph deterministic for claiming, the canonical verify gate, terminal
  routing, and every git and GitHub write.

## Non-goals

- Parallel implementation tasks. SDD subagents are sequential; the speed win is
  fresh context and cheaper models, not concurrency.
- Resuming interrupted runs; rerunning the target remains the recovery path.
- A PR-feedback loop. The worktree is kept after publication so a human or
  another agent can continue there, but the harness still ends at publication.
- Changing deferred approval: the PR reviewer approves design, plan, and code
  together.
- A model-chosen verification command.
- A new model-tier configuration.

## Anti-goals

- A pull request with a failing suite, an unresolved critical or major finding,
  or an unverified tree.
- Letting the model decide whether tests pass or whether to publish.
- Dropping a reviewer finding or a builder question silently.
- Publishing a design or plan artifact the graph did not read.
- A command prefix that reaches the network or a package registry.

## Constraints

- Python 3.12, `uv`, `deepagents` 0.7.x, `langgraph`.
- Deep Agents `subagents` are available: `SubAgent` supports `name`,
  `description`, `tools`, `model`, `skills`, `permissions`, `response_format`,
  `system_prompt`, and `mode`.
- Skills stay vendored at the pinned ref; no new skills.
- Commands run without a shell, through a token-prefix allowlist, with denied
  tokens and a sanitized environment.
- One graph-owned commit per phase; the agent never commits, pushes, labels, or
  comments.
- `max_review_rounds` (1..5, default 2) is the single fix-round knob.

## Approaches considered

1. **Prompt-only tightening.** Cite the unused skills and copy their contracts
   into prompts. Cheapest, but it is static text again, adds no subagents, and
   cannot help speed. Rejected.
2. **Agent-owned phases plus one new `design_check` node (chosen).** Keep the
   graph shell. Use Deep Agents subagents inside `implement`, add a
   fresh-context builder check after `design`, and use the skills directly for
   the artifacts and per-task evidence. Smallest change that buys the output and
   context wins.
3. **Graph-owned task loop.** The plan returns structured tasks and the graph
   iterates implement → review per task. Strongest guarantees, but it rebuilds
   SDD's controller in Python, needs a brittle plan-to-structure contract, and
   removes the adaptability that motivated the work. Rejected for now; the
   structured report is the seam if it is needed later.

## The design

### Skill-owned artifacts: design and plan

- `design` and `plan` receive the exact output path. The agent follows the skill
  and writes the file itself, including `writing-plans`' self-review.
- The prompt overrides only the skills' human interaction points: no human is
  present, the execution method is already subagent-driven, and the human gate
  is the PR. It does not restate the skill's sections.
- The graph checks that the file exists and is non-empty (one retry, then fail),
  commits only that path, and records it in state.
- Paths stay `docs/superpowers/specs/YYYY-MM-DD-<slug>-design.md` and
  `docs/superpowers/plans/YYYY-MM-DD-<slug>-plan.md`.
- The `brainstorming` approval gate stays deferred to PR review, as documented
  today.

### `design_check` (new node)

- Runs after `design`, before `plan`.
- Fresh-context builder check using
  `skills/brainstorming/builder-check-prompt.md`, with read-only worktree access
  and the domain "software engineer".
- The pinned prompt asks only for ranked questions. `prompts.py` wraps it with
  the three-pile output contract instead of editing the vendored skill: classify
  every question as answered by the document (give the answer), minor (settle it
  with a `Decision`), or theirs (a human must decide). Return an empty list
  rather than prose when a pile is empty.
- Returns `BuilderCheckResult`:
  - `answered`: questions the document already answers, with the answer to add.
  - `minor_decisions`: calls a sensible builder can settle, as `Decision`s.
  - `blocking_questions`: the "theirs" pile, as `Question`s with
    `has_clear_best_candidate=False`.
- The node appends an addendum to the design doc with the answers and decisions,
  commits it, adds the decisions to state, and sets `open_questions` to the
  blocking questions.
- Routing: any blocking question → `request_input`; otherwise → `plan`; on error
  → `failed`.
- This is the one structural addition. It reuses the existing needs-input
  comment, label, and cleanup.
- Limitation: a needs-input stop cleans up the worktree, so the next run
  re-designs. Documented.

### Implementation

- `implement` is an SDD controller Deep Agent. It follows
  `subagent-driven-development`, `test-driven-development`, and
  `verification-before-completion`.

- Subagents:

  - `task-implementer`: `model=config.model`, `tools=[run_command]`, skills
    mounted, writes the worktree. It receives one task's text, the design, the
    plan's interfaces and global constraints, and the report path. It never
    dispatches subagents and never commits.
  - `task-reviewer`: `model=config.review_model`, `tools=[]`, read-only
    worktree, `response_format=TaskReviewResult`. It receives the task brief,
    the implementer report, the cumulative diff, and the global constraints. It
    returns spec compliance, quality verdict, findings, and declined-to-judge
    lines.

- Controller tools: filesystem access and a read-only `worktree_diff` tool, plus
  a writable `/ledger/` mount outside the worktree for `progress.md`.

- `worktree_diff` returns the working-tree diff from the commit the implement
  node started on (`implement_base_sha`, recorded by the node), plus untracked
  files. `Git.diff` is `git diff <base>...HEAD` and would miss uncommitted
  implementation work; the final `review` keeps the HEAD-based diff because the
  graph has committed by then.

- Per task: dispatch implementer → TDD red/green evidence → dispatch task
  reviewer → fix loop up to `max_review_rounds`, re-dispatching a fresh
  implementer with the prior report and recording rulings and deferred minors.
  Deep Agents' `task` tool starts a fresh subagent per call; there is no
  live-subagent resume.

- Review-driven fix rounds reuse the same node in `fix` mode: one fresh
  implementer receives the blocking findings, the prior report, and the design
  and plan. The controller returns a merged report that keeps the task evidence
  and adds the fixes. The graph's `review` is the scoped re-review, so the
  controller does not dispatch a second reviewer for fixes.

- The graph commits one change after the node, as today: `reset_soft` to the
  expected head, then `commit_all`. The controller must not commit.

- The controller returns `ImplementationReport` through structured output: tasks
  with status and command evidence, rulings, deferred minors, summary, and
  unfinished work. The graph validates it before routing:

  - every task has a title and a status;
  - every `done` task has at least one command evidence entry with a command and
    an integer return code;
  - every `blocked` task has a reason.

  A `blocked` task, or an invalid report, fails the node with the reasons. A
  task review that exhausts its fix rounds with an unresolved critical or major
  marks the task `blocked`, so the anti-goal holds: no PR ships it.

- Task reviewers return structured JSON in a `ToolMessage`; the controller's
  report is the only structured state. The graph cannot detect a finding the
  controller omits; the final `review` is the backstop.

- Cumulative-diff tradeoff: task reviewers see the whole implementation so far
  and are scoped to the task's files. If that proves noisy, a `commit_task` tool
  can give per-task diffs; not in v1.

- The final whole-branch review stays the graph's `review` node; the controller
  does not duplicate it.

### Verification

- The `verify` node remains the canonical gate. It runs the resolved suite on
  the branch.
- If the command changes the tracked tree or moves HEAD, the node commits the
  changes and re-runs once on the settled tree; a second change fails the run.
- On a green, settled run it records `verified_head` (the HEAD the suite passed
  on) and keeps the existing fix-round budget.
- The node attaches the controller's per-task evidence to state for the review
  and the PR comment.
- The canonical command is never chosen by the model.

### Review and fix rounds

- `review` stays a fresh-context structured call, now with
  `ReviewResult.declined_to_judge`.
- The prompt uses `requesting-code-review/code-reviewer.md`: the spec is a
  vision document, list what you decline to judge, read-only, no subagents.
- The reviewer also receives the `ImplementationReport` and the plan's Review
  Focus.
- Blocking findings route back to `implement` in `fix` mode: one fresh
  implementer, the findings, the prior report, and the design and plan; the
  returned report merges the fix evidence. The graph's `review` is the
  re-review, so the controller does not dispatch a second reviewer.
- A clean review with declined-to-judge lines publishes; those lines appear in
  the evidence comment as "Reviewer declined to judge — human decision." This is
  the deferred-approval adaptation; nothing is dropped silently.
- The fix prompt keeps `receiving-code-review`: verify each finding, push back
  with a reason, test each fix, and fix the failing suite without redoing
  completed tasks. A verification failure re-enters `implement` in fix mode with
  the failing command and output tail.

### Publication

- `publish` asserts `git.head() == verified_head` before pushing; a mismatch
  fails with "tree changed after verification."
- The evidence comment gains per-task test evidence, implementation rulings,
  deferred minors, unfinished work, and the reviewer's declined-to-judge lines,
  alongside the existing verification output, review summary, and decision
  table.
- The publish agent remains read-only on the worktree and does not re-run the
  suite.
- The worktree is kept after publication for PR feedback, matching
  `finishing-a-development-branch` Option 2. super-bee still has no automated
  PR-feedback loop; a rerun with an open PR reuses the kept worktree and ends at
  publication.

### Command surface

- Family detection is independent of the verify command: it reads repo markers
  (`uv.lock`/`pyproject.toml`, `package.json`, `Cargo.toml`, `go.mod`,
  `Makefile`, `gradlew`/`mvnw`/`pom.xml`) and the verify command's argv, then
  returns a set of families. An explicit `verify_command` still gets markers and
  the command hint, so the common configured case is not left at `unknown`.
  Multiple matching families union their prefixes.
- `ResolvedConfig` records whether `allowed_commands` was explicitly configured;
  the resolved value alone cannot tell, because `GlobalConfig` defaults to the
  built-in list.
- An explicit `allowed_commands` list wins. The canonical verify command is
  always added as a whole command prefix, so nothing wider is permitted.
- When the list was not explicit, the run uses the detected families' curated
  prefixes:
  - Python: `uv run`, `pytest`, `python -m pytest`, `ruff`, `mypy`.
  - Node: `npm test`, `npm run`, `pnpm test`, `pnpm run`, `yarn test`,
    `yarn run`; optional `npx --no-install`.
  - Rust: `cargo test`, `cargo clippy`, `cargo fmt`, `cargo build`,
    `cargo check`.
  - Go: `go test`, `go vet`, `go build`.
  - Make: `make`.
  - JVM: `./gradlew test`, `./gradlew check`, `./gradlew build`, `./mvnw test`,
    `./mvnw verify`, `./mvnw package`.
- When the list was not explicit and at least one family is detected, the run
  replaces the built-in defaults with the union of the family prefixes. When no
  family is detected, it falls back to the built-in defaults. This keeps the
  surface tight: a Rust or Go repo does not carry `uv sync` or `npm run`, and a
  polyglot repo carries only the families its markers and verify command
  actually name.
- Replace the bare `yarn` and `pnpm` defaults with `yarn test`, `yarn run`,
  `pnpm test`, and `pnpm run`, closing `yarn publish` and `pnpm publish`.
- Keep token-prefix matching, denied tokens, and no-shell validation. The
  trusted-repo model still allows a script to do whatever it contains.

### Schemas and state

- New schemas: `BuilderAnswer`, `BuilderCheckResult`, `CommandEvidence`,
  `TaskEvidence`, `TaskReviewResult`, `ImplementationReport`.
- `ReviewResult.declined_to_judge: list[str] = []`.
- `GraphState` adds `builder_check`, `implementation_report`, and
  `verified_head`.
- No new model config: the controller and implementers use `model`; the task and
  final reviewers use `review_model`.

### Graph

```
resolve -> claim -> prepare
  -> publish (END)                when an open PR already exists
  -> name -> brainstorm
       -> request_input (END)     when a question has no clear best candidate
       -> design -> design_check
            -> request_input (END)  when the builder check has a "theirs" question
            -> plan -> implement -> verify
                 -> review -> publish (END)
                 -> implement          while fix rounds remain
                 -> failed (END)       when tests or review findings exhaust them
```

## What the builder must decide

- How to validate the design and plan files: existence and non-empty, with an
  optional structural check.
- How to mount `/ledger/` in the composite backend and how the controller writes
  to it.
- How to implement `worktree_diff` without disturbing the index the graph will
  commit (intent-to-add versus untracked-file enumeration).
- How to extend the fake agents in tests for subagents and structured reports.
- How to keep the single-commit policy while the controller has task-level
  reviews.
- How to carry the detected families through `ResolvedConfig`, the CLI, and
  `_services_from_configurable` without breaking the public `VerifyCommand`
  contract.
- How to update the README graph, phases, deviation, and command sections.

## Risks and open questions

- Subagent cost and latency; the report and ledger make it observable.
- Re-dispatching a fresh implementer per round costs a re-read; the report file
  keeps it bounded.
- The controller transcribes task-review JSON into the report; an omitted
  finding is invisible to the graph, and the final review is the backstop.
- Controller non-compliance with the plan; report validation fails the node.
- Cumulative-diff review noise; the `commit_task` alternative is documented.
- Builder check over-asking; a needs-input stop is expensive and loses the
  worktree.
- `max_review_rounds` reused for per-task and final; a separate knob may be
  needed.
- Deferring declined-to-judge lines to the PR is a deviation; the alternative is
  a graph adjudication node.
- Family replacement can drop a default a mis-detected repo needed; the
  no-family fallback and the marker-plus-command union bound it.
- The `verified_head` re-run can oscillate on a verify command that rewrites
  tracked files; one retry, then fail.

## Explicit deviations from superpowers

- No human approval before implementation; approval is deferred to PR review
  (existing).
- The builder check's "theirs" pile stops the run through the needs-input path
  instead of an inline conversation.
- The reviewer's declined-to-judge lines are surfaced to the PR reviewer rather
  than ruled on by the executor.
- The per-task cap is `max_review_rounds`, not SDD's fixed five, and the
  controller re-dispatches a fresh implementer with the prior report instead of
  resuming a live subagent or escalating models, because Deep Agents' `task`
  tool has no child-session resume and there is no per-role tier config.
- `finishing-a-development-branch`'s final suite run is represented by
  `verified_head`, not a literal second run.

## How we know it worked

- The design and plan files contain the skills' structure without coder-bee
  restating it.
- A run with a design-level ambiguity stops via needs-input after the builder
  check.
- The PR comment shows per-task test evidence, implementation rulings, and any
  declined-to-judge lines.
- A red suite ends in `failed`; no pull request is created or pushed.
- The suite gate cannot publish a tree that changed after verification.
- A mid-sized issue's logs show per-task implementer and reviewer subagent
  calls.
