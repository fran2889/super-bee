# super-bee

[![GitHub release](https://img.shields.io/github/v/release/fran2889/super-bee)](https://github.com/fran2889/super-bee/releases)
[![License: GPLv3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![CI](https://img.shields.io/github/actions/workflow/status/fran2889/super-bee/ci.yml?branch=main&label=build)](https://github.com/fran2889/super-bee/actions/workflows/ci.yml)

super-bee turns GitHub issues into reviewed pull requests with a local,
deterministic LangGraph workflow. It accepts either one issue or one repository:

- **Issue target:** process that issue, regardless of its labels.
- **Repository target:** process every open issue carrying the ready label.

Each issue runs the [obra/superpowers](https://github.com/obra/superpowers)
development loop — brainstorm, design, builder check, plan, implement, verify,
review — inside its own git worktree. Every run ends in exactly one terminal
state:

1. a ready-to-review pull request, or
2. an issue comment with genuine open questions and the `agent:needs-input`
   label.

Anything else is a reported failure, never a silently converted PR.

## Requirements

- Python 3.14 and [`uv`](https://docs.astral.sh/uv/)
- Linux or macOS on x86_64 or arm64. Windows is not supported: the repository
  lock in `super_bee.recovery` uses `fcntl`; native support is tracked in
  [#16](https://github.com/fran2889/super-bee/issues/16).
- An authenticated [`gh`](https://cli.github.com/) CLI with the `repo` scope
  (`gh auth login`); super-bee reads that token into memory and never writes it
  to disk, config, logs, or a child-process environment
- A chat model that supports tool calling, plus that provider's API key. The
  review model must also support structured output, either natively or through
  tool calling.

## Install

```sh
git clone <this repo>
cd super-bee
uv sync
cp .env.example .env          # set the provider key you use
```

super-bee loads `.env` from the current directory (or its nearest parent) at
startup without overriding variables already exported in the process.

The console script is `uv run super-bee` (after `uv sync`) or `super-bee` when
the package is installed.

The vendored skill tree at `src/super_bee/skills/` ships inside the wheel. It is
pinned to `22f0b463e7a5e579904dd6211a520321035526f7` and verified by a manifest,
so `uv tool install super-bee` and `pip install super-bee` work without a
checkout. `langgraph.json` is provided for tools that understand the format, but
`langgraph dev` requires installing `langgraph-cli` yourself; it is not a
super-bee dependency or part of the normal workflow.

### Run Without Installing

`uvx` runs the command straight from the GitHub repository, using uv's cache. It
leaves no environment behind and puts nothing on your `PATH`:

```console
$ uvx --from git+https://github.com/fran2889/super-bee super-bee --version
```

The first run clones and builds the package; later runs reuse the cache. Add
`--refresh` to bypass the cache and pick up a newer commit. A uvx run still
needs `gh` authentication, a provider key, and a target issue or repository, and
its locks and logs still live under `$XDG_DATA_HOME/super-bee`.

### Vendored superpowers skills

`src/super_bee/skills/` is a verbatim copy of the `skills/` tree from
[obra/superpowers](https://github.com/obra/superpowers) at commit
`22f0b463e7a5e579904dd6211a520321035526f7`. It is MIT licensed; see
`src/super_bee/skills/LICENSE` and `src/super_bee/skills/SOURCE.md`. The files
ship inside the wheel and are mounted read-only at `/skills/`.

To update the pin:

```bash
uv run python scripts/sync_skills.py --ref <40-character-commit-sha>
```

Review the diff, update the pin in this README, run `make check` and
`make smoke`, and commit the tree, `MANIFEST.json`, `SOURCE.md`, and the README
together. Do not edit the vendored files by hand; super-bee's deviations live in
`prompts.py`.

## Troubleshooting

- **Missing provider key or model error** — set the provider key in `.env` or
  the environment, and check the `agent` and `model` names in the config.
- **`gh` authentication** — run `gh auth login`, then `gh auth status`;
  super-bee needs the `repo` scope.
- **`repository lock already held`** — another super-bee process is using the
  same repository. Wait for it to finish. The lock file under
  `$XDG_DATA_HOME/super-bee/locks` is safe to leave in place.
- **Config rejected** — unknown keys are errors. Compare the file with
  `.super-bee.example.yml` and the precedence rules below.
- **Skills look wrong or a skill is missing** — the installed wheel is
  incomplete or corrupt. Reinstall from a current wheel or run from a checkout.
  Startup reports `invalid MANIFEST.json`, `hash mismatch`, or `missing files`
  when the vendored tree does not match its manifest.

## Configure

Configuration is optional and merged from two YAML files:

| File   | Default                                                                    | Override                                     |
| ------ | -------------------------------------------------------------------------- | -------------------------------------------- |
| Global | `$XDG_CONFIG_HOME/super-bee/config.yml` (`~/.config/super-bee/config.yml`) | `--global-config`, `SUPER_BEE_GLOBAL_CONFIG` |
| Repo   | `<repo>/.super-bee.yml` on the base branch                                 | `--config`, `SUPER_BEE_CONFIG`               |

Precedence is **CLI flag → environment → repo config → global config → built-in
default/detection**. Unknown keys are rejected.

The repo file overlays the global configuration: the agent selection, the
`agents` catalog (per-agent `model`/`review_model`, only the keys it sets), the
run-level `model`/`review_model`, and the shared defaults. `repo_instructions`
is additive: it is appended after the global `instructions`.

If you are updating an older config: rename `default_agent` to `agent`, move
`agents.<name>.instructions` to the top-level `instructions`, and rename the
repo `instructions` to `repo_instructions`. The old keys are rejected with a
message that names the replacement.

### Global example

```yaml
agent: go

agents:
  go:
    model: opencode-go/kimi-k3
    review_model: opencode-go/glm-5.3
  claude:
    model: anthropic:claude-sonnet-4-6

instructions: |
  Prefer small, reviewable commits.

git_name: Fran
git_email: 269826998+fran2889@users.noreply.github.com

workers: 2
max_review_rounds: 2
allowed_commands: ["uv run", "uv sync", "pytest", "npm test", "make", "ruff", "mypy"]
labels:
  ready: agent:ready
  in_progress: agent:in-progress
  needs_input: agent:needs-input
  review: agent:review
  failed: agent:failed
  generated: agent:generated
```

`agent` selects a profile from `agents`; `SUPER_BEE_AGENT` overrides the repo
`agent`, which overrides the global `agent`. `model` resolves as
`SUPER_BEE_MODEL` → repo `model` → the selected profile's `model`.
`review_model` falls back to the profile's value and then to the resolved
`model`. `instructions` is machine-wide guidance; repo guidance goes in
`repo_instructions` and is appended after it.

`workers` resolves as `--workers` → `SUPER_BEE_WORKERS` → repo `workers` →
global `workers` → `1`. Values outside `1..8` are an error.
`max_review_rounds=N` allows N fix attempts for verification failures and N fix
attempts for blocking review findings, independently. It is also the per-task
fix cap inside `implement`.

`git_name` and `git_email` set the identity used for commits in the cached
clone/worktree. Set both or neither; the repo file may override either field.
This matters because cached clones live outside `~/Projects`, so a global
`includeIf` git rule may not apply there.

### Repo override example

Copy `.super-bee.example.yml` to the target repository and edit it:

```yaml
agent: claude
base_branch: main
verify_command: "uv run pytest -q"
allowed_commands: ["uv run", "ruff", "mypy"]
workers: 4
repo_instructions: |
  This repo uses the packages/ layout; run tests from the repository root.
```

A repo may also tweak the catalog for the agent it runs:

```yaml
agent: go
agents:
  go:
    review_model: opencode-go/glm-5.3
```

Only `model` and `review_model` can be overridden per agent; a repo-only agent
must supply a `model`.

`verify_command` is repo-scope only. When it is omitted, super-bee detects it
from the base checkout and requires exactly one candidate:

| Signal                                           | Candidate            |
| ------------------------------------------------ | -------------------- |
| `uv.lock` + a `pyproject.toml` mentioning pytest | `uv run pytest -q`   |
| `pytest.ini`, `tox.ini`, or `conftest.py`        | `pytest -q`          |
| `package.json` with a `test` script              | `npm test`           |
| `Cargo.toml`                                     | `cargo test --quiet` |
| `go.mod`                                         | `go test ./...`      |
| `Makefile` with a `test:` target                 | `make test`          |

Zero or several language candidates is an error; set `verify_command`. A
`Makefile` with a `test:` target declares the repository's gate, so it always
wins over language detection. When detection selects that `make test` and the
same Makefile also has an `install:` target, super-bee runs `make install`
before the gate on each verification phase and then `make test`, so the gate
sees the environment the repository's own install target builds. An explicit
`verify_command` runs exactly as written and gets no setup step, so setting
`verify_command: make test` skips the inferred `make install`. The command is
split with `shlex` and run **without a shell**, so it must be one command, not a
pipeline or `&&` chain.

`.super-bee.yml` is read from the resolved base commit, and detection inspects
that commit's files, not a possibly stale working tree. The resolved verify
command and its source are printed for real runs as well as `--dry-run`.

### Commands

The agent runs commands through a token-prefix allowlist. Commands run without a
shell, and the tokens `git`, `gh`, `curl`, `wget`, `ssh`, and `scp`, plus all
shell syntax, are rejected.

`allowed_commands` resolves in this order:

1. An explicit `allowed_commands` in the repo or global config wins.
2. Otherwise, the detected stack families' curated prefixes replace the built-in
   defaults; several families union their prefixes.
3. A repository with no detected family falls back to the built-in defaults.
4. In every case, the canonical verify command is added as a whole command
   prefix, so the gate the graph must run is never denied and nothing wider (for
   example `mvn deploy` from a `mvn test` gate) is permitted.

Family detection reads repo markers and the verify command's first token:

| Family | Markers                                                             | Prefixes                                                                                                 |
| ------ | ------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| Python | `uv.lock`, `pyproject.toml`, `pytest.ini`, `tox.ini`, `conftest.py` | `uv run`, `pytest`, `python -m pytest`, `ruff`, `mypy`                                                   |
| Node   | `package.json`                                                      | `npm test`, `npm run`, `pnpm test`, `pnpm run`, `yarn test`, `yarn run`                                  |
| Rust   | `Cargo.toml`                                                        | `cargo test`, `cargo clippy`, `cargo fmt`, `cargo build`, `cargo check`                                  |
| Go     | `go.mod`                                                            | `go test`, `go vet`, `go build`                                                                          |
| Make   | `Makefile` with a `test:` target                                    | `make`                                                                                                   |
| JVM    | `gradlew`, `build.gradle`, `build.gradle.kts`, `mvnw`, `pom.xml`    | `./gradlew test`, `./gradlew check`, `./gradlew build`, `./mvnw test`, `./mvnw verify`, `./mvnw package` |

The Node family permits exactly these prefixes: bare `yarn` and `pnpm` are not
allowed, so `yarn publish` and `pnpm publish` cannot match. The built-in
defaults are the mixed list (the Python and Node prefixes above plus `uv sync`,
`cargo test`, `go test`, `make`, and `./scripts/verify.sh`).

`repo_path` is expanded (`~` included) and must be a clean git checkout whose
`origin` points at the target repository. A missing or mismatched path exits 2
with an actionable message.

### Providers

The LangChain integrations for Anthropic, Google Gemini, and OpenAI ship with
super-bee, so a plain `uv sync` installs them. Use these model prefixes:

| Provider      | Prefix                           | Environment         |
| ------------- | -------------------------------- | ------------------- |
| Anthropic     | `anthropic:`                     | `ANTHROPIC_API_KEY` |
| Google Gemini | `google_genai:`                  | `GOOGLE_API_KEY`    |
| OpenAI        | `openai:`                        | `OPENAI_API_KEY`    |
| OpenCode Go   | `opencode-go/` or `opencode-go:` | `OPENCODE_API_KEY`  |

`google_genai:` is required for Gemini; `google:` and `gemini:` are not Gemini
API prefixes.

### OpenCode Go

OpenCode Go is not a native LangChain provider, so super-bee includes an
adapter. Use either spelling:

```yaml
model: opencode-go/kimi-k3
review_model: opencode-go/glm-5.3
# model: opencode-go:kimi-k3
```

Set `OPENCODE_API_KEY` from the [Go console](https://opencode.ai/console/go).
super-bee sends `User-Agent: super-bee/<version>` and a stable
`x-opencode-session: <owner/repo>:<issue-number>` header, which Go requires for
text models and uses for prompt caching. Go allowance is shared across models
and includes review rounds. To list model ids:

```sh
curl -s https://opencode.ai/inference/go/v1/models \
  -H "Authorization: Bearer $OPENCODE_API_KEY" | jq -r '.data[].id'

# or, with OpenCode installed
opencode models | grep '^opencode-go/'
```

## Use

```sh
# One issue; labels do not matter
uv run super-bee https://github.com/acme/widgets/issues/42

# Every open issue labeled agent:ready, four at a time
uv run super-bee acme/widgets --workers 4

# Resolve and print the run without locking, labeling, or creating worktrees
uv run super-bee acme/widgets --dry-run

# Full usage
uv run super-bee --help
```

Repository targets accept `owner/name`, `https://github.com/owner/name`, or
`git@github.com:owner/name.git`; they are normalized to `owner/name`. Other
hosts and malformed targets exit 2. There is no `run` subcommand.

`--workers` only affects repository mode; a single issue always runs its phases
sequentially.

`--dry-run` prints the issue or repository, resolved agent profile, model, base
branch, verify command and its source, worker count, and both config paths. For
a repository target it also lists the ready issues it would process. It may
perform a read-only cached clone/fetch to read the repo config and detect the
verify command, but it never locks, reconciles claims, writes labels, or creates
worktrees.

## Labels and the needs-input loop

| Label               | Color     | Description                                                                  |
| ------------------- | --------- | ---------------------------------------------------------------------------- |
| `agent:ready`       | `#0E8A16` | Queued for super-bee repository mode.                                        |
| `agent:in-progress` | `#FBCA04` | Claimed by a super-bee run and assigned to the authenticated account.        |
| `agent:needs-input` | `#D93F0B` | Paused by super-bee until a human answers the open question.                 |
| `agent:review`      | `#1D76DB` | super-bee opened a pull request and is waiting for human review.             |
| `agent:failed`      | `#B60205` | A super-bee run failed and needs attention.                                  |
| `agent:generated`   | `#5319E7` | Applied to pull requests created by super-bee; excluded from style examples. |

Claiming removes `agent:ready`, `agent:needs-input`, and `agent:failed`, and
adds `agent:in-progress`. A successful run ends on `agent:review`; the failure
and needs-input paths remove the in-progress label. Missing labels are created
with these colors and descriptions on the first mutating run; labels that
already exist are updated to match. Styles are keyed by the label names above,
so a renamed label is created in the default gray and is not restyled later.

When brainstorming or the builder check after design finds a question with no
clear best candidate, super-bee posts a comment ending in
`<!-- super-bee:needs-input -->` and adds `agent:needs-input`. To continue:

1. Answer in a new comment on the issue.
2. Re-add `agent:ready` (or target the issue URL explicitly).
3. Run the same target again.

The next run reads the comment as authoritative human input, does not re-ask the
answered question, and edits its previous marker comment instead of posting a
duplicate.

## State and concurrency

Every run logs phase transitions to stdout by default:

```
2026-11-25 08:12:01,123 INFO super-bee issue=317 phase=brainstorm start
2026-11-25 08:14:44,456 INFO super-bee issue=317 phase=brainstorm done
```

The phases are `resolve`, `claim`, `prepare`, `name`, `brainstorm`, `design`,
`design_check`, `plan`, `implement`, `verify`, `review`, `publish`,
`request_input`, and `failed`. No `--verbose` flag is needed; redirect or `tee`
the command to keep a log.

All state is local. Under `$XDG_DATA_HOME/super-bee` (default
`~/.local/share/super-bee`):

| Path                                  | Contents                                                                                                |
| ------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| `workspaces/<owner>__<repo>/repo`     | Cached clone (or the configured `repo_path`) and per-issue worktrees.                                   |
| `claims/<owner>__<repo>/<issue>.json` | The run record: claim source, branch, worktree, and PR URL. It persists after a successful publication. |
| `locks/<owner>__<repo>.lock`          | Repository `flock`; a second local invocation exits 2.                                                  |
| `checkpoints.sqlite`                  | LangGraph checkpoints, one thread per issue.                                                            |

Repository mode lists `agent:ready` issues oldest first and runs at most
`--workers` independent graph invocations. Each issue gets its own worktree,
branch, checkpoint thread, and outcome; the base checkout is shared read-only. A
failure never cancels in-flight work or stops the queue.

Every mutating invocation takes the repository lock before preparing the
checkout or resolving configuration, then reconciles stale `agent:in-progress`
claims and ensures labels. The lock is held for the whole mutating invocation; a
second local process on the same repository exits 2 rather than racing. Claiming
clears `agent:ready`, `agent:needs-input`, `agent:failed`, and `agent:review`.

Rerunning an issue whose open PR already exists is safe: super-bee does not
brainstorm or implement again, does not push, and does not open a second PR. It
reuses the PR, keeps the worktree and branch, and ends `outcome=pr`. The
evidence comments are not regenerated on a normal rerun; a resumed run only
refreshes the comments whose content is still in state. A stale local worktree
or branch with no PR is removed and recreated from the current
`origin/<base_branch>`.

Cleanup removes only worktrees git has registered, deletes a local branch only
when no open PR exists, and never deletes or force-pushes a remote branch. A
failed run or a needs-input stop removes the worktree; after a successful or
partial publication the worktree and branch are kept for PR feedback. The claim
sidecar becomes the run record and persists, with the worktree, branch, and PR
URL, until the issue is closed. There is still no automated PR-feedback loop, so
a rerun with an open PR ends at publication and the kept worktree is for a human
or another agent to continue in.

Ctrl-C and SIGTERM are handled by **not cancelling in-flight work**. super-bee
stops submitting new issues, waits for active model calls and subprocesses to
finish, then runs cleanup and exits `130` or `143`. An interrupt can therefore
take as long as the active model call.

## Exit codes

| Code  | Meaning                                                                                               |
| ----- | ----------------------------------------------------------------------------------------------------- |
| `0`   | Every processed issue succeeded (`pr` or `needs_input`), including an empty ready queue.              |
| `1`   | At least one issue failed or was partial.                                                             |
| `2`   | Invalid input, invalid configuration, an unresolvable verify command, or the repository lock is held. |
| `130` | Handled `SIGINT` (Ctrl-C); active workers were awaited and cleanup ran.                               |
| `143` | Handled `SIGTERM`; active workers were awaited and cleanup ran.                                       |

Single-issue output is `outcome=pr url=...`, `outcome=needs_input url=...`, or
`outcome=failed reason=...`. Repository mode prints one line per issue plus a
summary (`processed=N pr=… needs_input=… failed=… partial=…`).

## How it works

The graph is deterministic; the model only does the open-ended work:

```
resolve -> claim -> prepare
  -> publish (END)                when an open PR already exists
  -> name -> brainstorm
       -> request_input (END)     when a question has no clear best candidate
       -> design -> design_check
            -> request_input (END)  when the builder check has a "theirs" question
            -> plan -> implement -> verify
                 -> review -> publish (END)
                 -> implement          while verify or review fix rounds remain
                 -> failed (END)       when tests or review findings exhaust them
```

The design agent follows `brainstorming` and writes
`docs/superpowers/specs/YYYY-MM-DD-<slug>-design.md`; the plan agent follows
`writing-plans` and writes `docs/superpowers/plans/YYYY-MM-DD-<slug>-plan.md`.
The graph checks each file exists and is non-empty (one retry, then fail) and
commits only that path. After the design, `design_check` runs the
`brainstorming` builder check from a fresh context: questions the document
already answers and calls a sensible builder can settle are appended to the
design as an addendum and committed, while a question a human must decide stops
through the needs-input path. That stop removes the worktree, so the next run
starts the design again.

Neither document is cited in the PR body; the agent reads them only as context.
`implement` is a subagent-driven controller. It cannot edit the worktree; it
dispatches one `task-implementer` per plan task, then one `task-reviewer` for
that task, and records the result in a structured `ImplementationReport`. The
controller and implementers use `model`; the task and final reviewers use
`review_model`. The controller can read the worktree, write only its `/ledger/`
mount outside the worktree, and read a working-tree diff through a dedicated
tool. The `task-implementer` gets a filesystem backend rooted at the worktree
plus one allowlisted command tool; neither subagent has `git` or `gh` access.
The graph validates the report before committing: every task needs a title and a
status, every `done` task needs command evidence with an integer return code,
and a `blocked` task fails the phase. A blocking review finding or a failing
verification run re-enters `implement` in fix mode: one fresh implementer gets
the findings or the failing command and output tail, plus the prior report,
following `receiving-code-review` to verify each finding, push back with a
technical reason when it is wrong, and write or update a failing test before
each fix. Completed tasks are not redone. The vendored `/skills/` route is
mounted read-only with a Deep Agents filesystem permission, so no agent phase
can edit it. All git history and GitHub writes belong to the graph.

`verify` runs the resolved canonical command. If the command leaves the tracked
tree dirty, the graph commits those changes and re-runs once on the settled
tree; a second change fails the run. A green run records `verified_head`, the
HEAD the suite passed on, and `publish` refuses to push unless HEAD is still
that commit, so a tree that changed after verification never ships.

The reviewer returns a verdict, findings, and `declined_to_judge` lines for
behavior it set aside as outside the design or plan; a human decides each line.
The spec is a vision document: its silence is not permission, and such findings
are graded by their effect on a reasonable user.

**Deviations from superpowers:**

- Vendored skill files are byte-identical to the pinned upstream commit; every
  deviation below is applied by `prompts.py`, not by editing the skill files.
- `brainstorming` normally gates implementation on human approval of the design.
  super-bee defers that approval to pull-request review, so the reviewer
  approves the design, plan, and code together.
- The builder check's "theirs" pile stops the run through the needs-input path
  instead of an inline conversation; that stop removes the worktree.
- The reviewer's declined-to-judge lines are surfaced to the PR reviewer instead
  of being ruled on by the executor.
- The per-task fix cap is `max_review_rounds`, not
  `subagent-driven-development`'s fixed five. Each round dispatches a fresh
  implementer with the prior report, because Deep Agents' `task` tool has no
  child-session resume.
- `finishing-a-development-branch`'s final suite run is represented by
  `verified_head`, not a literal second run.

Every judgment call made without the user is recorded on the pull request in
three comments. A verification comment states the canonical command and any
per-task command evidence. A review comment carries the verdict, summary,
non-blocking findings, deferred minors, unfinished work, and the reviewer's
declined-to-judge lines. A decisions comment gives each decision a short section
with its context, the decision and its reason, and the alternatives considered;
five or more decisions collapse behind `<details>`. The branch is only ever
pushed with `git push -u origin <branch>`; super-bee never force-pushes or
deletes a remote branch.

The branch name, pull request title, and body are written by the agents, which
read the repository's `AGENTS.md`, `CONTRIBUTING.md`, and pull request template.
super-bee validates no style rule. super-bee's own pull requests carry
`agent:generated` and are excluded from the style examples the publication agent
can read.

Repo execution is local and in-process; no server, remote queue, or deployment
is involved. `langgraph.json` points at `src/super_bee/graph.py:make_graph`;
inspecting the graph with `langgraph dev` requires installing `langgraph-cli`
separately and is not part of the normal workflow. super-bee v1 checkpoints
every superstep yet does not resume; rerun the target to recover.

## Safety

The target repository is trusted code. An allowed command such as `make` can run
whatever the repository's scripts contain. Commands run with a sanitized
environment (`GH_TOKEN`, `GITHUB_TOKEN`, and `SSH_AUTH_SOCK` removed,
`GH_CONFIG_DIR` pointed at an empty directory, `GIT_SSH_COMMAND=/bin/false`,
`GIT_TERMINAL_PROMPT=0`) and a timeout. For untrusted repositories, run the
whole app in a container or as a dedicated OS user.

## Development

```sh
make install                        # uv sync --all-extras --locked
make hooks                          # install the pre-commit hooks
make check                          # fast checks
make check-full                     # full local CI gate
```

`make hooks` installs three pre-commit hooks: `pre-commit` runs ruff,
docformatter, and ruff formatting on staged Python files, `commit-msg` runs
gitlint, and `pre-push` runs `make type-check test check-docs docstring-check`.
pre-commit refuses to install while `core.hooksPath` is set; clear an old value
first with `git config --local --unset-all core.hooksPath`.

Every Python-backed target runs in the checkout's uv environment, so plain
`make` needs no activation. The suite runs under pytest-xdist by default; use
`make test PYTEST_ARGS=` for a serial run.

Tests never reach the network: `gh`, git remotes, and model calls are injected
or monkeypatched. The `Makefile` lists every target, and `make help` prints
them.

## Releases

release-please turns Conventional Commit pull request titles into a draft
release and version bump. The release workflow builds the sdist and wheel,
checks them with Twine, and attaches both to the release. The CI build job
smoke-tests the wheel before a change merges. Publishing to PyPI is a manual
workflow run against a published tag, using trusted publishing through the
protected `pypi` environment; see
[docs/PYPI_PUBLISHING.md](docs/PYPI_PUBLISHING.md) for the runbook.

## Licence

GPL-3.0-only. See [LICENSE](LICENSE). The vendored skills under
`src/super_bee/skills/` are MIT licensed; see
[src/super_bee/skills/LICENSE](src/super_bee/skills/LICENSE) and
[src/super_bee/skills/SOURCE.md](src/super_bee/skills/SOURCE.md).
