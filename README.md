# coder-bee

coder-bee turns GitHub issues into reviewed pull requests with a local,
deterministic LangGraph workflow. It accepts either one issue or one repository:

- **Issue target:** process that issue, regardless of its labels.
- **Repository target:** process every open issue carrying the ready label.

Each issue runs the [obra/superpowers](https://github.com/obra/superpowers)
development loop — brainstorm, design, plan, implement, verify, review — inside
its own git worktree. Every run ends in exactly one terminal state:

1. a ready-to-review pull request, or
2. an issue comment with genuine open questions and the `agent:needs-input`
   label.

Anything else is a reported failure, never a silently converted PR.

## Requirements

- Python 3.12 and [`uv`](https://docs.astral.sh/uv/)
- An authenticated [`gh`](https://cli.github.com/) CLI with the `repo` scope
  (`gh auth login`); coder-bee never stores a token itself
- A chat model that supports tool calling, plus that provider's API key. The
  review model must also support structured output, either natively or through
  tool calling.

## Install

```sh
git clone <this repo>
cd coder-bee
uv sync
cp .env.example .env          # set the provider key you use
```

coder-bee loads `.env` from the current directory (or its nearest parent) at
startup without overriding variables already exported in the process.

The console script is `uv run coder-bee` (after `uv sync`) or `coder-bee` when
the package is installed.

The vendored `skills/` directory is used from this checkout; it is not included
in the built wheel. Run coder-bee from a checkout, or install from a source tree
that includes `skills/`. `langgraph.json` is provided for tools that understand
the format, but `langgraph dev` requires installing `langgraph-cli` yourself;
it is not a coder-bee dependency or part of the normal workflow.

## Configure

Configuration is optional and merged from two YAML files:

| File | Default | Override |
| --- | --- | --- |
| Global | `$XDG_CONFIG_HOME/coder-bee/config.yml` (`~/.config/coder-bee/config.yml`) | `--global-config`, `CODER_BEE_GLOBAL_CONFIG` |
| Repo | `<repo>/.coder-bee.yml` on the base branch | `--config`, `CODER_BEE_CONFIG` |

Precedence is **CLI flag → environment → repo config → global config → built-in
default/detection**. Unknown keys are rejected.

### Global example

```yaml
default_agent: go

agents:
  go:
    model: opencode-go/kimi-k3
    review_model: opencode-go/glm-5.3
    instructions: |
      Prefer small, reviewable commits.
  claude:
    model: anthropic:claude-sonnet-4-6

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

`workers` resolves as `--workers` → `CODER_BEE_WORKERS` → repo `workers` →
global `workers` → `1`. Values outside `1..8` are an error.
`max_review_rounds=N` allows N fix attempts for verification failures and N fix
attempts for blocking review findings, independently.

`git_name` and `git_email` set the identity used for commits in the cached
clone/worktree. Set both or neither; the repo file may override either field.
This matters because cached clones live outside `~/Projects`, so a global
`includeIf` git rule may not apply there.

### Repo override example

Copy `.coder-bee.example.yml` to the target repository and edit it:

```yaml
agent: claude
base_branch: main
verify_command: "uv run pytest -q"
allowed_commands: ["uv run", "ruff", "mypy"]
workers: 4
instructions: |
  This repo uses the packages/ layout; run tests from the repository root.
```

`verify_command` is repo-scope only. When it is omitted, coder-bee detects it
from the base checkout and requires exactly one candidate:

| Signal | Candidate |
| --- | --- |
| `uv.lock` + a `pyproject.toml` mentioning pytest | `uv run pytest -q` |
| `pytest.ini`, `tox.ini`, or `conftest.py` | `pytest -q` |
| `package.json` with a `test` script | `npm test` |
| `Cargo.toml` | `cargo test --quiet` |
| `go.mod` | `go test ./...` |
| `Makefile` with a `test:` target | `make test` |

Zero or several candidates is an error; set `verify_command`. The command is
split with `shlex` and run **without a shell**, so it must be one command, not a
pipeline or `&&` chain.

`.coder-bee.yml` is read from the resolved base commit, and detection inspects
that commit's files, not a possibly stale working tree. The resolved verify
command and its source are printed for real runs as well as `--dry-run`.

The resolved verify command is always permitted: if no `allowed_commands`
prefix already covers it, its first argv token is added to the policy and to
the agent's allowlist for that run. Tokens such as `git`, `gh`, `curl`,
`wget`, `ssh`, and `scp`, and all shell syntax, are still rejected.

`repo_path` is expanded (`~` included) and must be a clean git checkout whose
`origin` points at the target repository. A missing or mismatched path exits 2
with an actionable message.

### Providers

The LangChain integrations for Anthropic, Google Gemini, and OpenAI ship with
coder-bee, so a plain `uv sync` installs them. Use these model prefixes:

| Provider | Prefix | Environment |
| --- | --- | --- |
| Anthropic | `anthropic:` | `ANTHROPIC_API_KEY` |
| Google Gemini | `google_genai:` | `GOOGLE_API_KEY` |
| OpenAI | `openai:` | `OPENAI_API_KEY` |
| OpenCode Go | `opencode-go/` or `opencode-go:` | `OPENCODE_API_KEY` |

`google_genai:` is required for Gemini; `google:` and `gemini:` are not Gemini
API prefixes.

### OpenCode Go

OpenCode Go is not a native LangChain provider, so coder-bee includes an
adapter. Use either spelling:

```yaml
model: opencode-go/kimi-k3
review_model: opencode-go/glm-5.3
# model: opencode-go:kimi-k3
```

Set `OPENCODE_API_KEY` from the [Go console](https://opencode.ai/console/go).
coder-bee sends `User-Agent: coder-bee/<version>` and a stable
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
uv run coder-bee https://github.com/acme/widgets/issues/42

# Every open issue labeled agent:ready, four at a time
uv run coder-bee acme/widgets --workers 4

# Resolve and print the run without locking, labeling, or creating worktrees
uv run coder-bee acme/widgets --dry-run

# Full usage
uv run coder-bee --help
```

Repository targets accept `owner/name`, `https://github.com/owner/name`, or
`git@github.com:owner/name.git`; they are normalized to `owner/name`. Other
hosts and malformed targets exit 2. There is no `run` subcommand.

`--workers` only affects repository mode; a single issue always runs its
phases sequentially.

`--dry-run` prints the issue or repository, resolved agent profile, model,
base branch, verify command and its source, worker count, and both config
paths. For a repository target it also lists the ready issues it would process.
It may perform a read-only cached clone/fetch to read the repo config and
detect the verify command, but it never locks, reconciles claims, writes labels,
or creates worktrees.

## Labels and the needs-input loop

| Label | Meaning |
| --- | --- |
| `agent:ready` | Queued for repository mode. |
| `agent:in-progress` | Claimed by a run; the issue is assigned to the authenticated account. |
| `agent:needs-input` | Paused on a genuine question. Removed from the ready queue. |
| `agent:review` | A pull request is open and waiting for human review. |
| `agent:failed` | The run failed and needs attention. |
| `agent:generated` | Applied to pull requests coder-bee creates; excluded from style examples. |

Claiming removes `agent:ready`, `agent:needs-input`, and `agent:failed`, and
adds `agent:in-progress`. A successful run ends on `agent:review`; the failure
and needs-input paths remove the in-progress label. Missing labels are created
with `gh label create` on the first mutating run.

When brainstorming finds a question with no clear best candidate, coder-bee
posts a comment ending in `<!-- coder-bee:needs-input -->` and adds
`agent:needs-input`. To continue:

1. Answer in a new comment on the issue.
2. Re-add `agent:ready` (or target the issue URL explicitly).
3. Run the same target again.

The next run reads the comment as authoritative human input, does not re-ask
the answered question, and edits its previous marker comment instead of posting
a duplicate.

## State and concurrency

Every run logs phase transitions to stdout by default:

```
2026-11-25 08:12:01,123 INFO coder-bee issue=317 phase=brainstorm start
2026-11-25 08:14:44,456 INFO coder-bee issue=317 phase=brainstorm done
```

The phases are `resolve`, `claim`, `prepare`, `name`, `brainstorm`, `design`,
`plan`, `implement`, `verify`, `review`, `publish`, `request_input`, and
`failed`.
No `--verbose` flag is needed; redirect or `tee` the command to keep a log.

All state is local. Under `$XDG_DATA_HOME/coder-bee` (default
`~/.local/share/coder-bee`):

| Path | Contents |
| --- | --- |
| `workspaces/<owner>__<repo>/repo` | Cached clone (or the configured `repo_path`) and per-issue worktrees. |
| `claims/<owner>__<repo>/<issue>.json` | The run record: claim source, branch, worktree, and PR URL. It persists after a successful publication. |
| `locks/<owner>__<repo>.lock` | Repository `flock`; a second local invocation exits 2. |
| `checkpoints.sqlite` | LangGraph checkpoints, one thread per issue. |

Repository mode lists `agent:ready` issues oldest first and runs at most
`--workers` independent graph invocations. Each issue gets its own worktree,
branch, checkpoint thread, and outcome; the base checkout is shared read-only.
A failure never cancels in-flight work or stops the queue.

Every mutating invocation takes the repository lock before preparing the
checkout or resolving configuration, then reconciles stale `agent:in-progress`
claims and ensures labels. The lock is held for the whole mutating invocation;
a second local process on the same repository exits 2 rather than racing.
Claiming clears `agent:ready`, `agent:needs-input`, `agent:failed`, and
`agent:review`.

Rerunning an issue whose open PR already exists is safe: coder-bee does not
brainstorm or implement again, does not push, and does not open a second PR. It
reuses the PR, removes the worktree, keeps the branch, and ends `outcome=pr`.
The evidence comment is not regenerated on this path. A stale local worktree or
branch with no PR is removed and recreated from the current
`origin/<base_branch>`.

Cleanup removes only worktrees git has registered, deletes a local branch only
when no open PR exists, and never deletes or force-pushes a remote branch. After
a successful or partial publication the worktree is removed and the branch is
kept. The claim sidecar becomes the run record and persists, with the branch and
PR URL, until the issue is closed.

Ctrl-C and SIGTERM are handled by **not cancelling in-flight work**. coder-bee
stops submitting new issues, waits for active model calls and subprocesses to
finish, then runs cleanup and exits `130` or `143`. An interrupt can therefore
take as long as the active model call.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Every processed issue succeeded (`pr` or `needs_input`), including an empty ready queue. |
| `1` | At least one issue failed or was partial. |
| `2` | Invalid input, invalid configuration, an unresolvable verify command, or the repository lock is held. |
| `130` | Handled `SIGINT` (Ctrl-C); active workers were awaited and cleanup ran. |
| `143` | Handled `SIGTERM`; active workers were awaited and cleanup ran. |

Single-issue output is `outcome=pr url=...`, `outcome=needs_input url=...`, or
`outcome=failed reason=...`. Repository mode prints one line per issue plus a
summary (`processed=N pr=… needs_input=… failed=… partial=…`).

## How it works

The graph is deterministic; the model only does the open-ended work:

```
resolve -> claim -> prepare_worktree
  -> publish (END)                when an open PR already exists
  -> name -> brainstorm
       -> needs_input (END)       when a question has no clear best candidate
       -> design -> plan -> implement -> verify
            -> review -> publish (END)
            -> implement          while that phase's fix rounds remain
            -> failed (END)       when tests or review findings exhaust them
```

The design and plan are committed as
`docs/superpowers/specs/YYYY-MM-DD-<slug>-design.md` and
`docs/superpowers/plans/YYYY-MM-DD-<slug>-plan.md`. Neither document is cited in
the PR body; the agent reads them only as context.
The implementer gets a filesystem backend rooted at the worktree plus one
allowlisted command tool; it has no `git` or `gh` access. The vendored
`/skills/` route is mounted read-only with a Deep Agents filesystem permission,
so no agent phase can edit it. All git history and GitHub writes belong to the
graph.

**Deviation from superpowers:** `brainstorming` normally gates implementation on
human approval of the design. coder-bee replaces that gate with deferred
approval at pull-request review, so the reviewer approves the design, plan, and
code together. The only early stop is the needs-input path above.

Every judgment call made without the user is recorded and listed in a PR
comment; the same PR comment lists non-blocking review findings and verification
evidence. The branch is only ever pushed with `git push -u origin <branch>`;
coder-bee never force-pushes or deletes a remote branch.

The branch name, pull request title, and body are written by the agents, which
read the repository's `AGENTS.md`, `CONTRIBUTING.md`, and pull request template.
coder-bee validates no style rule. coder-bee's own pull requests carry
`agent:generated` and are excluded from the style examples the publication agent
can read.

Repo execution is local and in-process; no server, remote queue, or deployment
is involved. `langgraph.json` points at `src/coder_bee/graph.py:make_graph`;
inspecting the graph with `langgraph dev` requires installing `langgraph-cli`
separately and is not part of the normal workflow. coder-bee v1 checkpoints
every superstep yet does not resume; rerun the target to recover.

## Safety

The target repository is trusted code. An allowed command such as `make` can
run whatever the repository's scripts contain. Commands run with a sanitized
environment (`GH_TOKEN`, `GITHUB_TOKEN`, and `SSH_AUTH_SOCK` removed,
`GH_CONFIG_DIR` pointed at an empty directory, `GIT_SSH_COMMAND=/bin/false`,
`GIT_TERMINAL_PROMPT=0`) and a timeout. For untrusted repositories, run the
whole app in a container or as a dedicated OS user.

## Development

```sh
uv run pytest -v
```

Tests never reach the network: `gh`, git remotes, and model calls are injected
or monkeypatched.
