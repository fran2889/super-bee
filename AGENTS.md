# AGENTS.md

Agent-specific operating rules for this repository. Read
[CONTRIBUTING.md](./CONTRIBUTING.md) first: it is the primary source for setup,
commands, branch and PR rules, tests, and issue bodies. This file adds the
constraints agents tend to violate or that are easy to miss, plus pointers to
the code that owns each rule.

**super-bee** turns one GitHub issue, or every open issue carrying the ready
label, into a reviewed pull request with a local, deterministic LangGraph
workflow. Each issue runs the superpowers loop in its own git worktree and ends
in exactly one terminal state: a ready-to-review pull request, an issue comment
with genuine open questions and the needs-input label, or a reported failure. A
failure, including a partial publication, is never silently converted into a
pull request.

The graph owns git history and every GitHub write. The model only does the
open-ended work. super-bee pushes a branch only with
`git push -u origin <branch>`, never force-pushes, and never deletes a remote
branch. Local state lives under `$XDG_DATA_HOME/super-bee`.

Stack: Python 3.14, LangGraph, Deep Agents, LangChain, and `ghapi`, with pytest,
ruff, pyright in strict mode, and uv for the locked environment. The vendored
skills under `src/super_bee/skills/` are pinned upstream data, not source to
edit. No Node.js toolchain is part of the build or the test suite.

## Change discipline

- Make the smallest change that satisfies the request. Do not add unrequested
  files, abstractions, or scope. Tests and documentation that the repository
  rules require are part of the request, not unrequested additions.
- Cite paths and line ranges. Do not paste or restate code the reader can open.
- Report the behavior change and the verification. Do not enumerate every edit
  or restate the plan.
- When a rule lives in a config or another document, link to it instead of
  copying it.
- Run the smallest relevant check while iterating; `make check` is the fast
  gate. Before claiming a change is complete or pushing, run `make check-full`
  as the completion gate. If tooling or network is unavailable, state which
  gates you did not run. Read the `Makefile` for the targets and
  [CONTRIBUTING.md](./CONTRIBUTING.md) for the prerequisites.
- Do not claim a change has shipped. release-please cuts a GitHub release only
  when its release PR is merged; PyPI publishing is a separate manual step (see
  Releases).

## Hard constraints

- **Deterministic control flow.** `src/super_bee/graph.py` decides routing, fix
  rounds, and the terminal outcome. Nodes perform one step; agents do the
  open-ended work. Do not move a routing decision into a prompt, a node, or
  prose parsing, and do not add a path that turns a failure, a blocked task, or
  an unanswered question into a pull request.
- **Vendored skills are read-only.** Never edit, reformat, or lint
  `src/super_bee/skills/`. It is a byte-identical copy of the pinned upstream
  commit; every super-bee deviation lives in `src/super_bee/prompts.py`. Update
  the pin with `uv run python scripts/sync_skills.py --ref <sha>` and commit the
  tree, `MANIFEST.json`, `SOURCE.md`, and the README pin together.
- **Git and GitHub writes belong to the graph.** `gitops.py` owns git and
  `github.py` owns GitHub. No agent phase, implementer, or reviewer gets `git`
  or `gh` access, and no subagent may gain it. Keep the single push path:
  `git push -u origin <branch>`, no force, no remote branch deletion. Local
  cleanup removes only registered worktrees and deletes a branch only when no
  open pull request exists.
- **Verification gate.** `verify` records `verified_head`, and `publish` refuses
  to push unless HEAD is still that commit. Do not bypass the check or make
  `publish` tolerant of a tree that changed after verification.
- **Claims, locks, and recovery.** One process may work on a repository at a
  time; the mutating invocation takes the lock before configuration or checkout
  work. Claim sidecars decide whether a dead run may be requeued, and a missing
  sidecar is read as an explicit target that must not be requeued. Do not add a
  second write path or silently requeue explicit work.
- **Secrets and subprocesses.** The GitHub token is read from `gh auth token`
  into memory and is never written to disk, config, logs, or a child-process
  environment. Commands that run in the target repository go through
  `commands.py` and `tools.py`: argv only, no shell, an allowlisted prefix, a
  sanitized environment, and a timeout. The only other subprocess is the
  `gh auth token` call in `github.py`. Never add `shell=True`. The target
  repository is trusted code; sanitization limits credential leakage, it is not
  a sandbox.
- Preserve unrelated working-tree changes in any file you edit.

## Run output and exit codes

- The terminal vocabulary is fixed: `outcome=pr`, `outcome=needs_input`, and
  `outcome=failed`; a partial publication prints `outcome=partial` with its
  reason, and an issue the graph rejects prints `outcome=invalid`. Repository
  mode adds a `processed=... pr=... needs_input=... failed=... partial=...`
  summary, with `invalid=...` appended when an issue was rejected. Do not report
  a failure or partial run as a successful pull request.
- `0` means every processed issue succeeded, including an empty ready queue. `1`
  means at least one issue failed or was partial. `2` is invalid input, invalid
  configuration, an unresolvable verify command, or a held repository lock.
  `130` and `143` are handled `SIGINT` and `SIGTERM` after active work was
  awaited and cleanup ran.
- Evidence comments carry a stable HTML marker (`super-bee:needs-input`,
  `super-bee:verification`, `super-bee:review`, `super-bee:decisions`,
  `super-bee:failed`, `super-bee:partial`). The marker is how a rerun edits its
  previous comment instead of posting a duplicate, and how agent comments are
  excluded from human input. Never remove or repurpose one.

## Superpowers plans

Plans live in [`docs/superpowers/plans/`](docs/superpowers/plans/) and specs in
[`docs/superpowers/specs/`](docs/superpowers/specs/). Plans track work with
`- [ ]` checkboxes. Tick a step only when it is complete: verification steps
once they pass, and artifact steps once the file, commit, branch, or tag exists.
Do not leave finished work unchecked or batch the updates at the end.

## Engineering conventions

- License header: every Python file under `src/super_bee/`, `tests/`, and
  `scripts/` starts with:
  ```python
  # SPDX-FileCopyrightText: 2026 Fran
  # SPDX-License-Identifier: GPL-3.0-only
  ```
  Ruff enforces the header through `CPY001` with an anchored `notice-rgx`.
- Ruff enforces the gate in `pyproject.toml`: 88 columns, pyflakes and syntax
  errors, docstring rules, import sorting, and the SPDX header. The manual
  conventions are in [CONTRIBUTING.md](./CONTRIBUTING.md#code-conventions).
- Keep Pyright strict clean. Add explicit types at boundaries and avoid `Any`
  unless it is genuinely the type. The relaxations in `pyproject.toml` exist for
  the untyped runtime stack, the `GraphState` `TypedDict`, and the test fakes;
  do not widen them to silence your own code.
- Timestamps are timezone-aware. Use `datetime.now(UTC)`, and convert with
  `datetime.fromtimestamp(value, tz=UTC).astimezone()` when displaying local
  wall time.
- Line endings are LF: `.gitattributes` covers every text file, and the Ruff
  formatter covers Python.
- Markdown is formatted by `mdformat` at 80 columns; YAML is linted by
  `yamllint` at 120 columns; TOML is formatted by `taplo`. `CHANGELOG.md` is
  excluded from mdformat, and the vendored skills are excluded from mdformat and
  Ruff. `uv.lock` is generated: change it with uv, not by hand.
- A `Services` instance belongs to exactly one issue: its `git` is scoped to
  that issue's worktree and must not be shared between workers. Keep
  configuration in `ResolvedConfig`; do not reach around either object to add a
  second source of truth.
- Imports are sorted by Ruff (`I`), and `E402` keeps them above module code. In
  `src/super_bee/`, a function-level import is reserved for a deliberate lazy
  import or an import cycle; the lazy `CommandPolicy` import in
  `config._augment_with_verify` is the reference.
- Do not include `Generated by ...` or `Co-Authored-By:` footers in commit
  messages.

### Code ordering

Ruff and Pyright have no member-ordering rule, so the class and member group
order is review guidance, not a gate. The general manual ordering rules
(step-down order, module-level declarations, and positional parameters) live in
[CONTRIBUTING.md](./CONTRIBUTING.md#code-conventions). Apply both the group
order stated here and the manual conventions when adding or moving code, and do
not reorder untouched code to satisfy them.

The field source-order and override rules below stay here because human
contributors are unlikely to reorder existing fields, while agents may.

- Class groups: fields; special methods and the constructor; the remaining
  methods in step-down order.
- Fields keep source order within their group. Do not reorder initialized
  fields.
- An override keeps the base class order.

### Docstrings

- Every public module, class, function, and method has a docstring. Ruff's `D`
  rules and `make docstring-check` (interrogate at 100 percent over
  `src/super_bee/`) enforce it. Private helpers, nested functions, and tests are
  out of scope.
- The summary is one sentence. `make format` reflows docstrings with
  docformatter: summaries and descriptions at 88 columns.
- docformatter 1.7.8 can split a Sphinx inline literal or corrupt a two-sentence
  summary followed by a description, and it accepts the result. Review the diff
  and reword; do not lower the gate.

## Testing

Testing conventions live in [CONTRIBUTING.md](./CONTRIBUTING.md#testing). Agents
must also:

- Do not test what Pyright already enforces, such as annotations, field types,
  or trivial getter and method existence.
- Do not duplicate coverage across tests or layers; each behavior has one test
  that proves it.
- Do not add a test for a trivial accessor only to raise coverage.
- Put a graph routing or terminal-outcome test at the graph layer, not only on
  the node it calls.

## GitHub

### Issue and PR titles and bodies

Follow [CONTRIBUTING.md](./CONTRIBUTING.md#issue-and-pr-titles-and-bodies) for
the title and body rules. The issue and pull request templates in
[`.github/`](.github/) add the per-template shape. Bug reports use an issue
form, which only renders on the web: `gh issue create --template` cannot read
it, so write a body matching the form's fields and pass it with `--body-file`.
The enhancement and PR templates are Markdown; `gh` can start from one with
`--template`, but that flag cannot combine with `--body-file`, so write a filled
copy to a file and pass `--body-file`.

- Do not cite a plan, review, scratch note, or committed design spec as context;
  restate the relevant point in the body.

### CI and required checks

- The `merge-gate` job in `.github/workflows/ci.yml` aggregates the CI jobs. The
  `Protect main` ruleset requires `merge-gate`, `dependency-review`, and CodeQL;
  CodeQL is GitHub-managed. `merge-gate` covers the jobs in `ci.yml`; run
  `make check-full` locally to match them.
- The `Semantic Pull Request` workflow validates a pull request title on
  `opened`, `reopened`, `edited`, and `synchronize`. It uses the action's
  default Conventional Commits types; the title rules are in
  [CONTRIBUTING.md](./CONTRIBUTING.md#pull-request-process).
- CI uses the composite action in `.github/actions/setup`, which installs with
  `uv sync --locked` and the requested extra. Dependabot uses the `uv` ecosystem
  so its pull requests update `uv.lock` as well as `pyproject.toml`.
- The test job runs on Linux; the nightly workflow repeats it on macOS and
  checks external documentation links, and it is not part of the gate. Windows
  is not supported and is not run: the repository lock in `super_bee.recovery`
  uses `fcntl`, tracked in
  [#16](https://github.com/fran2889/super-bee/issues/16).

### Releases

- release-please is the only release path. Do not hand-edit versions, tags, or
  the release manifest; it opens the release pull request, and the release
  workflow builds and checks the artifacts, attaches them to the draft, and
  publishes it. The release flow and the recovery procedure for a failed build
  are in
  [docs/PYPI_PUBLISHING.md](./docs/PYPI_PUBLISHING.md#recovering-a-failed-release-build).
- PyPI publishing is manual and lives in
  `.github/workflows/publish-to-pypi.yml`. Do not add a stored token; it uses
  trusted publishing through the protected `pypi` environment.

## Where to look

- `Makefile`: every local command and what each gate includes.
- `pyproject.toml`: dependencies, extras, ruff, pyright, pytest, coverage, and
  the build backend.
- `src/super_bee/`: the package. `cli.py` is the entry point and run
  orchestration, `graph.py` assembles the workflow, `nodes/` holds one module
  per phase, `agents.py` builds the Deep Agent backend and mounts the skills,
  `prompts.py` carries every deviation from upstream skills, and `schemas.py` is
  the structured contract the graph routes on.
- `src/super_bee/github.py` and `gitops.py`: the only GitHub and git writers.
  `commands.py` and `tools.py`: subprocess execution and the command allowlist.
- `src/super_bee/config.py` and `targets.py`: configuration resolution and
  target parsing. `verify.py`: verify-command detection. `claims.py`,
  `recovery.py`, and `batch.py`: sidecars, locks, stale-claim cleanup, and
  workers.
- `src/super_bee/skills/`: the vendored, verified superpowers tree. `skills.py`
  checks its manifest; `scripts/sync_skills.py` updates the pin and
  `scripts/check_wheel_skills.py` checks the built wheel.
- `tests/`: the suite. `tests/conftest.py` holds the shared GitHub, git, agent,
  and state doubles; `tests/test_gitops.py` and `tests/test_recovery.py` use
  real temporary git repositories.
- `.super-bee.example.yml`: every repo-scope configuration key.
- `.gitlint`: the rules the `commit-msg` hook runs.
- `.pre-commit-config.yaml`: the git hooks `make hooks` installs.
- `.github/`: workflows, the composite setup action, actionlint and zizmor
  configs, issue and pull request templates, and Dependabot configuration.
- [`CONTRIBUTING.md`](CONTRIBUTING.md) and
  [`docs/PYPI_PUBLISHING.md`](docs/PYPI_PUBLISHING.md): contributor and
  publishing guidance.
