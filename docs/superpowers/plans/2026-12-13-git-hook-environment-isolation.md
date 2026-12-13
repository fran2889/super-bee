# Git Hook Environment Isolation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the repository named by `cwd` authoritative for every git call,
test helper, and child environment, even when super-bee or its tests run under a
git hook that exports repository-redirection variables.

**Architecture:** One helper, `git_env`, in `super_bee.commands` returns a copy
of an environment without git's nine repository-redirection names. `Git._run`,
`prepare_checkout`'s status and clone calls, `sanitized_env`, the test helpers,
and `scripts/sync_skills.py` use it. The implementation and the tests keep
independent copies of the name list.

**Tech Stack:** Python 3.14, pytest, ruff, pyright, uv.

**Spec:**
[`docs/superpowers/specs/2026-12-13-git-hook-environment-isolation-design.md`](../specs/2026-12-13-git-hook-environment-isolation-design.md)

## Global Constraints

- Every Python file under `src/super_bee/`, `tests/`, and `scripts/` keeps the
  SPDX header.
- Ruff: 88 columns, pyflakes, import sorting. Pyright strict. LF line endings.
- Markdown is formatted by mdformat at 80 columns.
- Never edit, reformat, or lint `src/super_bee/skills/`.
- `git_env` reads `os.environ` only when `base` is omitted, never mutates its
  input, and returns a new dict.
- Name comparison is case-insensitive.
- The filtered names are exactly: `GIT_ALTERNATE_OBJECT_DIRECTORIES`,
  `GIT_CEILING_DIRECTORIES`, `GIT_COMMON_DIR`, `GIT_DIR`, `GIT_INDEX_FILE`,
  `GIT_NAMESPACE`, `GIT_OBJECT_DIRECTORY`, `GIT_PREFIX`, `GIT_WORK_TREE`.
- A test must pass with a hook-like environment; it must not depend on the
  developer's environment being clean.
- Commit messages follow Conventional Commits, lowercase, imperative, no
  trailing period, no generated-by footer.

## Review Focus

- A hook exports `GIT_DIR`, `GIT_COMMON_DIR`, `GIT_WORK_TREE`, and `GIT_PREFIX`
  while super-bee operates on a different repository: the named repository must
  win. Pinned by Task 2's real two-repository test.
- A hook inherits `GIT_INDEX_FILE`: a clean repository must stay clean instead
  of reporting every tracked file staged for deletion. Pinned by Task 2's
  foreign-index test.
- Verification or an agent command starts under a hook and runs an arbitrary
  target repository's tests: the child must not see redirections. Pinned by Task
  3's per-name `sanitized_env` test.
- Non-redirection git settings must survive: `GIT_CONFIG_GLOBAL` and the
  sanitized settings still reach the child. Pinned by Task 1's copy test and
  Task 3's retained-settings test.
- A lower-case export such as `git_dir` must be filtered too. Pinned by Task 1's
  case-insensitivity test.

______________________________________________________________________

### Task 1: Add the `git_env` helper

**Files:**

- Modify: `src/super_bee/commands.py`
- Test: `tests/test_commands.py`

**Interfaces:**

- Consumes: `os`, `Mapping` from `collections.abc`.

- Produces: `git_env(base: Mapping[str, str] | None = None) -> dict[str, str]`.

- [x] **Step 1: Write the failing tests**

Add `pytest` and `git_env` to the imports in `tests/test_commands.py`, then
append:

```python
_REPOSITORY_ENV_NAMES = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CEILING_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_NAMESPACE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
    "GIT_WORK_TREE",
)


@pytest.mark.parametrize("name", _REPOSITORY_ENV_NAMES)
def test_git_env_drops_repository_redirections(name):
    env = git_env({name: "inherited", "PATH": "/bin"})
    assert env == {"PATH": "/bin"}


def test_git_env_filters_names_case_insensitively():
    assert git_env({"git_dir": "inherited"}) == {}


def test_git_env_returns_a_copy_and_keeps_unrelated_settings():
    base = {"PATH": "/bin", "GIT_CONFIG_GLOBAL": "/tmp/gitconfig"}
    env = git_env(base)
    assert env == base
    assert env is not base


def test_git_env_reads_the_process_environment(monkeypatch):
    monkeypatch.setenv("GIT_DIR", "/elsewhere/.git")
    assert "GIT_DIR" not in git_env()
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_commands.py -k git_env -v`

Expected: collection fails with `ImportError: cannot import name 'git_env'`.

- [x] **Step 3: Implement the helper**

In `src/super_bee/commands.py`, add `import os`, add `Mapping` to the
`collections.abc` import, and place a private tuple of the nine names and this
public function after the imports:

```python
def git_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return ``base`` without git's repository-redirection variables."""
```

The body returns a new dict from `os.environ` when `base` is `None`, otherwise
from `base`, dropping keys whose upper-case form is in the tuple.

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_commands.py -k git_env -v`

Expected: 12 passed (9 parametrized names plus 3 tests).

- [x] **Step 5: Commit**

```bash
git add src/super_bee/commands.py tests/test_commands.py
git commit -m "fix(commands): strip git repository redirections"
```

### Task 2: Keep the named repository authoritative in `gitops`

**Files:**

- Modify: `src/super_bee/gitops.py:17`, `:94`, `:123`, `:399-409`
- Test: `tests/test_gitops.py`

**Interfaces:**

- Consumes: `git_env` from Task 1.

- Produces: no new public interface; `Git` and `prepare_checkout` keep their
  signatures.

- [x] **Step 1: Write the failing tests**

Append to `tests/test_gitops.py`:

```python
def test_git_ignores_an_inherited_hook_environment(tmp_path, monkeypatch):
    target = make_repo(tmp_path / "target")
    other = make_repo(tmp_path / "other")
    (other / "b.txt").write_text("b")
    git(other, "add", ".")
    git(other, "commit", "-m", "other")
    target_head = git(target, "rev-parse", "HEAD")
    assert target_head != git(other, "rev-parse", "HEAD")

    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_COMMON_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_PREFIX", "")

    assert Git(target, SubprocessRunner()).head() == target_head


def test_git_ignores_an_inherited_index_file(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "repo")

    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "foreign-index"))

    assert Git(repo, SubprocessRunner()).status_porcelain() == ""
```

Add this after `test_prepare_checkout_uses_clean_repo_path_and_fetches`:

```python
def test_prepare_checkout_strips_hook_redirections(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    monkeypatch.setenv("GIT_DIR", "/elsewhere/.git")
    runner = RepoPathRunner("https://github.com/acme/widgets.git")

    prepare_checkout(
        REPO, cache_root=tmp_path / "cache", repo_path=repo, runner=runner
    )

    assert "GIT_DIR" not in runner.calls[0][1]["env"]
```

Extend `test_prepare_checkout_clones_into_cache_root` with
`monkeypatch.setenv("GIT_DIR", "/elsewhere/.git")` and add
`assert "GIT_DIR" not in runner.calls[0][1]["env"]` after its argv assertion.
`gh` shells out to git, so the cache clone needs the same strip.

- [x] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_gitops.py -k "inherited_hook_environment or inherited_index_file or strips_hook_redirections" -v`

Run:
`uv run pytest tests/test_gitops.py::test_prepare_checkout_clones_into_cache_root -v`

Expected: the hook-environment test resolves the other repository's `HEAD`, the
index test reports `D  a.txt`, and both checkout tests raise `KeyError` because
the recorded call has no `env`.

- [x] **Step 3: Implement the environment**

In `src/super_bee/gitops.py`, import `git_env` from `super_bee.commands`, add
`env=git_env()` to the `runner.run(("git", "status", "--porcelain"), ...)` call
in `prepare_checkout`, add `env=git_env()` to the `gh repo clone` call with a
comment that `gh` shells out to git, and add `env=git_env()` to `Git._run`'s
`self.runner.run(...)` call.

- [x] **Step 4: Run the tests to verify they pass**

Run:
`uv run pytest tests/test_gitops.py -k "inherited_hook_environment or inherited_index_file or strips_hook_redirections" -v`

Run:
`uv run pytest tests/test_gitops.py::test_prepare_checkout_clones_into_cache_root -v`

Expected: 3 passed.

- [x] **Step 5: Run the gitops suite**

Run: `uv run pytest tests/test_gitops.py -q`

Expected: all tests pass.

- [x] **Step 6: Commit**

```bash
git add src/super_bee/gitops.py tests/test_gitops.py
git commit -m "fix(gitops): ignore git hook redirections for repository commands"
```

### Task 3: Strip redirections from `sanitized_env`

**Files:**

- Modify: `src/super_bee/tools.py:24`, `:100-106`
- Test: `tests/test_tools.py`

**Interfaces:**

- Consumes: `git_env` from Task 1.

- Produces: no new public interface; `sanitized_env` keeps its signature.

- [x] **Step 1: Write the failing tests**

Append to `tests/test_tools.py`:

```python
_GIT_REDIRECTIONS = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CEILING_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_NAMESPACE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
    "GIT_WORK_TREE",
)


@pytest.mark.parametrize("name", _GIT_REDIRECTIONS)
def test_env_strips_git_repository_redirections(name):
    env = sanitized_env({name: "inherited", "PATH": "/bin"})
    assert name not in env
    assert env["PATH"] == "/bin"


def test_env_keeps_non_redirection_git_settings():
    env = sanitized_env({"GIT_CONFIG_GLOBAL": "/tmp/gitconfig"})
    assert env["GIT_CONFIG_GLOBAL"] == "/tmp/gitconfig"
```

- [x] **Step 2: Run the tests to verify they fail**

Run:
`uv run pytest tests/test_tools.py -k "git_repository_redirections or non_redirection_git_settings" -v`

Expected: 10 failed; each redirection name is still present.

- [x] **Step 3: Implement the strip**

In `src/super_bee/tools.py`, import `git_env` from `super_bee.commands` and
change the first line of `sanitized_env` from building from `base` to building
from `git_env(base)`. Keep the credential filter and the three git/gh settings
unchanged.

- [x] **Step 4: Run the tests to verify they pass**

Run:
`uv run pytest tests/test_tools.py -k "git_repository_redirections or non_redirection_git_settings" -v`

Expected: 10 passed.

- [x] **Step 5: Run the tools suite**

Run: `uv run pytest tests/test_tools.py -q`

Expected: all tests pass.

- [x] **Step 6: Commit**

```bash
git add src/super_bee/tools.py tests/test_tools.py
git commit -m "fix(tools): strip git repository redirections from child environments"
```

### Task 4: Pin hook isolation in the test helpers

**Files:**

- Modify: `tests/test_cli.py:35-57`
- Modify: `tests/test_gitops.py:28-31`, `:205-207`
- Modify: `tests/test_recovery.py:74-77`
- Modify: `tests/test_skills.py:160-177`, `:369-380`
- Test: `tests/test_gitops.py`

**Interfaces:**

- Consumes: `git_env` from Task 1.

- Produces: no public interface. The test helpers keep their signatures.

- [x] **Step 1: Write the failing helper test**

Append to `tests/test_gitops.py`:

```python
def test_git_helper_ignores_an_inherited_hook_environment(tmp_path, monkeypatch):
    target = make_repo(tmp_path / "target")
    other = make_repo(tmp_path / "other")

    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_COMMON_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_PREFIX", "")

    top = git(target, "rev-parse", "--show-toplevel")
    assert Path(top).resolve() == target.resolve()
```

- [x] **Step 2: Run the test to verify it fails**

Run:
`uv run pytest tests/test_gitops.py::test_git_helper_ignores_an_inherited_hook_environment -v`

Expected: FAIL; the helper resolves `other`, not `target`.

- [x] **Step 3: Pass the filtered environment in every test git call**

Import `git_env` from `super_bee.commands` in each test module and add
`env=git_env()` to:

- `tests/test_cli.py`: the `git` helper and the bare `git init` call.
- `tests/test_gitops.py`: the `git` helper and the `git clone` call.
- `tests/test_recovery.py`: the `run_git` helper.
- `tests/test_skills.py`: the `git` helper, the `head` call, and the
  `git cat-file` call.

Do not change any other argument.

- [x] **Step 4: Run the test to verify it passes**

Run:
`uv run pytest tests/test_gitops.py::test_git_helper_ignores_an_inherited_hook_environment -v`

Expected: PASS.

- [x] **Step 5: Run the affected suites**

Run:
`uv run pytest tests/test_cli.py tests/test_gitops.py tests/test_recovery.py tests/test_skills.py -q`

Expected: all tests pass.

- [x] **Step 6: Commit**

```bash
git add tests/test_cli.py tests/test_gitops.py tests/test_recovery.py tests/test_skills.py
git commit -m "test: pin git hook isolation in test helpers"
```

### Task 4a: Cover the sync script after the hook-like gate

**Status:** added during Task 5. The hook-like full-suite run failed 15
`tests/test_skills.py` cases because `scripts/sync_skills.py` inherited the
hook's `GIT_DIR` and read the invoking checkout's `HEAD`.

**Files:**

- Modify: `scripts/sync_skills.py:32-35`
- Test: `tests/test_skills.py`

**Interfaces:**

- Consumes: `git_env` from Task 1.

- Produces: no new public interface; `_run` keeps its signature.

- [x] **Step 1: Write the failing test**

Add `test_sync_ignores_an_inherited_hook_environment`: build an upstream with
`make_upstream`, create and commit a second repository, point `GIT_DIR`,
`GIT_COMMON_DIR`, `GIT_WORK_TREE`, and `GIT_PREFIX` at it, then call
`sync_module.sync_skills(source, dest, sha)` and assert the manifest ref.

- [x] **Step 2: Run it and verify it fails**

Run:
`uv run pytest tests/test_skills.py::test_sync_ignores_an_inherited_hook_environment -v`

Expected: `SkillSyncError: source HEAD ... does not match requested ref ...`.

- [x] **Step 3: Pass the filtered environment**

Import `git_env` in `scripts/sync_skills.py` and add `env=git_env()` to `_run`'s
`subprocess.run`.

- [x] **Step 4: Run the tests**

Run: `uv run pytest tests/test_skills.py -q`

Expected: 54 passed.

- [x] **Step 5: Commit**

```bash
git add scripts/sync_skills.py tests/test_skills.py
git commit -m "fix(skills): ignore git hook redirections in sync script"
```

### Task 5: Run the completion gates

**Files:**

- No planned file changes. This gate added Task 4a and amended the design.

**Interfaces:**

- Consumes: the work from Tasks 1 to 4.

- Produces: verification evidence.

- [x] **Step 1: Run the fast gate**

Run: `make check`

Expected: format, lint, YAML, type check, and the full test suite pass.

- [x] **Step 2: Prove a hook-like environment leaves the checkout unchanged**

Run this from the repository root, only after Tasks 1 to 4a pass:

```bash
before=$(git rev-parse HEAD; git ls-files -s | sha256sum; git config --local --list)
GIT_DIR="$PWD/.git" GIT_COMMON_DIR="$PWD/.git" GIT_WORK_TREE="$PWD" \
  GIT_PREFIX="" uv run pytest -q
after=$(git rev-parse HEAD; git ls-files -s | sha256sum; git config --local --list)
test "$before" = "$after"
```

Expected: the suite passes and the final `test` exits 0, proving `HEAD`, the
index content, and the local config are unchanged. `git ls-files -s` is used
instead of hashing `.git/index` so a harmless stat-cache refresh does not read
as corruption. If the comparison fails, the fix is incomplete: restore the
checkout before continuing. If the suite fails in a call site this plan missed,
fix it with `git_env`, add a regression test, record a ruling, and add the work
to this plan as Task 4a did.

- [x] **Step 3: Run the full gate**

Run: `make check-full`

Expected: the full CI gate passes. If a network-only tool (`check-repo`,
`audit`) is unavailable, record which target did not run and its error instead
of claiming it passed.

- [x] **Step 4: Report**

Record the gate results and any skipped target. Amend the design to include the
Task 4a scope and commit it with the gates. Do not push or open a pull request
until the branch is reviewed.
