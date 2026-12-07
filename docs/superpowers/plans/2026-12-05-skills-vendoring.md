# Verified superpowers skill vendoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship one packaged, manifest-verified copy of the obra/superpowers
skill tree so an installed wheel works offline and a broken or drifted vendor
fails before an agent starts.

**Architecture:** Move the vendored tree into `src/super_bee/skills/`, add a
small `super_bee.skills` module that resolves and verifies it, make
`scripts/sync_skills.py` fetch and verify an exact upstream commit, and have
both service-construction paths verify the tree before checkout. The sync script
is the only network path; runtime stays offline.

**Tech Stack:** Python 3.12, Hatchling, `importlib.resources`, `hashlib`,
`json`, git subprocesses, pytest.

**Spec:** `docs/superpowers/specs/2026-12-05-skills-vendoring-design.md`

## Global Constraints

- Pin `22f0b463e7a5e579904dd6211a520321035526f7` (upstream `main` / `v7.0.2` at
  design time).
- Vendor the full upstream `skills/` tree, not a selected subset.
- Do not edit vendored skill content. All super-bee deviations stay in
  `prompts.py`.
- One source of truth: `src/super_bee/skills/`. No repository-root `skills/`.
- Runtime is offline. Only `scripts/sync_skills.py` may fetch upstream.
- Support a normal unpacked wheel, not a zipped install.
- Keep the project GPL-3.0-only and the vendored tree MIT with its notice.
- No submodule, subtree, runtime fetch, or package dependency on upstream.
- `SOURCE.md` has no timestamp and records the canonical `--ref` command.
- `MANIFEST.json` is deterministic JSON with sorted keys.
- Both the CLI and `graph._services_from_configurable()` use
  `super_bee.skills.skills_dir()` and verify the manifest at startup.

## Review Focus

- A corrupted or incomplete installed wheel must fail with `SkillIntegrityError`
  before an agent starts, not when it first opens a missing skill.
- A dirty `--source` checkout or a ref mismatch must make sync refuse and leave
  the previous tree intact.
- A `superpowers:<name>` or `../<name>/` reference to a skill that was not
  vendored must fail the offline contract test.
- A wheel that contains `SOURCE.md` but omits nested skill files must fail
  `make smoke`.
- Two syncs at the same ref must produce byte-identical `SOURCE.md` and
  `MANIFEST.json`.

______________________________________________________________________

### Task 1: Add the manifest-verified skills module

**Files:**

- Create: `src/super_bee/skills.py`
- Modify: `tests/test_skills.py`

**Interfaces:**

- Consumes: `super_bee.errors.SuperBeeError`

- Produces:

  - `class SkillIntegrityError(SuperBeeError)`
  - `@dataclass(frozen=True) class SkillManifest` with `upstream: str`,
    `ref: str`, `skills: tuple[str, ...]`, `files: dict[str, str]`
  - `def skills_dir() -> Path`
  - `def load_manifest(root: Path | None = None) -> SkillManifest`
  - `def verify_manifest(root: Path | None = None) -> None`

- [ ] **Step 1: Write the failing module tests**

Add to `tests/test_skills.py`:

```python
import hashlib
import json

from super_bee.skills import (
    SkillIntegrityError,
    load_manifest,
    verify_manifest,
)

REF = "a" * 40


def make_manifest_tree(root: Path, ref: str = REF) -> None:
    root.mkdir()
    skill = root / "demo"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: demo\n---\n")
    (root / "LICENSE").write_text("MIT\n")
    files = {
        path.relative_to(root).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in root.rglob("*")
        if path.is_file() and path.name not in {"MANIFEST.json", "SOURCE.md"}
    }
    (root / "SOURCE.md").write_text(f"- Ref: {ref}\n")
    (root / "MANIFEST.json").write_text(
        json.dumps(
            {
                "upstream": "https://github.com/obra/superpowers",
                "ref": ref,
                "skills": ["demo"],
                "files": files,
            }
        )
    )


def test_verify_manifest_accepts_a_matching_tree(tmp_path):
    make_manifest_tree(tmp_path / "skills")

    verify_manifest(tmp_path / "skills")


def test_load_manifest_reads_the_recorded_fields(tmp_path):
    make_manifest_tree(tmp_path / "skills")

    manifest = load_manifest(tmp_path / "skills")

    assert manifest.upstream == "https://github.com/obra/superpowers"
    assert manifest.ref == REF
    assert manifest.skills == ("demo",)
    assert "demo/SKILL.md" in manifest.files


def test_verify_manifest_rejects_a_missing_file(tmp_path):
    make_manifest_tree(tmp_path / "skills")
    (tmp_path / "skills" / "demo" / "SKILL.md").unlink()

    with pytest.raises(SkillIntegrityError, match="missing"):
        verify_manifest(tmp_path / "skills")


def test_verify_manifest_rejects_an_extra_file(tmp_path):
    make_manifest_tree(tmp_path / "skills")
    (tmp_path / "skills" / "demo" / "extra.md").write_text("extra\n")

    with pytest.raises(SkillIntegrityError, match="unexpected"):
        verify_manifest(tmp_path / "skills")


def test_verify_manifest_rejects_a_changed_file(tmp_path):
    make_manifest_tree(tmp_path / "skills")
    (tmp_path / "skills" / "demo" / "SKILL.md").write_text("changed\n")

    with pytest.raises(SkillIntegrityError, match="hash"):
        verify_manifest(tmp_path / "skills")


def test_verify_manifest_rejects_a_symlink(tmp_path):
    make_manifest_tree(tmp_path / "skills")
    (tmp_path / "skills" / "demo" / "link.md").symlink_to(
        tmp_path / "skills" / "LICENSE"
    )

    with pytest.raises(SkillIntegrityError, match="symlink"):
        verify_manifest(tmp_path / "skills")


def test_verify_manifest_rejects_a_source_ref_mismatch(tmp_path):
    make_manifest_tree(tmp_path / "skills")
    (tmp_path / "skills" / "SOURCE.md").write_text(f"- Ref: {'b' * 40}\n")

    with pytest.raises(SkillIntegrityError, match="SOURCE.md"):
        verify_manifest(tmp_path / "skills")


def test_load_manifest_rejects_malformed_json(tmp_path):
    make_manifest_tree(tmp_path / "skills")
    (tmp_path / "skills" / "MANIFEST.json").write_text("{")

    with pytest.raises(SkillIntegrityError, match="MANIFEST.json"):
        load_manifest(tmp_path / "skills")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_skills.py -q` Expected: FAIL with
`ModuleNotFoundError: No module named 'super_bee.skills'`.

- [ ] **Step 3: Implement `src/super_bee/skills.py`**

Use these signatures and rules:

```python
"""Resolve and verify the vendored superpowers skill tree."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from super_bee.errors import SuperBeeError

_METADATA = {"MANIFEST.json", "SOURCE.md"}


class SkillIntegrityError(SuperBeeError):
    """Raised when the vendored skill tree does not match its manifest."""


@dataclass(frozen=True)
class SkillManifest:
    upstream: str
    ref: str
    skills: tuple[str, ...]
    files: dict[str, str]


def skills_dir() -> Path:
    return Path(files("super_bee").joinpath("skills"))


def load_manifest(root: Path | None = None) -> SkillManifest:
    ...


def verify_manifest(root: Path | None = None) -> None:
    ...
```

`load_manifest` must:

- default `root` to `skills_dir()`;
- read `MANIFEST.json` as UTF-8 JSON;
- wrap `OSError`, `ValueError`, `KeyError`, and `TypeError` in
  `SkillIntegrityError` naming `MANIFEST.json`;
- require `upstream` and `ref` to be strings, `ref` to be 40 hexadecimal
  characters, `skills` to be a list of strings, and `files` to be a mapping of
  strings to lowercase SHA-256 hex strings;
- return `SkillManifest` with `skills` as a tuple.

`verify_manifest` must, in this order:

1. default `root` to `skills_dir()`;
2. walk `root.rglob("*")` and raise `SkillIntegrityError` containing `symlink`
   if any path is a symlink;
3. load the manifest;
4. require `SOURCE.md` to contain `- Ref: <manifest.ref>` and raise
   `SkillIntegrityError` naming `SOURCE.md` otherwise;
5. compute the actual relative path set, excluding `MANIFEST.json` and
   `SOURCE.md`, and raise with `unexpected` or `missing` if it differs from
   `manifest.files`;
6. compare `sha256(path.read_bytes()).hexdigest()` for every file and raise with
   `hash` and the relative path on the first mismatch;
7. require the top-level directories under `root` to equal `manifest.skills` and
   raise `SkillIntegrityError` naming the difference otherwise.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_skills.py -q` Expected: PASS for the new module tests;
the existing vendoring tests still pass.

- [ ] **Step 5: Commit**

```bash
git add src/super_bee/skills.py tests/test_skills.py
git commit -m "feat: add verified skills manifest module"
```

______________________________________________________________________

### Task 2: Move the tree into the package and switch both resolvers

**Files:**

- Move: `skills/` → `src/super_bee/skills/`
- Modify: `src/super_bee/cli.py`, `src/super_bee/graph.py`
- Modify: `scripts/sync_skills.py`
- Modify: `pyproject.toml`
- Modify: `tests/test_skills.py`, `tests/test_cli.py`, `tests/test_agents.py`
- Modify: `README.md` (license and source links only)

**Interfaces:**

- Consumes: `super_bee.skills.skills_dir()`

- Produces: the packaged path `src/super_bee/skills/`; no root `skills/`; both
  `build_services` and `_services_from_configurable` pass `skills_dir()` to
  `DeepAgentBackend`.

- [ ] **Step 1: Write the failing resolver test**

Add to `tests/test_skills.py`:

```python
ROOT = Path(__file__).resolve().parents[1]


def test_skills_dir_points_at_the_packaged_tree():
    from super_bee.skills import skills_dir

    assert skills_dir().resolve() == (ROOT / "src" / "super_bee" / "skills").resolve()
    assert (skills_dir() / "SOURCE.md").is_file()
    assert (skills_dir() / "brainstorming" / "SKILL.md").is_file()
```

Change the existing `root = Path("skills")` uses in this file to
`root = ROOT / "src" / "super_bee" / "skills"`.

- [ ] **Step 2: Run the test to verify it fails**

Run:
`pytest tests/test_skills.py::test_skills_dir_points_at_the_packaged_tree -v`
Expected: FAIL because `src/super_bee/skills` does not exist.

- [ ] **Step 3: Move the tree and update the sync default**

```bash
git mv skills src/super_bee/skills
```

In `scripts/sync_skills.py`, change the `--dest` default from `Path("skills")`
to `Path("src/super_bee/skills")`. Leave the existing copy logic in place for
this task; Task 3 replaces it.

- [ ] **Step 4: Switch the CLI and graph to `skills_dir()`**

In `src/super_bee/cli.py`:

- add `from super_bee.skills import skills_dir`;
- delete `_skills_dir()`;
- in `build_services`, capture `skills = skills_dir()` once and pass
  `skills_dir=skills` to `DeepAgentBackend`.

In `src/super_bee/graph.py`:

- add `from super_bee.skills import skills_dir`;

- delete `_skills_dir()`;

- in `_services_from_configurable`, capture `skills = skills_dir()` once and
  pass `skills_dir=skills` to `DeepAgentBackend`.

- [ ] **Step 5: Update the path-dependent tests**

In `tests/test_cli.py`, replace `test_skills_dir_contains_the_vendored_skills`
with:

```python
def test_skills_dir_contains_the_vendored_skills():
    from super_bee.skills import skills_dir

    skills = skills_dir()

    assert (skills / "SOURCE.md").is_file()
    assert (skills / "brainstorming" / "SKILL.md").is_file()
```

In `tests/test_agents.py`, replace:

```python
shutil.copytree(Path("skills"), skills_dir)
```

with:

```python
from super_bee.skills import skills_dir as packaged_skills_dir

source_skills = packaged_skills_dir()
shutil.copytree(source_skills, skills_dir)
```

Keep the local `skills_dir` variable name used by the test; only the source path
changes.

- [ ] **Step 6: Remove the wheel force-include**

Delete the `[tool.hatch.build.targets.wheel.force-include]` block from
`pyproject.toml`. Hatch includes files inside `src/super_bee`. If `make smoke`
later shows the wheel omitted the data tree, add
`include = ["src/super_bee/skills/**"]` under
`[tool.hatch.build.targets.wheel]`; do not restore `force-include`.

- [ ] **Step 7: Update README links**

Change the README license/source links from `skills/LICENSE` and
`skills/SOURCE.md` to `src/super_bee/skills/LICENSE` and
`src/super_bee/skills/SOURCE.md`. Do not rewrite the update procedure yet; Task
4 owns that.

- [ ] **Step 8: Run the affected tests**

Run: `pytest tests/test_skills.py tests/test_cli.py tests/test_agents.py -q`
Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add -A
git commit -m "refactor: package the vendored skills with one resolver"
```

______________________________________________________________________

### Task 3: Make sync real and verify the tree at startup

**Files:**

- Modify: `scripts/sync_skills.py`
- Modify: `tests/test_skills.py`
- Modify: `src/super_bee/cli.py`, `src/super_bee/graph.py`
- Modify: `tests/test_cli.py`, `tests/test_graph.py`
- Regenerate: `src/super_bee/skills/` (full tree, `MANIFEST.json`, `SOURCE.md`)

**Interfaces:**

- Consumes: `super_bee.skills.verify_manifest(root)`,
  `super_bee.skills.SkillIntegrityError`

- Produces:

  - `scripts.sync_skills.sync_skills(source: Path, dest: Path, ref: str) -> None`
  - `SOURCE.md` with `- Ref: <sha>` and the canonical command
  - `MANIFEST.json` with `upstream`, `ref`, `skills`, `files`
  - startup verification in `cli.build_services` and
    `graph._services_from_configurable`

- [ ] **Step 1: Write the failing sync tests**

Add a git-repository fixture and the sync tests to `tests/test_skills.py`:

```python
import subprocess


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    )


def make_upstream(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "upstream"
    repo.mkdir()
    (repo / "skills" / "alpha").mkdir(parents=True)
    (repo / "skills" / "alpha" / "SKILL.md").write_text(
        "---\nname: alpha\n---\n"
    )
    (repo / "skills" / "alpha" / "notes.md").write_text("notes\n")
    (repo / "skills" / "beta").mkdir()
    (repo / "skills" / "beta" / "SKILL.md").write_text("---\nname: beta\n---\n")
    (repo / "LICENSE").write_text("MIT\nCopyright (c) 2025 Jesse Vincent\n")
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "upstream")
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return repo, sha


def test_sync_copies_every_skill_and_writes_metadata(tmp_path, sync_module):
    source, sha = make_upstream(tmp_path)
    dest = tmp_path / "dest"

    sync_module.sync_skills(source, dest, sha)

    assert (dest / "alpha" / "SKILL.md").is_file()
    assert (dest / "alpha" / "notes.md").is_file()
    assert (dest / "beta" / "SKILL.md").is_file()
    assert (dest / "LICENSE").is_file()
    assert (dest / "SOURCE.md").read_text().count(f"- Ref: {sha}") == 1
    manifest = json.loads((dest / "MANIFEST.json").read_text())
    assert manifest["ref"] == sha
    assert manifest["skills"] == ["alpha", "beta"]
    assert "alpha/notes.md" in manifest["files"]
    verify_manifest(dest)


def test_sync_rejects_a_mismatched_ref(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)

    with pytest.raises(RuntimeError, match="HEAD"):
        sync_module.sync_skills(source, tmp_path / "dest", "b" * 40)


def test_sync_rejects_a_dirty_tracked_file(tmp_path, sync_module):
    source, sha = make_upstream(tmp_path)
    (source / "LICENSE").write_text("changed\n")

    with pytest.raises(RuntimeError, match="clean"):
        sync_module.sync_skills(source, tmp_path / "dest", sha)


def test_sync_rejects_an_untracked_file(tmp_path, sync_module):
    source, sha = make_upstream(tmp_path)
    (source / "skills" / "alpha" / "extra.md").write_text("extra\n")

    with pytest.raises(RuntimeError, match="clean"):
        sync_module.sync_skills(source, tmp_path / "dest", sha)


def test_sync_rejects_a_skill_without_skill_md(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)
    (source / "skills" / "gamma").mkdir()
    (source / "skills" / "gamma" / "README.md").write_text("not a skill\n")
    git(source, "add", ".")
    git(source, "commit", "-m", "bad skill")
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=source,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    with pytest.raises(RuntimeError, match="SKILL.md"):
        sync_module.sync_skills(source, tmp_path / "dest", sha)


def test_sync_rejects_a_symlink(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)
    (source / "skills" / "alpha" / "link.md").symlink_to("notes.md")
    git(source, "add", ".")
    git(source, "commit", "-m", "symlink")
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=source,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    with pytest.raises(RuntimeError, match="symlink"):
        sync_module.sync_skills(source, tmp_path / "dest", sha)


def test_sync_removes_stale_files(tmp_path, sync_module):
    source, sha = make_upstream(tmp_path)
    dest = tmp_path / "dest"
    sync_module.sync_skills(source, dest, sha)
    (dest / "stale.md").write_text("old\n")

    sync_module.sync_skills(source, dest, sha)

    assert not (dest / "stale.md").exists()


def test_sync_is_byte_identical_on_repeat(tmp_path, sync_module):
    source, sha = make_upstream(tmp_path)
    dest = tmp_path / "dest"
    sync_module.sync_skills(source, dest, sha)
    first = (dest / "SOURCE.md").read_bytes(), (dest / "MANIFEST.json").read_bytes()

    sync_module.sync_skills(source, dest, sha)

    second = (dest / "SOURCE.md").read_bytes(), (dest / "MANIFEST.json").read_bytes()
    assert first == second
    assert f"scripts/sync_skills.py --ref {sha}" in first[0].decode()
    assert "--source" not in first[0].decode()


def test_failed_sync_leaves_the_destination_untouched(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "sentinel").write_text("keep\n")

    with pytest.raises(RuntimeError):
        sync_module.sync_skills(source, dest, "b" * 40)

    assert (dest / "sentinel").read_text() == "keep\n"
```

- [ ] **Step 2: Run the sync tests to verify they fail**

Run: `pytest tests/test_skills.py -q -k 'sync or manifest or skills_dir'`
Expected: FAIL because the script still copies from a directory and writes no
manifest.

- [ ] **Step 3: Rewrite `scripts/sync_skills.py`**

Keep the module importable as `sync_skills`. Add
`from super_bee.skills import verify_manifest` and implement:

- `UPSTREAM_URL = "https://github.com/obra/superpowers"`.
- `class SkillSyncError(RuntimeError)`.
- `def sync_skills(source: Path, dest: Path, ref: str) -> None`.
- `main(argv: list[str] | None = None) -> int` with:
  - `--ref` required;
  - `--source` optional `Path`;
  - `--dest` default `Path("src/super_bee/skills")`;
  - `--upstream` default `UPSTREAM_URL`.

`sync_skills` behavior:

1. Require `ref` to match `^[0-9a-f]{40}$`; otherwise raise `SkillSyncError`.
2. Run `git -C <source> rev-parse HEAD`; require the stripped output to equal
   `ref`; otherwise raise `SkillSyncError` containing `HEAD`.
3. Run `git -C <source> status --porcelain --untracked-files=all`; require empty
   output; otherwise raise `SkillSyncError` containing `clean`.
4. Extract the committed tree with `git -C <source> archive --format=tar HEAD`
   into a temporary directory. Use
   `tarfile.open(fileobj=io.BytesIO(stdout)).extractall(path, filter="data")`.
   This is what makes uncommitted content impossible.
5. Copy `LICENSE` and every directory under `<extracted>/skills` that contains
   `SKILL.md`. Raise `SkillSyncError` containing `SKILL.md` for a directory
   without it. Reject symlinks anywhere under `<extracted>/skills` or on
   `LICENSE` with a `SkillSyncError` containing `symlink`.
6. Stage the result at `dest.parent / f".{dest.name}.tmp"`. Remove a stale stage
   first. Write the skills, `LICENSE`, `MANIFEST.json`, and `SOURCE.md` there.
7. Build the manifest by walking the staged tree, excluding `MANIFEST.json` and
   `SOURCE.md`. Hash every other file with SHA-256. Sort paths and JSON keys.
8. Write `SOURCE.md` exactly as:

````markdown
# Vendored skills

These skills are copied, not linked, from the upstream repository.
Do not edit them by hand; regenerate them with the sync script.

- Upstream: https://github.com/obra/superpowers
- Ref: <ref>
- License: MIT
- Copyright (c) 2025 Jesse Vincent
- Skill directories: <n>
- Files: <n>

Regenerate with:

```bash
uv run python scripts/sync_skills.py --ref <ref>
````

````

9. Call `verify_manifest(stage)` before replacing the destination.
10. Replace the destination only after verification succeeds: move the old
    destination aside, rename the stage into place, then remove the old copy.
    Any failure before the rename must leave the old destination untouched.
11. `main` clones `--upstream` into a temporary directory with
    `git clone --quiet --no-checkout`, checks out `--ref`, and calls
    `sync_skills`. When `--source` is given, call `sync_skills` directly.

- [ ] **Step 4: Add the real-tree contract tests**

Remove the old directory-source sync and vendoring tests and their helpers
(`NAMES`, `_REFERENCE`, `_populate`, `test_skills_are_vendored`,
`test_skills_have_no_symlinks`, `test_license_is_vendored`,
`test_sync_copies_trees_and_records_pin`,
`test_sync_rejects_missing_skill_md`,
`test_sync_is_idempotent_and_removes_stale_files`,
`test_skill_names_match_script`, and `test_skill_references_resolve`) because
`sync_skills` no longer takes a plain directory, no longer has `SKILL_NAMES`,
and the cross-skill reference test below supersedes the old one. Keep the
existing `ROOT` from Task 2 and add the new contract tests:

```python
SKILLS = ROOT / "src" / "super_bee" / "skills"
PIN = "22f0b463e7a5e579904dd6211a520321035526f7"
EXPECTED = {
    "brainstorming",
    "diagnosing-superpowers",
    "dispatching-parallel-agents",
    "executing-plans",
    "finishing-a-development-branch",
    "receiving-code-review",
    "requesting-code-review",
    "subagent-driven-development",
    "systematic-debugging",
    "test-driven-development",
    "using-git-worktrees",
    "using-superpowers",
    "verification-before-completion",
    "writing-plans",
    "writing-skills",
}
ILLUSTRATIVE = "writing-skills/references/anthropic-best-practices.md"


def test_manifest_matches_the_vendored_tree():
    verify_manifest()
    manifest = load_manifest()
    assert manifest.ref == PIN
    assert set(manifest.skills) == EXPECTED


def test_no_symlinks():
    assert [str(path) for path in SKILLS.rglob("*") if path.is_symlink()] == []


def test_license_is_vendored():
    text = (SKILLS / "LICENSE").read_text()
    assert text.startswith("MIT License")
    assert "Copyright (c) 2025 Jesse Vincent" in text
    assert "- License: MIT" in (SKILLS / "SOURCE.md").read_text()


def test_source_records_pin_and_command():
    source = (SKILLS / "SOURCE.md").read_text()
    assert "https://github.com/obra/superpowers" in source
    assert f"- Ref: {PIN}" in source
    assert f"scripts/sync_skills.py --ref {PIN}" in source


def test_skills_have_frontmatter():
    for name in EXPECTED:
        text = (SKILLS / name / "SKILL.md").read_text()
        assert text.startswith("---")
        assert "description:" in text


def test_prompt_skill_paths_exist():
    text = (ROOT / "src" / "super_bee" / "prompts.py").read_text()
    paths = re.findall(r"/skills/([A-Za-z0-9_.\-/]+)", text)
    assert paths
    missing = [path for path in paths if not (SKILLS / path).is_file()]
    assert missing == []


def test_cross_skill_references_resolve():
    missing = []
    for path in SKILLS.rglob("*.md"):
        text = path.read_text()
        for name in re.findall(r"\bsuperpowers:([a-z0-9-]+)", text):
            if not (SKILLS / name).is_dir():
                missing.append(f"{path}: superpowers:{name}")
        for name in re.findall(r"\.\./([a-z0-9-]+)/", text):
            if not (SKILLS / name).is_dir():
                missing.append(f"{path}: ../{name}/")
    assert missing == []


def test_relative_markdown_links_resolve():
    missing = []
    for path in SKILLS.rglob("*.md"):
        if path.relative_to(SKILLS).as_posix() == ILLUSTRATIVE:
            continue
        for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", path.read_text()):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target = target.split("#", 1)[0]
            if not (path.parent / target).exists():
                missing.append(f"{path}: {target}")
    assert missing == []


def test_finishing_skill_still_has_option_2():
    text = (SKILLS / "finishing-a-development-branch" / "SKILL.md").read_text()
    assert "Option 2" in text
````

- [ ] **Step 5: Regenerate the vendored tree**

Run:

```bash
uv run python scripts/sync_skills.py --ref 22f0b463e7a5e579904dd6211a520321035526f7
```

Expected: `src/super_bee/skills/` contains 15 skill directories, `LICENSE`,
`MANIFEST.json`, and `SOURCE.md`; no root `skills/`.

- [ ] **Step 6: Write the failing startup-failure tests**

Add to `tests/test_cli.py`:

```python
def test_build_services_verifies_skills_before_checkout(monkeypatch, tmp_path):
    from super_bee.skills import SkillIntegrityError

    issue = IssueSpec(repo=RepoSpec(
        owner="acme", name="widgets", slug=REPO,
        clone_url=f"https://github.com/{REPO}.git",
    ), number=7, url=ISSUE_URL)
    config = ResolvedConfig(model="test:model", review_model="test:model")
    verify = VerifyCommand("pytest -q", ("pytest", "-q"), "config")

    monkeypatch.setattr(cli, "skills_dir", lambda: tmp_path / "skills")

    def broken(root=None):
        raise SkillIntegrityError("skills manifest is corrupt")

    def forbidden(*args, **kwargs):
        raise AssertionError("checkout prepared before skills verification")

    monkeypatch.setattr(cli, "verify_manifest", broken, raising=False)
    monkeypatch.setattr(cli, "prepare_checkout", forbidden)

    with pytest.raises(SkillIntegrityError, match="corrupt"):
        cli.build_services(issue, config, verify)
```

Add to `tests/test_graph.py`:

```python
def test_services_from_configurable_verifies_skills_before_checkout(monkeypatch, tmp_path):
    import pytest

    import super_bee.graph as graph_module
    from super_bee.config import ResolvedConfig
    from super_bee.skills import SkillIntegrityError

    monkeypatch.setattr(
        graph_module,
        "_resolved_config",
        lambda configurable: ResolvedConfig(model="a:b", review_model="a:b"),
    )
    monkeypatch.setattr(graph_module, "validate_models", lambda *args: None)
    monkeypatch.setattr(graph_module, "skills_dir", lambda: tmp_path / "skills")

    def broken(root=None):
        raise SkillIntegrityError("skills manifest is corrupt")

    def forbidden(*args, **kwargs):
        raise AssertionError("checkout prepared before skills verification")

    monkeypatch.setattr(graph_module, "verify_manifest", broken, raising=False)
    monkeypatch.setattr(graph_module, "prepare_checkout", forbidden)

    with pytest.raises(SkillIntegrityError, match="corrupt"):
        graph_module._services_from_configurable(
            {"repo": REPO, "config": {}, "global_config": {}}
        )
```

- [ ] **Step 7: Add startup verification to both service paths**

In `src/super_bee/cli.py`, import `verify_manifest` and call it before
`prepare_checkout`:

```python
from super_bee.skills import skills_dir, verify_manifest

...
    skills = skills_dir()
    verify_manifest(skills)
    ...
    agents=DeepAgentBackend(..., skills_dir=skills, ...)
```

In `src/super_bee/graph.py`, import `verify_manifest` and call it after
`validate_models` and before `prepare_checkout`:

```python
from super_bee.skills import skills_dir, verify_manifest

...
    validate_models(resolved.model, resolved.review_model)
    skills = skills_dir()
    verify_manifest(skills)
    ...
    agents=DeepAgentBackend(..., skills_dir=skills, ...)
```

- [ ] **Step 8: Run the tests to verify they fail, then pass**

Run: `pytest tests/test_skills.py tests/test_cli.py tests/test_graph.py -q`
Expected: PASS. The sync tests failed at Step 2 and the startup tests must fail
before Step 7; if either passes early, the test is not exercising the new
behavior.

- [ ] **Step 9: Commit**

```bash
git add -A
git commit -m "feat: verify vendored skills from a pinned upstream commit"
```

______________________________________________________________________

### Task 4: Prove the wheel and document the upgrade procedure

**Files:**

- Create: `scripts/check_wheel_skills.py`
- Modify: `Makefile`
- Modify: `README.md`

**Interfaces:**

- Consumes: `super_bee.skills.skills_dir()`,
  `super_bee.skills.verify_manifest(root)`

- Produces: `make smoke` failure on a wheel missing or corrupting the skill
  tree.

- [ ] **Step 1: Verify the current smoke check and record the gap**

Run: `make smoke` Expected: PASS. Note that the existing check only proves
`SOURCE.md` exists; it does not hash the nested files.

- [ ] **Step 2: Add the wheel skill checker**

Create `scripts/check_wheel_skills.py`:

```python
"""Fail when a built wheel omits or corrupts the vendored skill tree."""

from __future__ import annotations

from super_bee.skills import skills_dir, verify_manifest


def main() -> int:
    root = skills_dir()
    for name in ("LICENSE", "SOURCE.md", "MANIFEST.json"):
        path = root / name
        if not path.is_file():
            raise SystemExit(f"missing packaged skill file: {path}")
    verify_manifest(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 3: Wire it into `make smoke`**

Replace the final `python -c` line in the `smoke` target with:

```make
	uv run --no-project --python "$(PYTHON_EXE)" --with dist/*.whl python scripts/check_wheel_skills.py
```

Keep the existing `--version` and `--help` lines.

- [ ] **Step 4: Document the vendored tree**

In `README.md`:

- update the install paragraph to say the tree is at `src/super_bee/skills/`,
  pinned to `22f0b463e7a5e579904dd6211a520321035526f7`, and verified by a
  manifest;
- update the troubleshooting `skills` entry to name the packaged path;
- add a subsection after the install instructions:

````markdown
### Vendored superpowers skills

`src/super_bee/skills/` is a verbatim copy of the `skills/` tree from
[obra/superpowers](https://github.com/obra/superpowers) at commit
`22f0b463e7a5e579904dd6211a520321035526f7`. It is MIT licensed; see
`src/super_bee/skills/LICENSE` and `src/super_bee/skills/SOURCE.md`. The files
ship inside the wheel and are mounted read-only at `/skills/`.

To update the pin:

```bash
uv run python scripts/sync_skills.py --ref <40-character-commit-sha>
````

Review the diff, run `make check` and `make smoke`, and commit the tree,
`MANIFEST.json`, and `SOURCE.md` together. Do not edit the vendored files by
hand; super-bee's deviations live in `prompts.py`.

````

- under “Deviations from superpowers”, add one line: “Vendored skill files are
  byte-identical to the pinned upstream commit; every deviation below is
  applied by `prompts.py`, not by editing the skill files.”

- [ ] **Step 5: Run the local checks**

Run: `make check`
Expected: PASS.

Run: `make smoke`
Expected: PASS and the checker hashes the packaged tree.

- [ ] **Step 6: Commit**

```bash
git add Makefile README.md scripts/check_wheel_skills.py
git commit -m "docs: document and smoke-test the vendored skill pin"
````

______________________________________________________________________

## Final verification

- [ ] `uv run pytest -q` passes.
- [ ] `make check` passes.
- [ ] `make smoke` passes and reports a verified manifest.
- [ ] `uv build` wheel contains `super_bee/skills/LICENSE`, `SOURCE.md`,
  `MANIFEST.json`, and all 15 skill directories.
- [ ] `git status` shows no root `skills/`, no stale skills, and no unintended
  `docs/remaining-tasks.md` change.
