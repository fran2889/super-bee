# Git hook environment isolation: design

Date: 2026-12-13 Status: approved (2026-12-13)

## Intent

Issue #19. A pre-push hook exports `GIT_DIR`, `GIT_COMMON_DIR`, and
`GIT_WORK_TREE`. super-bee's git calls and its test suite inherit them, so a
test that creates a temporary repository writes into the checkout that invoked
the hook. Passing `-C` or `cwd` does not override an inherited `GIT_DIR`.

Make the path a git call is given authoritative by removing git's
repository-redirection variables from the environment super-bee hands to git, to
the test helpers, and to the child processes it launches.

## Why

This is not a flaky-test bug. The hook environment redirects writes: the
reported run set `core.bare = true`, overwrote `user.name` and `user.email`, and
committed a stray `upstream` commit in the invoking worktree. Every later test
then failed against the corrupted checkout.

The trigger is concrete: `make hooks` installs a `local-gates` pre-push hook
that runs `make type-check test check-docs`; the test helpers in
`tests/test_cli.py`, `tests/test_gitops.py`, `tests/test_recovery.py`, and
`tests/test_skills.py` invoke git with the inherited environment.

## Goals

- `Git._run`, `prepare_checkout`'s status call, and its `gh repo clone` call
  ignore inherited repository redirections.
- The test `git()` helpers and every direct `subprocess.run(["git", ...])` call
  in `tests/` ignore them.
- `sanitized_env` drops them, so the agent's `run_command` and the verification
  command start their own git children cleanly. This is the chosen scope:
  verification runs an arbitrary target repository's test command, whose git
  calls super-bee cannot fix and whose writes would land in the invoking
  checkout.
- Regression tests pin a hook-like environment and an inherited
  `GIT_INDEX_FILE`, and pin every filtered name.
- `scripts/sync_skills.py` uses the helper too. The hook-like full-suite gate
  showed that it otherwise reads the invoking checkout's `HEAD` and fails
  `tests/test_skills.py`, so it is part of the fix even though the issue does
  not name it.

## Non-goals

- Changing verification detection, the command policy, or any GitHub code.
- Mutating `os.environ` for the whole process. The filter applies to child
  environments only.
- Filtering legitimate git settings. `GIT_SSH_COMMAND`, `GIT_TERMINAL_PROMPT`,
  `GIT_CONFIG_GLOBAL`, and author/committer variables stay.
- Filtering `GIT_CONFIG_PARAMETERS`. Git does not honor `core.worktree` or
  `core.bare` from command-line configuration, so the variable is not a
  repository-redirection vector, and other forwarded `-c` settings remain
  useful.
- Windows support; `super_bee.recovery` already excludes it.

## Anti-goals

- A git call that silently targets a repository other than the one named by
  `cwd` or `-C`.
- A test that passes only because the developer's environment happened to be
  clean.
- A second command path, a shell, or a global environment mutation.

## Approaches

1. **One helper applied at each boundary (chosen).** A shared
   `git_env(base=None)` in `src/super_bee/commands.py` returns a copy of the
   environment without the redirection names. `Git._run`, `prepare_checkout`'s
   status and clone calls, `sanitized_env`, and the test helpers all use it.
   Explicit, one source of truth, works with any `CommandRunner`, and testable
   at the helper and at real repositories. A future git call site can still
   forget it; review is the guard.
2. **Strip automatically in `SubprocessRunner.run`.** Rejected: implicit, covers
   production call sites but not the raw `subprocess.run` test helpers, and
   hides why a child's environment differs.
3. **Duplicate the list in gitops, tools, and each test module.** Rejected: four
   lists drift.

## Design

The filtered names mirror `fran2889/git-ferret#113`:

```text
GIT_ALTERNATE_OBJECT_DIRECTORIES
GIT_CEILING_DIRECTORIES
GIT_COMMON_DIR
GIT_DIR
GIT_INDEX_FILE
GIT_NAMESPACE
GIT_OBJECT_DIRECTORY
GIT_PREFIX
GIT_WORK_TREE
```

`commands.py` owns a private tuple of those names and a public
`git_env(base: Mapping[str, str] | None = None) -> dict[str, str]`. It reads
`os.environ` when `base` is omitted, returns a new dict, and compares names
case-insensitively so a lower-case export is filtered too.

- `Git._run` passes `env=git_env()` on every git command, and
  `prepare_checkout`'s initial `git status` and `gh repo clone` do the same.
- `sanitized_env(base)` starts from `git_env(base)`, then removes credentials
  and adds the non-interactive settings as it does today.
- The test helpers import `git_env` and pass `env=git_env()` at call time, so
  `monkeypatch.setenv` still works. Direct git calls in `tests/` do the same.

The test suite defines its own copy of the name list, as the git-ferret fix
does: removing a name from the implementation must fail a test instead of
silently removing that case.

Regression coverage:

- a parametrized test that every name is dropped, for both `git_env` and
  `sanitized_env`;
- a real temporary repository with `GIT_DIR`, `GIT_COMMON_DIR`, `GIT_WORK_TREE`,
  and `GIT_PREFIX` pointing at another repository, proving `Git.head()` resolves
  the named repository;
- a clean repository with a foreign `GIT_INDEX_FILE`, proving
  `status_porcelain()` is empty rather than reporting every file deleted.

## What is left to the builder

- Exact test placement: helper tests beside the other `commands.py` tests, the
  repository tests beside the other `gitops.py` tests, and the environment
  assertion beside the existing `sanitized_env` tests.
- Whether the helper's docstring names the hook trigger or only the contract.
- Running `make check` while iterating and `make check-full` before claiming the
  change is complete.
