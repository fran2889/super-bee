# Superpowers skill vendoring — design

Status: draft for approval.

## Intent

super-bee runs the obra/superpowers loop unattended, so the skill files are
runtime dependencies, not documentation. They must be present in an installed
wheel, identical to a known upstream commit, and impossible to drift by
accident. The current arrangement already copies them into the repository, but
the copy is not actually pinned and there are two possible locations for them.
That is not production quality.

This design makes the vendored tree the single, verified source of truth. It
covers both concerns that prompted the work: publishing a wheel that contains
working skills, and keeping the integration stable across upstream updates.

## Goals

- One packaged copy under `src/super_bee/skills/`, present in every wheel and
  absent from the repository root.
- A sync command that fetches upstream, checks out an exact commit, verifies
  `HEAD`, and fails rather than producing a different tree.
- An offline integrity check that proves the committed tree matches its recorded
  upstream commit without network access.
- One `skills_dir()` resolver used by both the CLI and the `langgraph.json`
  entrypoint.
- Every skill reference inside the mounted tree resolves inside that tree.
- A deliberate upgrade procedure: change the ref, review the diff, run the
  tests, commit.
- Vendored skill files remain byte-identical to upstream. All super-bee
  adaptations stay in prompts and are documented.

## Non-goals

- Automatically tracking upstream, or running a scheduled sync.
- Editing or forking the skill content.
- Fetching skills at install time or at runtime.
- Supporting a zipped installation. A normal wheel is unpacked; that is the
  supported case, as the current task list already notes.
- Changing prompt semantics, graph routing, review behavior, or the documented
  deviations from superpowers.
- A submodule or subtree. They add packaging and CI steps without removing the
  need for a packaged copy.
- Exposing the pinned commit in `super-bee --version`. `SOURCE.md` and the
  manifest are the provenance.

## Anti-goals

- A `SOURCE.md` ref that was written but never verified.
- A checkout that works while an installed wheel silently cannot mount skills.
- A full tree that still contains references to skills that were not vendored.
- A sync that leaves a half-written tree when it fails.
- Hand-edited vendored files. If a skill needs different behavior, the prompt
  says so; the file does not change.

## Current state

At HEAD, more of item 2 from `docs/remaining-tasks.md` is already true than that
document says:

- The wheel already includes the skills through
  `[tool.hatch.build.targets.wheel.force-include]`.
- `cli._skills_dir()` already prefers the packaged path and falls back to the
  checkout.
- The README already says the wheel ships the skills.
- `skills/LICENSE` and `skills/SOURCE.md` are included, and tests enforce the
  MIT notice.

The real gaps are:

- `scripts/sync_skills.py` copies from `~/.agents/skills`. `--ref` is only
  written into `SOURCE.md`; no fetch or verification happens.
- The local installed skills have already drifted from the vendored copy, even
  though upstream `main` is still at the recorded ref. Running sync today would
  label that local content with the upstream ref.
- `graph._skills_dir()` still resolves `parents[2] / "skills"`; it fails from an
  installed package and ignores the packaged copy.
- There are two possible sources of truth: the root `skills/` and the
  force-included wheel copy.
- No test proves the committed tree matches upstream, and no test resolves all
  cross-skill references. `systematic-debugging` and `writing-skills` are named
  by vendored skills but are not vendored.

`docs/remaining-tasks.md` is stale about the wheel, and item 2 is currently
untracked in git. Updating that document is a follow-up, not part of this
change's runtime behavior.

## Approaches considered

### 1. Harden the vendor and vendor the full upstream tree — chosen

Keep committed copies, move them into the package, fetch and verify the exact
ref in the sync script, record a manifest, and use one resolver. Vendor every
skill directory at the pinned commit so no reference points outside the mount.

Tradeoff: the repository carries text copies and owns a sync script. In
exchange, runtime is offline, deterministic, and wheel-safe.

### 2. Harden the vendor with a closure-checked subset

Same pin, manifest, and resolver, but copy only the skills super-bee uses plus
the siblings those skills reference. This keeps the mounted surface smaller.
Tradeoff: every upstream bump needs a closure check, and a new upstream
reference makes sync fail until the allowlist changes. It also leaves a policy
question each time. Rejected because the extra skill directories are small text
files and the full tree removes a class of broken references.

### 3. Submodule or subtree

Real git provenance and an easy upstream diff, but the wheel and sdist still
need generated copies, CI needs submodule checkout, and consumers still need the
packaged files. More moving parts without removing the copy. Rejected.

### 4. Runtime fetch or a package dependency

No vendored tree, but it needs network, breaks offline and deterministic builds,
and upstream is not a pip package. Rejected.

## Design

### Initial pin and scope

The initial pin is `22f0b463e7a5e579904dd6211a520321035526f7`, the ref already
recorded in `SOURCE.md`. It is upstream `main` and the `v7.0.2` tag at the time
of this design, and it already contains all 15 skill directories, including the
four currently missing ones, and the `Option 2` anchor the publish prompt relies
on.

Re-syncing this ref makes the vendored tree complete and verifiable without
changing skill content or runtime behavior. There is no newer upstream commit to
consider now. Moving to a later commit is a separate change with its own diff
and prompt-anchor review; the new sync command makes that a one-line update.

### Layout and resolver

```
src/super_bee/skills/
├── LICENSE                 # upstream MIT notice
├── MANIFEST.json           # verified ref, skill names, per-file SHA-256
├── SOURCE.md               # human-readable provenance and sync command
├── brainstorming/
├── diagnosing-superpowers/
├── ...                     # every upstream skill directory at the ref
└── writing-skills/
```

`src/super_bee/skills.py` owns the runtime path:

- `skills_dir() -> Path` returns
  `Path(importlib.resources.files("super_bee").joinpath("skills"))`.
- `load_manifest(root: Path | None = None) -> Manifest` reads and validates
  `MANIFEST.json`.
- `verify_manifest(root: Path | None = None) -> None` checks the tree against
  the manifest: same relative file set, same SHA-256 for every file, no
  symlinks. It raises a dedicated `SkillIntegrityError` naming the first
  mismatch.

`cli.py` and `graph.py` both import `skills_dir` from this module. Their private
`_skills_dir()` helpers are deleted. `DeepAgentBackend` keeps accepting an
injected `skills_dir` so tests can still use a temporary tree.

`verify_manifest()` is a startup check, not a path-getter side effect. Both
service-construction paths call it once, before creating `DeepAgentBackend`: the
CLI's service builder and `graph._services_from_configurable()`. A corrupt or
incomplete installed wheel therefore fails with `SkillIntegrityError` before an
agent starts, rather than when it first opens a missing skill. Tests that inject
a temporary skills directory into `DeepAgentBackend` bypass the check, as
intended.

`[tool.hatch.build.targets.wheel.force-include]` is removed. Hatch includes
files inside the package directory; the wheel smoke test proves it.

### `scripts/sync_skills.py`

The command becomes:

```sh
uv run python scripts/sync_skills.py --ref <40-character-commit-sha>
```

Behavior:

1. Reject any ref that is not a full 40-character hexadecimal commit SHA. Tags
   and branch names are not accepted, because they can move.
2. Acquire a checkout:
   - default: clone `https://github.com/obra/superpowers` into a temporary
     directory and check out the ref;
   - `--source <git-repository>`: use an existing checkout for tests and offline
     maintainers.
3. Run `git rev-parse HEAD` in the checkout and fail unless it equals the ref
   exactly.
4. `--source` is read from the committed tree at `HEAD`, not from the working
   tree. The command uses `git archive` (or `git ls-tree` plus `git show`) so
   uncommitted or untracked files can never be vendored under a pinned ref. A
   dirty source checkout is rejected with a clear error; the tests cover both a
   modified tracked file and an untracked file.
5. Copy the upstream root `LICENSE` and every directory under `skills/` that
   contains a `SKILL.md`. A directory without `SKILL.md` is an error, not a
   silent skip. Symlinks anywhere in the source tree are an error.
6. Stage the new tree beside the destination, write `MANIFEST.json` and
   `SOURCE.md` there, run the integrity check, and only then replace
   `src/super_bee/skills/`. A failed clone, checkout, copy, or verification
   leaves the previous tree untouched.
7. Remove stale skill directories. A file that existed in an old vendor and is
   absent upstream must not survive.

`SOURCE.md` records:

- upstream URL and the verified commit;
- the license and copyright;
- the canonical generation command,
  `uv run python scripts/sync_skills.py --ref <sha>`;
- the number of skill directories and files;
- a statement that the files are copied, not linked, and must not be edited by
  hand.

`--source` is an acquisition detail, not provenance. Recording a maintainer's
local path would make two runs at the same ref produce different `SOURCE.md`
files, so `SOURCE.md` always records the canonical upstream command and the
verified ref.

`MANIFEST.json` is deterministic JSON with sorted keys:

```json
{
  "upstream": "https://github.com/obra/superpowers",
  "ref": "<40-hex>",
  "skills": ["brainstorming", "..."],
  "files": {
    "brainstorming/SKILL.md": "<sha256>",
    "...": "<sha256>"
  }
}
```

`MANIFEST.json` and `SOURCE.md` are excluded from their own file list. `LICENSE`
is included. The manifest and `SOURCE.md` must agree on the ref; the integrity
check enforces that.

`SOURCE.md` does not include a sync timestamp. A repeated sync at the same ref
should produce a byte-identical tree; the sync commit's date is the timestamp.

### Offline verification and tests

`tests/test_skills.py` becomes the offline contract:

- The manifest parses and `verify_manifest()` passes.
- The manifest's skill list matches the on-disk skill directories exactly.
- The required skills exist (including `systematic-debugging` and
  `writing-skills`), and each has a `SKILL.md` starting with YAML front matter.
- There are no symlinks.
- `SOURCE.md` records the same ref as the manifest, the upstream URL, the
  license, and the sync command.
- Every `/skills/...` path named in `src/super_bee/prompts.py` exists.
- Every `superpowers:<name>` token and `../<name>/` reference in the vendored
  tree resolves to a vendored directory.
- Every relative Markdown link in a `SKILL.md` or in a supporting file named by
  a prompt resolves within the tree.
  `writing-skills/references/anthropic-best-practices.md` is the single explicit
  exception: it is an upstream best-practices document whose links such as
  `FORMS.md` and `reference/finance.md` are illustrative and do not exist
  upstream. The exception is named in the test with a comment, so a new broken
  link anywhere else still fails.
- Prompt anchors that name a specific section still exist. The initial anchor
  list is `finishing-a-development-branch` containing `Option 2`, because the
  publish prompt names that option. An upstream bump that changes it fails the
  test and forces a prompt review.
- A local git fixture exercises sync: matching ref copies, mismatched ref fails,
  missing `SKILL.md` fails, a stale file is removed, a symlink is rejected, a
  dirty source working tree is rejected, and a failed sync leaves the
  destination unchanged.
- Service construction verifies the manifest: removing a file or changing a byte
  from the installed tree raises `SkillIntegrityError` before the agent is
  created.

These tests do not use the network. Fetching upstream is a maintainer action,
not a test action.

### Wheel proof

`make smoke` already builds the wheel and checks that `SOURCE.md` is present. It
is extended to import `super_bee.skills` from the installed wheel, call
`skills_dir()`, assert `LICENSE`, `SOURCE.md`, and `MANIFEST.json` exist, and
call `verify_manifest()` so every packaged file is hashed. This catches a wheel
that installs but omits nested skill files.

### Upgrade procedure

Documented in README:

1. Pick an upstream commit.
2. Run `uv run python scripts/sync_skills.py --ref <sha>`.
3. Review the diff, especially changes to prompt-anchored sections.
4. Run `make check` and `make smoke`.
5. Commit the tree, manifest, and source note together.

No script runs during install, CI, or a normal super-bee run.

### Adaptation boundary

Vendored files stay byte-identical to upstream. The current adaptations remain
in `prompts.py` and are covered by the existing README deviations section:

- no human approval before implementation;
- builder-check "theirs" questions stop through the needs-input path;
- reviewer declined-to-judge lines go to the PR;
- the per-task cap is `max_review_rounds`;
- the final suite run is `verified_head`.

This design does not add or change any of them. It adds tests that keep the
prompt's references to skill paths and named sections honest.

Vendoring the full tree means `using-superpowers` and skills super-bee does not
name are mounted. Current prompts name the skills they want, so the extra
directories are reference material. If a future prompt tells an agent to use
"any applicable skill", that is a deliberate behavior change and needs its own
review.

### License

The project remains GPL-3.0-only. The vendored tree remains MIT, with the
upstream notice in `src/super_bee/skills/LICENSE` and the provenance in
`SOURCE.md`. MIT is compatible with GPLv3, and the notice stays in the wheel.
The README already documents this; the path references are updated after the
move.

## What the human decided

- Harden the vendor rather than use a submodule or runtime fetch.
- Vendor the full upstream skill tree, not a closure-checked subset.
- Keep runtime offline and deterministic.
- Keep upstream files unmodified; adaptations stay in prompts.

## Left to the builder

- Exact function and exception names in `src/super_bee/skills.py`, as long as
  the resolver, manifest, and integrity check exist.
- Whether to stage the new tree with a temporary sibling directory or a backup
  rename; either is acceptable if a failed sync leaves the old tree intact.
- The exact JSON field names beyond `upstream`, `ref`, `skills`, and `files`.
- The precise Markdown-link parser, as long as the reference checks above are
  covered.
- Whether to update the untracked `docs/remaining-tasks.md` in the same PR; if
  it stays untracked, do not commit it by accident.

## Acceptance criteria

- `uv build` produces a wheel containing `super_bee/skills/LICENSE`,
  `SOURCE.md`, `MANIFEST.json`, and every skill file.
- `make smoke` verifies the packaged manifest and resolves `skills_dir()` from
  the installed wheel.
- Both the CLI and `langgraph.json` entrypoint use the same resolver and work
  from an installed wheel.
- The repository has no root `skills/` copy.
- `sync_skills.py --ref <sha>` either reproduces exactly that commit or fails;
  `SOURCE.md` and `MANIFEST.json` match the tree and each other.
- No symlinks exist in the vendored tree.
- Every `/skills/...` prompt path, `superpowers:<name>` token, `../<name>/`
  reference, and relative Markdown link in a `SKILL.md` or prompt-named file
  resolves. The one illustrative upstream reference document is the documented
  exception.
- A corrupt installed tree fails service construction with
  `SkillIntegrityError`.
- Vendored files are byte-identical to upstream at the pinned ref.
- Existing prompt and agent tests pass unchanged, except for paths updated by
  the move.

## Risks

- An upstream bump can change a prompt-anchored section. The anchor test fails;
  the fix is to review and update the prompt, not to relax the test.
- The relative-link check is deliberately scoped to `SKILL.md` and prompt-named
  files. Checking every Markdown file would fail on upstream's illustrative
  best-practices document without saying anything about what the runtime reads.
- Full-tree vendoring adds skills that prompts do not name. The current prompts
  are explicit, but a future "use any applicable skill" instruction would need
  review.
- Hatch's package-data inclusion could change. The wheel smoke test is the
  guard.
- `importlib.resources` returns a filesystem path for a normal unpacked wheel. A
  zipped install is explicitly unsupported.
- The sync script's clone needs network. That is a maintainer-only action; CI
  and runtime stay offline.
- Moving the tree changes test paths and the sync default in one PR. Both are in
  scope and must land together.
