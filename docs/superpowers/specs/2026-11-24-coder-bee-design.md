# coder-bee — design

Date: 2026-11-24 Status: awaiting approval

## Intent

A LangGraph application that turns GitHub issues into finished work. It accepts
either **one issue** or **one repository**:

- **Issue target:** process that issue, regardless of labels.
- **Repository target:** process every open issue labeled ready for the agent.

For each issue it runs the obra/superpowers development loop and ends in exactly
one of two success states:

1. **A ready-to-review pull request** — implementation, tests, and the
   superpowers design/plan artifacts committed to a branch.
2. **An issue comment with open questions** — only when brainstorming found a
   genuine question with no clear best candidate. The issue is labeled
   `agent:needs-input` and removed from the ready queue.

Anything else is a failure and must be reported, never silently converted into a
PR.

When a repository is targeted, `--workers` limits how many issues are processed
concurrently. Each issue still runs the full sequential superpowers loop. Issue
comments are read along with the issue body, so answers to a previous
needs-input comment are available on the next run.

## Why

The backlog already lives in GitHub Issues. The superpowers skills already
encode a disciplined loop (brainstorm → design → plan → TDD → review). What is
missing is a deterministic harness that applies that loop unattended, stops only
for real ambiguity, and leaves reviewable evidence.

## Goals

- One positional target: an issue URL or a repository (`owner/name` or URL).
- Repository mode processes every open issue carrying the configured `ready`
  label.
- `--workers N` (default 1, max 8) limits concurrent issue processing; it has no
  effect on a single issue, whose phases remain sequential.
- Comments on the issue are part of the input, including answers to prior agent
  questions.
- Deterministic routing for the two terminal outcomes (graph edges, not model
  judgment).
- Every judgment call made without the user is recorded and surfaced on the PR.
- Superpowers skills are used as installed skills, not reimplemented as prompts.
- Idempotent enough to retry safely: no duplicate branches/PRs, no
  double-claiming.
- Runs entirely locally and in-process; no Agent Server or LangSmith deployment
  is required.

## Non-goals

- Merging PRs, deploying, or releasing.
- Remote or hosted execution; the CLI is the only runtime.
- A web UI or multi-tenant service.
- Priority ordering or backlog grooming beyond the ready label.
- Resuming interrupted runs; rerunning the target is the recovery path.
- Processing more than `--workers` issues at once.
- Parallelizing phases within a single issue.
- Reproducing GitHub permissions beyond what the authenticated `gh` CLI can do.
- Replacing human review. The PR review is the human gate.

## Anti-goals

- Opening a PR that has failing tests, unresolved critical review findings, or
  no design artifact.
- Guessing through an ambiguity that a maintainer should answer.
- Making the run's outcome depend on the model "deciding to stop".
- Silent partial success (e.g. PR opened but decisions comment failed without
  being reported).

## Constraints

- Python 3.12, `uv`, `deepagents`, `langgraph`, `langchain`. `langgraph-cli` is
  optional and installed separately only for `langgraph dev`/Studio.
- One machine, one local filesystem, one SQLite checkpointer. No server, queue,
  or distributed lock.
- GitHub access through the already-authenticated `gh` CLI (scopes: `repo`). No
  PAT storage.
- Superpowers skills live in `~/.agents/skills`; selected skills are vendored
  into the repo at a pinned commit for reproducibility.
- `langgraph.json` contract verified against current docs: `dependencies` +
  `graphs` + `env` + `python_version`.
- Deep Agents supports native skill loading via `skills=[...]` with a filesystem
  backend. Test and build commands run through a narrow custom tool, not
  `LocalShellBackend` (see Security).

## Approaches considered

1. **Hybrid deterministic graph (chosen).** LangGraph owns input validation,
   claiming, routing, git, and publication. A Deep Agent owns the open-ended
   implementation work inside a worktree. Policy is testable; coding benefits
   from the harness.
2. **Single Deep Agent.** One prompt follows superpowers end-to-end. Least code,
   but stopping for real ambiguity and guaranteeing a PR become model judgment,
   with no reliable branch to test.
3. **Hand-wired phases with `create_agent`.** Maximum control, but reimplements
   planning, filesystem, delegation, and review plumbing that Deep Agents
   already provides.

Approach 1 was selected because the two terminal outcomes are policy decisions
and must not be delegated to a prompt.

## Deviation from superpowers (explicit)

`brainstorming` hard-gates implementation on human approval of the design doc.
This design **replaces that gate with deferred approval at PR review**. The
design doc and plan are committed to the branch and linked from the PR body, so
the reviewer approves them together with the code. The only early exit is the
question-comment path defined below. This deviation is documented in the README
and in each generated PR body.

## Architecture

```
coder-bee/
├── langgraph.json
├── pyproject.toml
├── .env.example
├── README.md
├── .coder-bee.example.yml
├── skills/                     # vendored superpowers skills + SOURCE.md (pinned ref)
├── scripts/
│   └── sync_skills.py          # refresh vendored skills from obra/superpowers
├── src/coder_bee/
│   ├── cli.py                  # target parsing + repository batch orchestration
│   ├── config.py               # RunConfig (pydantic), load + validate
│   ├── state.py                # GraphState TypedDict
│   ├── schemas.py              # BrainstormResult, ReviewResult
│   ├── github.py               # gh wrapper (list ready, view with comments, comment, label, pr)
│   ├── gitops.py               # clone/worktree/branch/commit/push
│   ├── tools.py                # run_command allowlist tool with sanitized env
│   ├── batch.py                # bounded concurrency across issues
│   ├── recovery.py             # signal handling, locks, stale-claim reconciliation
│   ├── agent.py                # build_planner(), build_implementer(), build_reviewer()
│   ├── graph.py                # graph assembly + exported `make_graph`
│   └── nodes/
│       ├── resolve.py
│       ├── claim.py
│       ├── brainstorm.py
│       ├── design.py
│       ├── plan.py
│       ├── implement.py
│       ├── verify.py
│       ├── review.py
│       ├── publish.py
│       └── needs_input.py
└── tests/
```

`langgraph.json`:

```json
{
  "dependencies": ["."],
  "graphs": { "coder_bee": "./src/coder_bee/graph.py:make_graph" },
  "env": ".env",
  "python_version": "3.12"
}
```

### Skill loading

"Vendored" means the selected obra/superpowers skill directories (`SKILL.md`
plus supporting files) are **copied into this repository's `skills/` and
committed**, not symlinked from `~/.agents/skills` and not cloned at runtime.
`skills/SOURCE.md` records the upstream URL and commit SHA;
`scripts/sync_skills.py` refreshes the copies deliberately. This makes runs
reproducible offline and on Server/CI, and freezes behavior against upstream
changes.

Deep Agents resolves `skills=[...]` relative to its backend root, which is the
issue worktree. The tool repo's `skills/` is therefore exposed with a
`CompositeBackend`: default `FilesystemBackend(root_dir=worktree)`, plus a
`/skills/` route to `FilesystemBackend(root_dir=<coder-bee>/skills)`. A Deep
Agents filesystem permission denies writes under `/skills/**` for every agent
phase, so the vendored files cannot be edited outside the worktree or PR review.
The agent reads `/skills/<name>/SKILL.md`; those files never appear in the
target worktree, the diff, or the PR. The `skills/` directory is used from a
checkout and is not included in the built wheel.

## Graph

```
START → resolve_issue ──(invalid/closed)──→ failed (END)
             │
             ▼
           claim
             │
             ▼
    prepare_worktree ──(open PR exists)──→ publish
             │
             │ no PR
             ▼
         brainstorm
             │
     ┌───────┴────────────────┐
     │ genuine open question   │ no blocking question
     ▼                         ▼
 needs_input (END)           design
                                │
                                ▼
                              plan
                                │
                                ▼
                            implement
                                │
                                ▼
                             verify ──(fail, rounds left)──┐
                                │                          │
                                │ pass                     │
                                ▼                          │
                             review ──(fixable findings)───┘
                                │
                                │ clean / only minor
                                ▼
                             publish
                                │
                                ▼
                               END
```

- No mid-run interrupts. State is checkpointed per superstep, but coder-bee v1
  does not expose resume: a killed run restarts. See Checkpointer.
- The worktree is provisioned before brainstorming so brainstorm, design, and
  plan can read the real codebase; their artifacts are written directly into it.
- `needs_input` and `failed` remove the worktree and local branch before ending,
  so a requeued issue starts clean. Remote branches are never force-pushed or
  deleted by a failed run.
- `publish` removes the worktree after a successful or partial publication and
  keeps the local branch because an open PR owns it.
- Verification and review have separate fix budgets, each capped by
  `max_review_rounds` (default 2), so `max_review_rounds=N` means N fix attempts
  for each phase. Exhausting either budget routes to `failed` with the limit and
  the final evidence or blocking findings in the recorded error.
- `failed` posts an issue comment with the failing command, output tail, and run
  id, adds `agent:failed`, and removes `agent:in-progress`. It never opens a PR.
  If resolution fails before claiming, it exits non-zero without touching labels
  or comments.

## State

`GraphState` (TypedDict, checkpointed): `issue_url`, `repo` (`owner/name`),
`repo_url`, `issue` (`number`, `title`, `body`, `url`, `state`, `labels`),
`human_answers` (author, body, url, createdAt), `previous_questions`, `branch`,
`worktree_path`, `worktree_base_sha`, `design_path`, `plan_path`, `brainstorm`
(`BrainstormResult`), `test_evidence`, `review` (`ReviewResult`),
`review_round`, `verify_failures`, `existing_pr_url`, `thread_id`, `decisions`,
`open_questions`, `pr_url`, `comment_url`, `outcome` (`pr` | `needs_input` |
`failed` | `partial`), `error`. `review_round` and `verify_failures` are
independent fix-attempt counters; each is capped by `max_review_rounds`.

## Brainstorm contract

The brainstorm node calls a Deep Agent with the vendored `brainstorming` skill.
Its input is the issue body plus every comment. The issue is read with
`gh issue view <n> --json number,title,body,url,state,labels`; comments come
from `gh api repos/<owner>/<repo>/issues/<n>/comments --paginate --slurp`,
because `gh issue view --json` cannot be combined with `--comments`. Comments
carrying `<!-- coder-bee:needs-input -->` are the agent's own questions and are
excluded from that input; human replies after the most recent such marker become
`human_answers`.

The agent returns a structured `BrainstormResult`:

```python
class Decision(BaseModel):
    topic: str
    chosen: str
    rationale: str
    alternatives: list[str] = []
    made_without_user_input: bool = True

class Question(BaseModel):
    question: str
    context: str
    options: list[str] = []
    recommendation: str | None = None
    has_clear_best_candidate: bool

class BrainstormResult(BaseModel):
    summary: str
    approach: str
    decisions: list[Decision]
    open_questions: list[Question]
```

A human answer is authoritative: the agent must not re-ask an answered question,
and the resulting decision is recorded with `made_without_user_input=False` so
it is excluded from the PR decision log. If an answer leaves a new material
ambiguity, that is a new `Question`.

Routing rule:

- If **any** `open_questions` entry has `has_clear_best_candidate == False`,
  route to `needs_input`. Every such question is posted; questions with a clear
  best candidate and all `decisions` are folded into the comment as context, not
  as blockers.
- Otherwise, the best candidate is chosen for each question, converted into a
  `Decision`, and the run continues.

A question only counts as genuine when the options differ materially in what
gets built. Style preferences, naming, and details a competent implementer can
settle are not questions.

## Review contract

The reviewer is a fresh-context model call with no tools. It receives the design
doc, the plan, the full `git diff <base>...HEAD`, and the recorded verification
output. It does not re-run tests; a missing or irrelevant test is itself a
finding.

```python
class Finding(BaseModel):
    severity: Literal["critical", "major", "minor"]
    title: str
    file: str | None = None
    line: int | None = None
    detail: str
    suggested_fix: str | None = None

class ReviewResult(BaseModel):
    verdict: Literal["approve", "changes_requested"]
    summary: str
    findings: list[Finding]
```

Routing is code, not judgment:

- Any `critical` or `major` finding → back to `implement` for a fix round, for
  up to `max_review_rounds` fix attempts, then `failed`. The verification loop
  has the same independent budget.
- `minor` findings only, or `approve` → `publish`. Minor findings are listed in
  the PR body under "Non-blocking findings" so the human reviewer sees them.
- The reviewer cannot block on style preferences; those are `minor` by
  definition.

## Parallelism across issues

Repository mode lists ready issues and runs one independent graph invocation per
issue. `batch.py` bounds concurrency; the graph itself remains single-issue and
sequential.

- **Listing:**
  `gh issue list --state open --label <ready> --json number,title,url,labels,createdAt`,
  oldest first. Each issue is re-fetched before claiming, because it may have
  changed since listing.
- **`--workers N`:** `1..8`, default from `CODER_BEE_WORKERS`, then the repo
  `workers`, then the global `workers`, then `1`. `0`, negative, or >8 is a CLI
  error.
- **Isolation:** each issue gets its own worktree, branch, checkpoint thread,
  and outcome. The cached clone is fetched once before the batch; worktrees are
  created per issue.
- **Failures:** a failed issue does not cancel in-flight issues and does not
  stop the queue. The batch continues, prints a per-issue summary, and exits `1`
  if any issue failed.
- **Single-issue target:** `--workers` is accepted but has no effect; phases run
  sequentially.

## Terminal outcomes

### PR path

Branch: `agent/issue-<number>-<slug>`. Worktree:
`.../<owner>__<repo>/issue-<number>`.

The agent phases work in the worktree with a
`FilesystemBackend(root_dir=worktree)`, native skills from `skills/`, and one
custom `run_command` tool limited to the configured verification/build commands.
The design and plan nodes write:

- `docs/superpowers/specs/YYYY-MM-DD-<slug>-design.md`
- `docs/superpowers/plans/YYYY-MM-DD-<slug>-plan.md`

Both are committed. The PR body contains: issue link (`Closes #N`), summary,
approach, paths to the design/plan, the exact test command and its result,
review outcome, and the deviation note.

After the PR is opened, if any decision has `made_without_user_input=True`, a
**PR comment** is posted with only those decisions:

```
## Decisions made without user input

Brainstorming settled these without asking. Each was a judgment call with a defensible default;
none blocked implementation.

| Area | Decision | Rationale | Alternatives considered |
|---|---|---|---|
| ... | ... | ... | ... |
```

Decisions informed by a human answer are omitted: the answer already records the
user's input.

The comment URL is recorded. If the comment fails after retries, the outcome is
`partial`: the PR exists and its URL is reported, but the process exits non-zero
and the issue gets a short note that the decision log is missing.

Label handling: remove `agent:in-progress` and `agent:ready`, add
`agent:review`.

### needs-input path

Posted as a new issue comment, carrying the marker
`<!-- coder-bee:needs-input -->`:

```
## Agent needs input

I stopped before implementation because these questions have no clear best candidate.

### 1. <question>
<context>
Options: ...
Recommendation: none / <if one exists but is not clearly best>

<details>Decisions already made: ...</details>
```

Then add `agent:needs-input` and remove `agent:in-progress` and `agent:ready`.
The worktree and local branch are removed; no remote branch or PR exists.

To continue, answer in a new comment on the issue and add the `ready` label. On
the next run the comment is read as human input, the agent does not re-ask
answered questions, and claiming removes `agent:needs-input`. A repeated
needs-input run edits its previous marker comment instead of posting a
duplicate.

## Targets and validation

```sh
coder-bee <target> [--workers N] [--config PATH] [--dry-run]
```

A target is either an issue or a repository; there is no subcommand.

- **Issue:** `https://github.com/<owner>/<repo>/issues/<number>`. Processed
  regardless of labels, so an explicit issue can be retried without touching
  labels.
- **Repository:** `owner/name`, `https://github.com/owner/name`, or
  `git@github.com:owner/name.git`. Normalized to `owner/name` plus a canonical
  HTTPS clone URL.
- Other hosts and malformed URLs exit 2.
- Issue data is fetched with
  `gh issue view <number> --repo <owner/name> --json number,title,body,url,state,labels`.
  Comments are read separately with
  `gh api repos/<owner/name>/issues/<number>/comments --paginate --slurp`;
  `--comments` cannot be combined with `--json`. A closed issue exits 2 with a
  clear message and no label changes.
- Repository mode lists
  `gh issue list --state open --label <ready> --json number,title,url,labels,createdAt`,
  oldest first, then re-fetches each issue before claiming. No ready issues
  exits 0.
- Claiming adds `agent:in-progress`, removes `agent:ready`, `agent:needs-input`,
  `agent:failed`, and `agent:review`, and assigns the authenticated account. A
  claim sidecar records whether the issue came from the ready queue or an
  explicit target. The sidecar is removed on every terminal outcome. Two
  simultaneous runs on one issue are unsupported.

The base checkout is `repo_path` when configured, otherwise a cached clone at
`$XDG_DATA_HOME/coder-bee/workspaces/<owner>__<repo>/repo`. `repo_path` is
expanded (`~` included), must be clean, and its `origin` URL must name the
target repository; a missing or mismatched path exits 2 with an actionable
error. Both checkout kinds are fetched, then the base is resolved from
`origin/<base_branch>` (never from a possibly stale local branch).
`git worktree add` creates `.../<owner>__<repo>/issue-<number>` from that
resolved SHA on a new branch. Non-default base branches therefore work on a
fresh clone.

## Git ownership and rerun semantics

The graph is the only component that writes to git history or GitHub. The agent
gets file tools and an allowlisted command runner; it has no `git`/`gh` command
access.

- After each agent phase the graph stages all changes and commits them
  (`design/plan` after `plan`, `implement` after `implement` and after each fix
  round).
- If the agent nevertheless moved `HEAD` (for example via a build script), the
  graph performs `git reset --soft <expected>` before committing, preserving the
  work but keeping commit granularity deterministic.
- Push is `git push -u origin <branch>` only, never forced. PR creation uses
  `gh pr create`.
- Existing **open PR** for the issue branch: `prepare_worktree` detects it
  before brainstorming and routes directly to `publish`. Do not re-implement, do
  not push, do not open a second PR. Ensure the decisions comment exists
  (idempotency marker `<!-- coder-bee:decisions -->`), remove any registered
  worktree, keep the branch, then end `outcome=pr` with the existing URL.
- No PR, but a local `agent/issue-<n>-*` branch or registered worktree from an
  earlier run: remove the worktree, delete the stale local branch, and recreate
  from the current `origin/<base_branch>`.
- Remote branch **without** a PR: treat as `failed` with an actionable issue
  comment naming the branch. Never delete or overwrite someone else's branch.
- Retry after failure: rerun the target. An explicit issue ignores labels; in
  repository mode the user re-adds `agent:ready`. Claiming removes
  `agent:failed`.
- Needs-input comments carry `<!-- coder-bee:needs-input -->`; a second run
  edits the existing comment instead of posting a duplicate.

## Interruption and cleanup

There are two cases, and `finally` alone only covers one of them.

**Graceful interruption (SIGINT, SIGTERM, Ctrl-C).** The CLI installs handlers,
stops scheduling new issues, and awaits every active worker before cleaning up
and exiting `130` (SIGINT) or `143` (SIGTERM). It deliberately **does not cancel
an in-flight model call or subprocess**: v1 lets the active phase finish, so
Ctrl-C can take as long as that call. Forced cancellation is out of scope.
Cleanup per issue:

- Remove the local worktree (`git worktree remove --force`) and prune.
- Delete the local `agent/issue-<n>-<slug>` branch **only if no open PR
  exists**.
- Remove `agent:in-progress`. If the claim came from the ready queue, re-add
  `agent:ready`.
- If an open PR exists, keep the branch and complete the label transition to
  `agent:review`.
- Never delete a remote branch.

**Hard kill, crash, or power loss.** No handler runs. Recovery happens at the
start of the next invocation through a repo-scoped exclusive `flock`:

- Lock file: `$XDG_DATA_HOME/coder-bee/locks/<owner>__<repo>.lock`, held for the
  whole invocation. A second local invocation on the same repo exits 2.
- Because only one local process can hold the lock, any `agent:in-progress`
  issue found **after** acquiring it is stale. Reconcile every one before
  listing or processing work.
- Claim sidecars at
  `$XDG_DATA_HOME/coder-bee/claims/<owner>__<repo>/<issue>.json` record whether
  the claim came from the ready queue or an explicit issue. Missing sidecar
  means explicit, so a crashed manual run is not silently requeued.
- Reconciliation uses `git worktree list --porcelain` and
  `git branch --list 'agent/issue-<n>-*'`, applies the same cleanup rules as a
  graceful interrupt, and removes the sidecar.
- The OS releases `flock` on process death; no PID or timeout heuristics are
  needed.

Checkpoints are not used for cleanup. They record graph state, not the worktree,
labels, or branches.

## Checkpointer

`graph.py` exports `make_graph(config: RunnableConfig)`, referenced from
`langgraph.json` as a factory. Execution is local and in-process:

- The CLI builds the graph with a SQLite checkpointer at
  `$XDG_DATA_HOME/coder-bee/checkpoints.sqlite`.
- `thread_id = "<owner/name>:<issue-number>"`; repository mode uses one thread
  per issue.
- `langgraph.json` remains the standard LangGraph configuration and enables
  optional local `langgraph dev`/Studio when `langgraph-cli` is installed
  separately; the CLI needs no server, remote API, or deployment.

Checkpointing saves state after each superstep, but coder-bee v1 does not
resume. Reusing a thread with new input starts at the entry node; continuing
unfinished work would require `invoke(None, config)` plus replay-safe nodes.
Cleanup after interruption is handled by `recovery.py`, not by checkpoints: a
checkpoint does not describe the worktree, labels, or branches.

Supporting resume later would require deterministic thread reuse via
`--resume`/`--fresh`, a phase-base SHA recorded per node so an interrupted phase
can reset the worktree before replay, and idempotent claim/publish steps. That
is out of scope for v1.

## Skills by node

Vendored from obra/superpowers at a pinned commit (`skills/SOURCE.md`):

| Node                           | Skills loaded                                                                                       |
| ------------------------------ | --------------------------------------------------------------------------------------------------- |
| `brainstorm` / `design`        | `brainstorming`                                                                                     |
| `plan`                         | `writing-plans`                                                                                     |
| `implement`                    | `executing-plans`, `test-driven-development`                                                        |
| `verify`                       | `verification-before-completion`                                                                    |
| `review`                       | `requesting-code-review`                                                                            |
| fix round                      | `receiving-code-review`                                                                             |
| `prepare_worktree` / `publish` | `using-git-worktrees`, `finishing-a-development-branch` (procedural reference; implemented in code) |

Vendored set: `brainstorming`, `writing-plans`, `executing-plans`,
`test-driven-development`, `verification-before-completion`,
`requesting-code-review`, `receiving-code-review`, `using-git-worktrees`,
`finishing-a-development-branch`, `subagent-driven-development`,
`using-superpowers`, plus each skill's supporting files.

## Configuration

Two optional files, merged:

- **Global:** `$XDG_CONFIG_HOME/coder-bee/config.yml` (default
  `~/.config/coder-bee/config.yml`), overridable with `--global-config` or
  `CODER_BEE_GLOBAL_CONFIG`. Holds agent profiles, the default agent, and
  portable defaults.
- **Repo:** `.coder-bee.yml` at the target repo root, overridable with
  `--config` or `CODER_BEE_CONFIG`. Holds repo-specific overrides.

Neither file is required. With a global `default_agent` and a detectable verify
command, a repo needs no config at all. Precedence: CLI flag → environment →
repo config → global config → built-in default/detection.

Global example:

```yaml
default_agent: go

agents:
  go:
    model: opencode-go:kimi-k3
    review_model: opencode-go:glm-5.3
    instructions: |
      Prefer small, reviewable commits.
  claude:
    model: anthropic:claude-sonnet-4-6

workers: 2
max_review_rounds: 2
allowed_commands: ["uv run", "uv sync", "pytest", "npm test", "make", "ruff", "mypy"]
labels:
  ready: agent:ready
  in_progress: agent:in-progress
  needs_input: agent:needs-input
  review: agent:review
  failed: agent:failed
```

Repo example, all optional:

```yaml
agent: claude              # selects a global profile; default_agent used otherwise
# model: anthropic:claude-sonnet-4-6   # direct override, bypasses the profile's model
base_branch: main
repo_path: null
verify_command: "uv run pytest -q"     # omit to auto-detect
workers: 4
instructions: |
  This repo uses the packages/ layout; run tests from the repo root.
```

| Key                 | Scope                 | Default                         | Meaning                                                                      |
| ------------------- | --------------------- | ------------------------------- | ---------------------------------------------------------------------------- |
| `default_agent`     | global only           | none                            | Agent profile used when the repo selects none.                               |
| `agents`            | global only           | `{}`                            | Named profiles: `model` (required), `review_model`, `instructions`.          |
| `agent`             | repo only             | `default_agent`                 | Selects a global profile. Also `CODER_BEE_AGENT`.                            |
| `model`             | global profile, repo  | none, required after resolution | `<provider>:<model>` for all phases.                                         |
| `review_model`      | global profile, repo  | `model`                         | Reviewer model.                                                              |
| `git_name`          | global, repo          | none                            | Commit author name; repo overrides global.                                   |
| `git_email`         | global, repo          | none                            | Commit author email; repo overrides global. Both identity fields or neither. |
| `base_branch`       | global, repo          | `main`                          | Branch fetched and used as worktree base.                                    |
| `repo_path`         | repo only             | null                            | Existing clean checkout instead of the cached clone.                         |
| `verify_command`    | repo only             | auto-detected                   | Full test command run by the verify node. Cannot be global.                  |
| `allowed_commands`  | global, repo          | tool defaults                   | Argv prefixes `run_command` may execute. Replaces, never merges.             |
| `max_review_rounds` | global, repo          | `2`                             | Fix attempts (`1..5`) per phase (verify and review) before `failed`.         |
| `workers`           | global, repo          | `1`                             | Concurrent issues (`1..8`) in repository mode.                               |
| `labels.*`          | global, repo          | agent labels                    | Per-key merge; repo key wins.                                                |
| `instructions`      | global profile + repo | empty                           | Profile instructions then repo instructions, concatenated.                   |

Agent resolution:

1. `CODER_BEE_AGENT`, else `agent` from the repo config, else global
   `default_agent`.
2. The selected profile supplies `model`, `review_model`, and profile
   `instructions`. An unknown profile name exits 2.
3. Repo `model` or `CODER_BEE_MODEL` overrides the profile model, with the
   environment taking precedence. Repo `review_model` overrides the profile
   review model.
4. No profile and no `model` anywhere exits 2; there is no silent provider
   default.

Validation rules:

- Unknown keys are rejected (`extra="forbid"`) in both files, and keys used
  outside their scope are rejected (for example `verify_command` in the global
  file).
- `verify_command` is optional; when omitted, it is auto-detected and the
  resolved command is printed before the run.
- `verify_command`, when set, must match at least one resolved
  `allowed_commands` prefix.
- `workers`, `max_review_rounds`, profile names, and label strings are
  range/format checked.
- Missing labels are created with `gh label create` on the first mutating run.
- The global file is read at startup. The repo file is read from the base-branch
  checkout after cloning; `--config` bypasses that and is read directly.
- `--dry-run` prints the resolved agent profile, model, verify command and its
  source, worker count, and both config paths.

### Model

`model` is a LangChain `provider:model` string passed to `create_deep_agent` and
the reviewer. It can come from the selected agent profile, a repo override, or
`CODER_BEE_MODEL`:

```yaml
model: anthropic:claude-sonnet-4-6        # requires langchain-anthropic + ANTHROPIC_API_KEY
review_model: openai:<current-model-id>   # requires langchain-openai + OPENAI_API_KEY
```

Other forms: `google_genai:<model-id>` (`GOOGLE_API_KEY`), `ollama:<model-id>`
(local Ollama, no key), `groq:<model-id>`, `bedrock:<model-id>` (AWS
credentials). The provider's integration package must be installed. The model
must support tool calling and structured output; without those, the brainstorm
and review schemas cannot be produced.

There is no built-in default because a silent provider choice would hide cost
and data-flow decisions. A profile supplies the default through `default_agent`;
`CODER_BEE_MODEL` overrides the resolved model, and `review_model` defaults to
it.

#### OpenCode Go

OpenCode Go is not a LangChain provider package, so coder-bee adds a built-in
alias:

```yaml
model: opencode-go:kimi-k3
review_model: opencode-go:glm-5.3
```

`opencode-go/<model-id>` (the OpenCode form) is accepted too. The adapter builds
an OpenAI-compatible client:

- base URL: `https://opencode.ai/inference/go/v1`
- key: `OPENCODE_API_KEY` from the OpenCode Console
- headers: `User-Agent: coder-bee/<version>` and
  `x-opencode-session: <thread_id>`

The session header is required: Go rejects text-model requests that do not send
one, and it is what lets Go route prompt caching. coder-bee uses the issue's
thread id, so it is stable per issue.

Go allowance is shared across models and counts every request this tool makes,
including review rounds. Region and privacy settings apply per model; some
models are restricted. The chosen model must still support tool calling and
structured output.

To find model IDs:

```sh
curl -s https://opencode.ai/inference/go/v1/models \
  -H "Authorization: Bearer $OPENCODE_API_KEY" | jq -r '.data[].id'

# or, with OpenCode installed
opencode models | grep '^opencode-go/'
```

The [Go console](https://opencode.ai/console/go#models) also lists each model
with its API path and package.

### verify_command

`verify_command` is repo-scope only: it cannot be set in the global file because
it is inherently repo-specific. It is optional; repos without `.coder-bee.yml`
still run via auto-detection or `--config`.

The command defines "done". It runs from the worktree root after implementation
and after each fix round; exit `0` passes, anything else feeds the fix loop. It
is split with `shlex` and executed **without a shell**, so it must be one
command, not a pipeline or `&&` chain:

```yaml
verify_command: "uv run pytest -q"
allowed_commands: ["uv run"]
```

Common choices: `pytest -q`, `uv run pytest -q`, `npm test -- --run`,
`pnpm test -- --run`, `cargo test --quiet`, `go test ./...`, `make test`. For
multiple steps, commit a script and call it:

```yaml
verify_command: "./scripts/verify.sh"
allowed_commands: ["./scripts/verify.sh"]
```

It must be non-interactive and independent of credentials or network services
the agent cannot reach; otherwise the run loops on a failure it can never fix.
Output tail and exit code are recorded in the PR body or failure comment.

When `verify_command` is omitted, detection runs against the resolved base
commit, not a stale working tree. `.coder-bee.yml` is read from that commit with
`git show <base>:.coder-bee.yml`, and the detection inputs are materialized from
the same commit:

| Signal                                   | Candidate                                  |
| ---------------------------------------- | ------------------------------------------ |
| `uv.lock` + `pyproject.toml` with pytest | `uv run pytest -q`                         |
| `pytest.ini` / `tox.ini` / `conftest.py` | `pytest -q`                                |
| `package.json` with a `test` script      | `npm test` (used as-is; must be non-watch) |
| `Cargo.toml`                             | `cargo test --quiet`                       |
| `go.mod`                                 | `go test ./...`                            |
| `Makefile` with a `test` target          | `make test`                                |

Exactly one candidate is required. Zero or multiple candidates exit 2 and list
what was found, so the user adds `verify_command` rather than the tool guessing
wrong. The resolved command and where it came from (config, detection, or
script) are printed before the run and included in the PR body.
`allowed_commands` always gains the resolved command's prefix.

#### TDD is not the verification gate

The implementer already uses `test-driven-development`: write the failing test,
run it, implement, run it again. That is how tests get written and how per-task
progress is checked. It is not how the run decides whether the branch is done.

The `verify` node is separate and graph-owned. It runs the resolved
`verify_command`, captures the exit code and output tail, and that result alone
routes to review or the fix loop. The agent never supplies the pass/fail claim
for the final gate, and cannot substitute a narrower test it chose.
`verification-before-completion` requires the full command to be run with fresh
evidence; a model-selected subset does not satisfy that.

This split is deliberate: TDD supplies the tests, detection or configuration
supplies the command, and the graph supplies the verdict. Letting the model both
choose and judge the gate would make the outcome non-reproducible and easy to
game.

Overrides:

| Setting       | Flag              | Environment               |
| ------------- | ----------------- | ------------------------- |
| workers       | `--workers`       | `CODER_BEE_WORKERS`       |
| agent         | —                 | `CODER_BEE_AGENT`         |
| model         | —                 | `CODER_BEE_MODEL`         |
| repo config   | `--config`        | `CODER_BEE_CONFIG`        |
| global config | `--global-config` | `CODER_BEE_GLOBAL_CONFIG` |

## CLI

```sh
coder-bee <target> [--workers N] [--config PATH] [--global-config PATH] [--dry-run]
```

- `<target>` is an issue URL or a repository; there is no `run` subcommand.
- Issue target: validates and processes that issue.
- Repository target: lists open issues with the `ready` label, oldest first, and
  processes them with at most `--workers` concurrent issue runs.
- `--workers` accepts `1..8`; ignored for an issue target.
- `--dry-run` prints what would be processed: the issue number, or the read-only
  `list_ready` result for a repository, plus the resolved repository, agent
  profile, model, base branch, verify command and its source, worker count, and
  both config paths. No labels and no worktree; a read-only cached clone/fetch
  may occur to read the repo config and detect the verify command.
- Real runs also print the resolved verify command and its source before work
  starts.
- Single-issue output: `outcome=pr url=...`, `outcome=needs_input url=...`, or
  `outcome=failed reason=...`.
- Repository output: one line per issue plus a summary
  (`processed=N pr=… needs_input=… failed=…`).
- Exit codes: `0` when every processed issue succeeded, `1` if any failed, `2`
  for invalid input or a repo lock held by another local run, `130`/`143` after
  a handled SIGINT/SIGTERM cleanup.
- Every mutating invocation acquires the repo lock immediately after target
  parsing, before preparing the checkout or resolving config/verify, and holds
  it through cleanup. It then reconciles stale claims before work starts.
  `--dry-run` is read-only and does not acquire the lock or reconcile.

## Security and safety

- No `LocalShellBackend`. The agent gets a `FilesystemBackend` rooted at the
  worktree plus one `run_command` tool that only accepts an argv matching a
  configured prefix, executed without a shell. Any command containing `git`,
  `gh`, `curl`, `wget`, `ssh`, or `scp` as a token is rejected regardless of
  position. The tool runs with `cwd=worktree` and a timeout, and uses a
  sanitized environment: `GH_TOKEN`, `GITHUB_TOKEN`, and `SSH_AUTH_SOCK`
  removed; `GH_CONFIG_DIR` pointed at an empty temp directory;
  `GIT_SSH_COMMAND=/bin/false`; `GIT_TERMINAL_PROMPT=0`.
- Residual risk: an allowed command such as `make` or `npm run test` can execute
  anything the target repo's scripts contain. The target repository is therefore
  trusted code. For untrusted repositories, run the whole app in a container or
  dedicated OS user.
- The agent cannot push, label, or comment: those operations exist only in graph
  nodes that run after the agent returns. A moved `HEAD` is normalized before
  the graph commits.
- Secrets: `.env` is gitignored; README lists only provider keys and `GH_TOKEN`
  if `gh` is not already authenticated. Model provider keys are available to the
  agent process by necessity.

## Testing

- Unit: config validation and merge precedence (global-only, repo-only, both,
  env overrides, unknown profile), target parsing (issue vs repo, malformed
  URLs), ready-label selection, comment filtering and answer extraction, batch
  concurrency limit and failure isolation, `run_command` allowlist and
  environment sanitization, routing for `BrainstormResult` and `ReviewResult`,
  decision-comment and PR body rendering, label lifecycle, branch/PR collision
  handling.
- Integration: a fake `gh` executable on `PATH` records calls and returns
  fixtures; asserts no PR on `needs_input`, exactly one decisions comment on the
  PR path, correct label lifecycle, stale branch without PR becomes a failed
  run, and reruns do not duplicate comments.
- Agent integration: a stub model returning canned structured output, so routing
  is tested without network.
- Git integration: temporary repo fixture verifies phase commits, soft-reset of
  unexpected agent commits, clean worktree removal on `needs_input`, and no
  force-push path.
- Recovery: SIGINT during an issue removes its worktree/branch, clears
  `agent:in-progress`, and restores `agent:ready` for queued claims; a stale
  `agent:in-progress` left after `SIGKILL` is reconciled on the next run after
  the lock is acquired; a second concurrent invocation exits 2; an existing PR
  during reconciliation transitions labels instead of deleting the branch;
  remote branches are never touched.
- Opt-in end-to-end: `CODER_BEE_E2E_ISSUE_URL` plus `CODER_BEE_E2E_REPO` point
  at a scratch repository; skipped by default.

## How to use (target)

```sh
git clone <this repo> && cd coder-bee
uv sync
cp .env.example .env            # set provider keys, e.g. OPENCODE_API_KEY

# Global default agent; no repo config needed
mkdir -p ~/.config/coder-bee
cat > ~/.config/coder-bee/config.yml <<'YAML'
default_agent: go
agents:
  go:
    model: opencode-go:kimi-k3
YAML

# One issue (labels do not matter)
uv run coder-bee https://github.com/acme/widgets/issues/42

# Every open issue labeled agent:ready, four at a time
uv run coder-bee acme/widgets --workers 4
```

Add `.coder-bee.yml` only when a repo needs an override, a non-detectable test
command, or extra instructions. Expected: `outcome=pr url=...`, or
`outcome=needs_input url=...` when brainstorming genuinely cannot choose. In the
needs-input case, reply in a new comment, add the `ready` label, and run the
same target again. Everything runs in-process; `uv run langgraph dev` is
optional for inspecting the graph in Studio, not part of the normal workflow.

## Left to the builder

- Exact Deep Agents prompt wording for brainstorm/implement/review.
- Batch progress rendering and how per-issue logs are surfaced.
- Detection edge cases: monorepos, package-manager workspaces, and watch-mode
  test scripts.
- Retry/backoff details for transient `gh`/network failures.
