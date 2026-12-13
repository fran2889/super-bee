# Repo-conventions publication: design

Date: 2026-11-25 Status: approved

## Intent

coder-bee opens pull requests whose shape is fixed in Python and ignores the
target repository's conventions. PR #351 in `fran2889/flix-monkey` is the
evidence: the title is not a Conventional Commit, the branch is
`agent/issue-317-...` instead of `type/kebab-case-slug`, and the body carries a
design link, a verification dump, a review verdict, and harness commentary that
the repository explicitly forbids.

The direction is B: the publication agent owns the branch name, the title, and
the body, following the installed `finishing-a-development-branch` skill and
whatever guidance the repository itself provides. The harness supplies
primitives (read the repository, push, open a PR, comment, clean up) and checks
only invariants it can actually own.

The target output is the shape flix-monkey already produces by hand (PR #333,
#330, #314): a Conventional Commit title, a `## Summary` with one to three
behavior bullets, `## Notes` only when needed, no Test Plan when no manual check
applies, around 300 to 500 characters. That is a property of that repository,
not something coder-bee should know.

## Principle

**Repository rules are data the agent reads, never rules coder-bee encodes.**

Each repository has its own title format, body budget, template, branch
convention, and prohibited references. coder-bee must not carry flix-monkey's
1000-character cap, its `## Summary` heading, its `type/` prefix, or its ban on
design citations. It provides the agent with read access to the repository and
the forge, plus tools that perform single mechanical operations, and it trusts
the agent and the skill to apply the conventions.

## Goals

- A branch named by the agent from the repository's own guidance.
- A title and body written by the agent, shaped by the repository's template,
  `AGENTS.md`, and `CONTRIBUTING.md`, with the repository's recent merged PRs
  available as read-only examples.
- A publication tool that only opens a pull request. No title regex, no heading
  list, no character cap, no citation ban, no commit type table.
- Harness-owned push, PR creation plumbing, labels, evidence comment, and
  cleanup.
- No raw `git` or `gh` access for any agent.
- A re-run after a published PR reuses that PR without implementing again,
  without depending on the branch name being reproducible.
- The evidence coder-bee produces today preserved in a pull request comment.

## Non-goals

- Enforcing any repository's style in code.
- A deterministic fallback body.
- Commit message conventions. Commits stay as they are today; squash-merge means
  the PR title is what reaches the base branch, and commit messages are a
  separate follow-up.
- Merging, deleting the branch, or removing the worktree from an agent tool.
- Patching or forking the vendored skills.
- Rewriting a PR body after it is opened.
- Backwards compatibility with branches, worktrees, or pull requests created
  before this change.

## Anti-goals

- A Python module that knows flix-monkey's or any other repository's rules.
- Reimplementing `finishing-a-development-branch` as a prompt or a validator.
- A publication failure that silently ships a generic body.
- Relaxing the command sandbox (`git` and `gh` denied, credentials stripped,
  `GIT_SSH_COMMAND=/bin/false`).
- A re-run that opens a second PR for the same issue.

## Constraints

- Skills are vendored read-only at a pinned upstream ref (`skills/SOURCE.md`),
  so the interactive menu in `finishing-a-development-branch` cannot be edited.
- The implementation agent runs through `tools.py`, which denies `git` and `gh`
  tokens and strips `GH_TOKEN`, `GITHUB_TOKEN`, and `SSH_AUTH_SOCK`.
- The naming agent must read the repository at `base_sha`. The cached clone is
  fetched but never checked out, and a `repo_path` checkout can sit on any
  branch, so the base checkout working tree is not a trustworthy source. The
  worktree created from `base_sha` is.
- `publish` currently removes the claim sidecar and worktree, and the CLI
  deletes the checkpoint thread on every invocation. After a successful publish
  nothing local records which branch belongs to the issue, so an agent-chosen
  branch cannot be recovered by convention.
- flix-monkey's body rules live in `AGENTS.md` and `CONTRIBUTING.md`. coder-bee
  does not read, parse, or enforce them; the agent reads them from the worktree.
- Excluding coder-bee's own PRs from the style examples needs a marker on the
  PR. coder-bee uses a dedicated `agent:generated` label, applied when the PR is
  created. `ensure_labels` creates it when the repository lacks it, the same way
  the other labels are created.

## Approaches

**A. Deterministic renderer with a structured compose call.** Code loads the
template and renders validated fields into it. Testable, but it encodes rules
(headings, caps, title shape) that vary per repository, and it reimplements a
skill the project design says to use as installed. Rejected by the corrected
direction.

**B. Agent-owned text, thin tools (chosen).** A naming agent reads the worktree
and returns a branch. A publication agent reads the worktree, the template, and
the repository guidance, then calls `open_pull_request(title, body)`. The
harness does the push and the plumbing, and verifies a PR exists. No style rules
in code.

**C. Deterministic body only.** Rejected for the same reason as A: it would
hardcode a shape and ignore each repository's guidance.

## Design

### 1. Worktree first, detached

The naming agent needs the repository content at `base_sha`, and a stale
checkout is not acceptable. So `prepare` creates the issue worktree first,
detached at `base_sha`, at the existing path
`<worktrees>/issue-<n>-<title-slug>`.

That reorders the graph to
`claim -> prepare -> name -> brainstorm -> design -> plan -> implement -> verify -> review -> publish`.
The worktree is registered with no branch until naming; no second backend, no
separate snapshot, and no read-only base mount.

The worktree path keeps using a slug of the issue title. It is coder-bee's own
directory naming, not a branch convention, and it makes a crashed run findable
by path.

### 2. Naming: the `name` node

- The naming agent reads the detached worktree read-only (write denied) and
  returns structured `NameResult { branch, rationale }`. The prompt gives the
  issue and asks for the branch name the repository's `AGENTS.md` and
  contributing guidance call for.
- The harness checks only git invariants: `git check-ref-format --branch`, not
  the base branch, non-empty, and no existing local or remote branch with that
  name. These are facts about git, not repository style.
- On rejection the node calls the agent again with the rejected name and the
  reason (`AgentBackend.name(ctx, previous: str, reason: str)`), so the retry is
  informed rather than a blind resample.
- After a second failure the fallback is coder-bee's own namespace,
  `agent/issue-<n>-<slug>` (the current behavior), and the node logs that the
  run is in a degraded naming mode. The fallback makes no claim about repository
  convention.
- The node creates the branch at the worktree's HEAD (`git switch -c`) and
  records the branch and worktree in the run record.

No type, slug, or prefix is split out in code. The publication agent sees the
branch and can match the title to it.

### 3. Run record: idempotency without a naming convention

The claim sidecar grows from "why this issue is in progress" to "what this run
owns". It gains `pr_url`, and it is written in more than one phase:

- `claim` creates it with the source and empty branch, worktree, and PR URL. If
  a sidecar already exists, `claim` preserves the branch, worktree, and PR URL
  instead of overwriting them.
- `name` writes the branch and worktree.
- `publish` writes the PR URL and keeps the sidecar instead of removing it.
- Failure and needs-input remove it, as today. Recovery removes it after
  cleaning up a stale in-progress issue.

`prepare` reads the sidecar before doing anything:

- If it has a PR URL and that PR is still open, the run reuses the PR and skips
  straight to `publish`. This is how the existing rerun test keeps passing
  without a deterministic branch name.
- Otherwise it removes any recorded worktree and branch, starts from a clean
  `base_sha`, and leaves the sidecar for `name` to complete. A crashed run
  restarts from scratch, as it does today; the record exists so the leftovers
  can be found and removed.

A published sidecar lingers until the issue is closed. It is small and is the
only local record that ties an agent-chosen branch to its issue.

### 4. Publication: thin tools, no rules

`publish` keeps its place in the graph.

- If a pull request already exists for the branch, reuse it and do not call the
  agent.
- Otherwise, push the branch with `services.git.push`, then run the publication
  agent in the worktree read-only.
- The agent gets two tools:
  - `open_pull_request(title, body)` calls `services.github.create_pr` with the
    branch, base, and the generated label, and returns the URL or the GitHub
    error text. It performs no validation beyond what `gh` itself does.
  - `recent_merged_pull_requests(limit)` returns the titles and bodies of recent
    merged PRs so the agent can see the repository's current style. It
    over-fetches, drops any PR carrying the generated label, and returns the
    first `limit` that remain. Read-only, and a `gh` failure degrades to an
    empty list.
- The generated label is what makes the exclusion work. It is a new key in the
  label set (`agent:generated` by default), applied only to PRs, and created on
  demand by `ensure_labels`.
- The prompt names the installed `finishing-a-development-branch` skill and
  pre-answers its menu: the human partner has already chosen Option 2, tests
  passed in `verify`, the base branch is known, and the environment is detected.
  It overrides the destructive and duplicate steps: do not merge, do not delete
  the branch, do not remove the worktree, do not rerun the full test suite; the
  harness does those after the PR exists.
- After the agent returns, the node verifies `pr_for_branch(branch)` returns a
  URL and fails the publication if it does not, with the agent's final message
  as the error. It does not inspect the title or body.

### 5. Evidence comment

The current body content is not discarded; it moves to one upserted pull request
comment carrying the existing `DECISIONS_MARKER`:

- Verification command, exit code, and the output tail.
- Review verdict, summary, and every minor finding.
- The decisions table already produced by `_decisions_comment`.

Only sections with content are rendered, and the comment is skipped entirely
when every section is empty. That is the reuse path, where state is rebuilt from
the sidecar and has no verification, review, or decisions. A normal publication
always has verification and review, so it always posts. If the comment cannot be
posted, the existing `partial` handling applies.

This is the "consistency with current output" part: the information stays on the
PR, the body follows the repository.

### 6. What does not change

- Commit messages (`feat: implement issue #<n>`, `docs: ...`) stay as they are.
- The verify gate, the review loop, the needs-input flow, and labels.
- `cleanup_issue` once it has a branch name; it now reads that name from the
  sidecar.

### 7. Recovery and cleanup

- `prepare` finds a published run through the sidecar's PR URL, and finds a
  crashed run through its recorded worktree and branch.
- `recovery._branch` uses the sidecar branch, then the registered worktree whose
  path basename starts `issue-<n>-`. The `agent/issue-<n>-` prefix scan is
  removed.
- The degraded fallback `agent/issue-<n>-<slug>` is coder-bee's own namespace,
  not a compatibility shim. It exists only for the case where the naming agent
  fails twice.

### Interfaces that change

- `claims.py`: `ClaimRecord` gains `pr_url`; `ClaimStore` writes and reads it.
- `nodes/claim.py`: preserves an existing record's branch, worktree, and PR URL.
- `gitops.py`: `add_worktree` can create a detached worktree at a SHA;
  `create_branch` creates and switches to a branch in a worktree;
  `branches_with_prefix` is removed if nothing else uses it.
- `schemas.py`: `NameResult { branch, rationale }`.
- `agents.py`: `AgentBackend.name(ctx, previous, reason)` and
  `AgentBackend.publish(ctx, tools)`; the publication agent's worktree mount
  denies writes.
- `prompts.py`: `name_prompt`, `publish_prompt`; both point at the repository's
  own files and the installed skill instead of restating rules.
- `tools.py`: `make_open_pull_request_tool`, `make_recent_pull_requests_tool`.
- `config.py`: `LabelSet` gains `generated: "agent:generated"`; `LabelKey`
  includes it.
- `github.py`: `create_pr` accepts labels;
  `recent_merged_pulls(limit, exclude_labels)`.
- `README.md` and `.coder-bee.example.yml`: document the generated label and its
  PR-only use.
- `graph.py`, `state.py`: `prepare` routes to `name`, and the new state keys.
- `nodes/prepare.py`, `nodes/publish.py`, `nodes/fail.py`,
  `nodes/needs_input.py`, `recovery.py`, and their tests.
- No `conventions.py`, `naming.py`, or `prbody.py`. Nothing parses or enforces
  repository rules.

### Testing

- `claims` and `claim`: the PR URL round-trips; a second claim preserves it;
  removal on failure and needs-input.
- `prepare`: a published sidecar routes to `publish`; a crashed sidecar removes
  the worktree and branch and starts detached; a missing sidecar starts fresh.
- `name`: a valid branch is accepted and created at HEAD; an invalid ref, the
  base branch, and a collision are rejected and retried with the reason; the
  neutral fallback is used after a second failure; the prompt includes the
  repository and issue.
- `open_pull_request`: title, body, branch, base, and the generated label reach
  `GitHub.create_pr`; the URL is returned; a GitHub error is surfaced unchanged;
  a deliberately convention-violating title still passes, which pins the absence
  of validation as intended behavior.
- `recent_merged_pull_requests`: PRs carrying the generated label are dropped;
  over-fetching still returns the requested number of human PRs; a `gh` failure
  degrades to an empty list; the limit is capped.
- Labels: `ensure_labels` creates `agent:generated`; `merged_with` can override
  it; the claim and review paths never apply it to an issue.
- `publish`: an existing PR skips the agent; the branch is pushed before the
  tool is available; a missing PR after the agent fails the node with the
  agent's message; the evidence comment is posted on a normal run, skipped when
  empty, and failure stays `partial`.
- `recovery`: sidecar branch, worktree by path, missing sidecar, removal of the
  prefix scan.
- The write-denying worktree permission is asserted for the publication agent.
- Agent tests use the `AgentBackend` protocol stub; no live model runs.

## Risks

- The agent can ignore the repository guidance. There is no code-level net by
  design; the failure is visible in review and the run does not silently
  substitute a generic body.
- A failed publication still removes the worktree and branch, because
  `fail_issue` keeps its current behavior. Agent-owned publication may fail more
  often; preserving the work on publication failure is a reasonable follow-up,
  not part of this change.
- The naming fallback can violate a repository's branch convention. It is logged
  and visible in the PR, and only triggers after the agent fails twice.
- The exemplar filter depends on the generated label. A PR merged before this
  change has no label and a human can remove it, so an old coder-bee PR could
  still be an example. The tool over-fetches so a labeled PR cannot crowd out
  the human examples.
- The sidecar now outlives a successful run. It is small, but it is state that
  must be understood by recovery and by anyone reading
  `~/.local/share/coder-bee/claims`.
- Prompt size grows with the repository guidance. The agent reads files itself
  rather than coder-bee pasting them, so the prompt stays small.
- The detached-first ordering changes `prepare` and `route_after_prepare`, which
  is the most invasive part of the change after the sidecar.

## Decisions made without user input

These are mine to check while reading:

- The tool and the harness carry no repository rules; only git and forge
  invariants.
- The worktree is created detached before naming, so the naming agent reads
  `base_sha`.
- The claim sidecar becomes the run record, including the PR URL, and survives a
  successful publish so a re-run reuses the PR.
- The naming retry gets the rejected name and reason.
- Evidence moves to a pull request comment with only non-empty sections, and is
  skipped on the reuse path.
- The skill stays installed; its menu is pre-answered and its cleanup steps are
  delegated to the harness.
- Recent merged PRs are available through a read-only tool, and coder-bee PRs
  are excluded by a dedicated `agent:generated` label applied at creation.
- The only fallback is the neutral `agent/issue-<n>-<slug>` name, never a
  generic body.
- Commit messages are out of scope.
- No compatibility shims for the old `agent/issue-<n>-` branch scheme.

## Open for correction

- Nothing blocking. The builder check's structural findings are settled in
  sections 1 to 3; the exemplar mechanism is settled in section 4. The two calls
  most worth a second look are the sidecar's new lifecycle (section 3) and the
  dedicated `agent:generated` label (section 4).
