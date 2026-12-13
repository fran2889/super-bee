# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from super_bee.commands import git_env
from super_bee.skills import (
    SkillIntegrityError,
    load_manifest,
    verify_manifest,
)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_skills.py"

ROOT = Path(__file__).resolve().parents[1]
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


def test_skills_dir_points_at_the_packaged_tree():
    from super_bee.skills import skills_dir

    assert skills_dir().resolve() == (ROOT / "src" / "super_bee" / "skills").resolve()
    assert (skills_dir() / "SOURCE.md").is_file()
    assert (skills_dir() / "brainstorming" / "SKILL.md").is_file()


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


def test_readme_records_the_manifest_pin():
    assert load_manifest().ref in (ROOT / "README.md").read_text()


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
    root = SKILLS.resolve()
    for path in SKILLS.rglob("*.md"):
        if path.relative_to(SKILLS).as_posix() == ILLUSTRATIVE:
            continue
        for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", path.read_text()):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target = target.split("#", 1)[0]
            resolved = (path.parent / target).resolve()
            # A link that leaves the mounted tree is broken even when the
            # target happens to exist in the surrounding checkout.
            if not resolved.is_relative_to(root):
                missing.append(f"{path}: {target} escapes the skill tree")
            elif not resolved.exists():
                missing.append(f"{path}: {target}")
    assert missing == []


def test_finishing_skill_still_has_option_2():
    text = (SKILLS / "finishing-a-development-branch" / "SKILL.md").read_text()
    assert "Option 2" in text


@pytest.fixture(scope="module")
def sync_module():
    spec = importlib.util.spec_from_file_location("sync_skills", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The fixture must not depend on the maintainer's global git configuration: a
# signing key, a commit hook, or a missing identity would otherwise change or
# break the fixture commits.
_NEUTRAL_GIT = (
    "-c",
    "commit.gpgsign=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "user.name=Test",
    "-c",
    "user.email=test@example.com",
)


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *_NEUTRAL_GIT, *args],
        cwd=repo,
        env=git_env(),
        check=True,
        capture_output=True,
        text=True,
    )


def head(repo: Path) -> str:
    """Return the commit id ``HEAD`` points at."""
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        env=git_env(),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repo: Path, message: str) -> str:
    """Commit every change in ``repo`` and return the new commit id."""
    git(repo, "add", ".")
    git(repo, "commit", "-m", message)
    return head(repo)


def make_upstream(tmp_path: Path, *, autocrlf: bool = False) -> tuple[Path, str]:
    """Create an upstream repository with the skills ``alpha`` and ``beta``.

    With ``autocrlf`` the repository checks text files out with CRLF endings,
    as Git for Windows does by default, while the commits keep LF.
    """
    repo = tmp_path / "upstream"
    repo.mkdir(parents=True)
    (repo / "skills" / "alpha").mkdir(parents=True)
    (repo / "skills" / "alpha" / "SKILL.md").write_text("---\nname: alpha\n---\n")
    (repo / "skills" / "alpha" / "notes.md").write_text("notes\n")
    (repo / "skills" / "beta").mkdir()
    (repo / "skills" / "beta" / "SKILL.md").write_text("---\nname: beta\n---\n")
    (repo / "LICENSE").write_text("MIT\nCopyright (c) 2025 Jesse Vincent\n")
    git(repo, "init", "-b", "main")
    sha = commit(repo, "upstream")
    if autocrlf:
        git(repo, "config", "core.autocrlf", "true")
        shutil.rmtree(repo / "skills")
        (repo / "LICENSE").unlink()
        git(repo, "checkout", "--", ".")
    return repo, sha


def test_fixture_commits_ignore_the_global_git_config(tmp_path, monkeypatch):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "commit-msg").write_text("#!/bin/sh\nexit 1\n")
    (hooks / "commit-msg").chmod(0o755)
    # Signing, a failing hook, and no identity: each one would reject the
    # fixture's commit if the global configuration reached it.
    monkeypatch.setenv(
        "GIT_CONFIG_GLOBAL",
        str(tmp_path / "hostile.gitconfig"),
    )
    (tmp_path / "hostile.gitconfig").write_text(
        f"[commit]\n\tgpgsign = true\n[core]\n\thooksPath = {hooks}\n"
    )

    source, sha = make_upstream(tmp_path / "fixture")

    assert (source / "skills" / "alpha" / "SKILL.md").is_file()
    assert len(sha) == 40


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


def test_sync_ignores_an_inherited_hook_environment(tmp_path, sync_module, monkeypatch):
    source, sha = make_upstream(tmp_path)
    dest = tmp_path / "dest"
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-b", "main")
    (other / "x.txt").write_text("x")
    git(other, "add", ".")
    git(other, "commit", "-m", "other")

    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_COMMON_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_PREFIX", "")

    sync_module.sync_skills(source, dest, sha)

    manifest = json.loads((dest / "MANIFEST.json").read_text())
    assert manifest["ref"] == sha
    verify_manifest(dest)


def test_sync_records_a_non_default_upstream(tmp_path, sync_module):
    source, sha = make_upstream(tmp_path)
    dest = tmp_path / "dest"
    upstream = "https://example.com/fork"

    sync_module.sync_skills(source, dest, sha, upstream=upstream)

    manifest = json.loads((dest / "MANIFEST.json").read_text())
    assert manifest["upstream"] == upstream
    source_text = (dest / "SOURCE.md").read_text()
    assert f"- Upstream: {upstream}" in source_text
    assert (
        f"uv run python scripts/sync_skills.py --ref {sha} --upstream {upstream}"
        in source_text
    )
    verify_manifest(dest)


@pytest.mark.parametrize(
    "upstream",
    [
        "https://user:token@example.com/fork",
        "https://token@example.com/fork",
        "ssh://user:token@example.com/fork",
    ],
)
def test_sync_rejects_upstream_urls_with_credentials(tmp_path, sync_module, upstream):
    source, sha = make_upstream(tmp_path)
    dest = tmp_path / "dest"

    with pytest.raises(sync_module.SkillSyncError, match="credentials"):
        sync_module.sync_skills(source, dest, sha, upstream=upstream)

    assert not dest.exists()


def test_main_rejects_credentials_before_cloning(tmp_path, sync_module, capsys):
    rc = sync_module.main(
        [
            "--ref",
            "a" * 40,
            "--upstream",
            "https://user:token@example.com/fork",
            "--dest",
            str(tmp_path / "dest"),
        ]
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert "credentials" in err
    assert "Traceback" not in err


def test_sync_rejects_a_mismatched_ref(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)

    with pytest.raises(sync_module.SkillSyncError, match="HEAD"):
        sync_module.sync_skills(source, tmp_path / "dest", "b" * 40)


def test_sync_rejects_a_dirty_tracked_file(tmp_path, sync_module):
    source, sha = make_upstream(tmp_path)
    (source / "LICENSE").write_text("changed\n")

    with pytest.raises(sync_module.SkillSyncError, match="clean"):
        sync_module.sync_skills(source, tmp_path / "dest", sha)


def test_sync_rejects_an_untracked_file(tmp_path, sync_module):
    source, sha = make_upstream(tmp_path)
    (source / "skills" / "alpha" / "extra.md").write_text("extra\n")

    with pytest.raises(sync_module.SkillSyncError, match="clean"):
        sync_module.sync_skills(source, tmp_path / "dest", sha)


def test_sync_rejects_a_skill_without_skill_md(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)
    (source / "skills" / "gamma").mkdir()
    (source / "skills" / "gamma" / "README.md").write_text("not a skill\n")
    sha = commit(source, "bad skill")

    with pytest.raises(sync_module.SkillSyncError, match="SKILL.md"):
        sync_module.sync_skills(source, tmp_path / "dest", sha)


def test_sync_rejects_a_symlink(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)
    (source / "skills" / "alpha" / "link.md").symlink_to("notes.md")
    sha = commit(source, "symlink")

    with pytest.raises(sync_module.SkillSyncError, match="symlink"):
        sync_module.sync_skills(source, tmp_path / "dest", sha)


def test_sync_rejects_a_symlink_escaping_the_skills_tree(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)
    (source / "skills" / "alpha" / "escape.md").symlink_to("../../LICENSE")
    sha = commit(source, "escaping symlink")

    with pytest.raises(sync_module.SkillSyncError, match="symlink"):
        sync_module.sync_skills(source, tmp_path / "dest", sha)


def test_sync_vendors_committed_bytes_when_git_converts_line_endings(
    tmp_path, sync_module
):
    source, sha = make_upstream(tmp_path, autocrlf=True)
    dest = tmp_path / "dest"
    committed = {
        "LICENSE": b"MIT\nCopyright (c) 2025 Jesse Vincent\n",
        "alpha/SKILL.md": b"---\nname: alpha\n---\n",
        "alpha/notes.md": b"notes\n",
    }
    # The checkout converts line endings; the commit does not.
    assert (source / "skills" / "alpha" / "notes.md").read_bytes() == b"notes\r\n"
    assert (
        subprocess.run(
            [
                "git",
                "-C",
                str(source),
                "cat-file",
                "blob",
                f"{sha}:skills/alpha/notes.md",
            ],
            env=git_env(),
            check=True,
            capture_output=True,
        ).stdout
        == b"notes\n"
    )

    sync_module.sync_skills(source, dest, sha)

    for relative, blob in committed.items():
        assert (dest / relative).read_bytes() == blob
    manifest = json.loads((dest / "MANIFEST.json").read_text())
    assert manifest["ref"] == sha
    assert manifest["files"]["alpha/notes.md"] == hashlib.sha256(b"notes\n").hexdigest()
    verify_manifest(dest)


def test_sync_keeps_the_committed_executable_bit(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)
    script = source / "skills" / "alpha" / "run.sh"
    script.write_text("#!/bin/sh\necho ok\n")
    script.chmod(0o755)
    sha = commit(source, "executable script")

    sync_module.sync_skills(source, tmp_path / "dest", sha)

    skill = tmp_path / "dest" / "alpha"
    assert skill.joinpath("run.sh").stat().st_mode & 0o111
    assert not skill.joinpath("notes.md").stat().st_mode & 0o111


def test_sync_rejects_staged_bytes_that_are_not_the_commit(
    tmp_path, sync_module, monkeypatch
):
    source, sha = make_upstream(tmp_path)
    copytree = shutil.copytree

    def tampering_copytree(source_dir, target, *args, **kwargs):
        copytree(source_dir, target, *args, **kwargs)
        if (target / "notes.md").is_file():
            (target / "notes.md").write_text("tampered\n")

    monkeypatch.setattr(
        sync_module,
        "shutil",
        SimpleNamespace(
            copytree=tampering_copytree, copy2=shutil.copy2, rmtree=shutil.rmtree
        ),
    )

    with pytest.raises(sync_module.SkillSyncError, match="committed blob"):
        sync_module.sync_skills(source, tmp_path / "dest", sha)

    assert not (tmp_path / "dest").exists()


def test_sync_hashes_nested_metadata_files(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)
    nested = b'{"alpha": true}\n'
    (source / "skills" / "alpha" / "MANIFEST.json").write_bytes(nested)
    sha = commit(source, "nested manifest")

    sync_module.sync_skills(source, tmp_path / "dest", sha)

    manifest = json.loads((tmp_path / "dest" / "MANIFEST.json").read_text())
    assert (
        manifest["files"]["alpha/MANIFEST.json"] == hashlib.sha256(nested).hexdigest()
    )
    assert list(manifest["files"])[-1] == "beta/SKILL.md"
    verify_manifest(tmp_path / "dest")


def test_sync_records_the_copyright_line_of_the_license(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)
    (source / "LICENSE").write_text("MIT License\n\nCopyright (c) 2099 Ada Lovelace\n")
    sha = commit(source, "new copyright holder")

    sync_module.sync_skills(source, tmp_path / "dest", sha)

    assert (
        "- Copyright (c) 2099 Ada Lovelace\n"
        in (tmp_path / "dest" / "SOURCE.md").read_text()
    )


def test_failed_stage_rename_restores_the_previous_tree(
    tmp_path, sync_module, monkeypatch
):
    source, sha = make_upstream(tmp_path)
    dest = tmp_path / "dest"
    sync_module.sync_skills(source, dest, sha)
    before = _tree_bytes(dest)
    (source / "skills" / "alpha" / "notes.md").write_text("second version\n")
    sha = commit(source, "second version")
    stage = dest.parent / f".{dest.name}.tmp"
    rename = Path.rename

    def failing_rename(self, target):
        if self == stage:
            raise OSError("simulated stage rename failure")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", failing_rename)

    with pytest.raises(OSError, match="simulated stage rename failure"):
        sync_module.sync_skills(source, dest, sha)

    assert _tree_bytes(dest) == before
    assert not stage.exists()
    assert not (dest.parent / f".{dest.name}.old").exists()


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_main_reports_a_sync_error_instead_of_a_traceback(
    tmp_path, sync_module, capsys
):
    source, _ = make_upstream(tmp_path)
    dest = tmp_path / "dest"

    for ref, message in (
        ("b" * 40, "does not match requested ref"),
        ("main", "40-character"),
    ):
        rc = sync_module.main(
            ["--ref", ref, "--source", str(source), "--dest", str(dest)]
        )

        err = capsys.readouterr().err
        assert rc == 1
        assert message in err
        assert "Traceback" not in err
    assert not dest.exists()


def test_failed_sync_leaves_the_destination_untouched(tmp_path, sync_module):
    source, _ = make_upstream(tmp_path)
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "sentinel").write_text("keep\n")

    with pytest.raises(sync_module.SkillSyncError):
        sync_module.sync_skills(source, dest, "b" * 40)

    assert (dest / "sentinel").read_text() == "keep\n"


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


def test_sync_removes_stale_files(tmp_path, sync_module):
    source, sha = make_upstream(tmp_path)
    dest = tmp_path / "dest"
    sync_module.sync_skills(source, dest, sha)
    (dest / "stale.md").write_text("old\n")

    sync_module.sync_skills(source, dest, sha)

    assert not (dest / "stale.md").exists()


REF = "a" * 40


def make_manifest_tree(root: Path, ref: str = REF) -> None:
    root.mkdir()
    skill = root / "demo"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: demo\n---\n")
    (root / "LICENSE").write_text("MIT\n")
    files = {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
        and path.relative_to(root).as_posix() not in {"MANIFEST.json", "SOURCE.md"}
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


def update_manifest(root: Path, **updates) -> None:
    path = root / "MANIFEST.json"
    data = json.loads(path.read_text())
    data.update(updates)
    path.write_text(json.dumps(data))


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


def test_verify_manifest_wraps_an_unreadable_file(tmp_path, monkeypatch):
    make_manifest_tree(tmp_path / "skills")
    read_bytes = Path.read_bytes

    def unreadable(path):
        if path.name == "SKILL.md":
            raise PermissionError("permission denied")
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", unreadable)

    with pytest.raises(SkillIntegrityError, match="cannot read demo/SKILL.md"):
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


def test_load_manifest_rejects_non_object_json(tmp_path):
    make_manifest_tree(tmp_path / "skills")
    (tmp_path / "skills" / "MANIFEST.json").write_text("[]")

    with pytest.raises(SkillIntegrityError, match="JSON object"):
        load_manifest(tmp_path / "skills")


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("upstream", 1, "upstream must be a string"),
        ("ref", "abc", "ref must be 40 hexadecimal"),
        ("skills", "demo", "skills must be a list"),
        ("skills", ["demo", 1], "skills must be a list"),
        ("files", [], "files must map"),
        ("files", {"demo/SKILL.md": "nothex"}, "SHA-256 hex"),
    ],
)
def test_load_manifest_rejects_invalid_fields(tmp_path, field, value, message):
    make_manifest_tree(tmp_path / "skills")
    update_manifest(tmp_path / "skills", **{field: value})

    with pytest.raises(SkillIntegrityError, match=message):
        load_manifest(tmp_path / "skills")


def test_verify_manifest_rejects_an_extra_skill_directory(tmp_path):
    make_manifest_tree(tmp_path / "skills")
    (tmp_path / "skills" / "extra").mkdir()

    with pytest.raises(SkillIntegrityError, match="skill directories"):
        verify_manifest(tmp_path / "skills")


def test_verify_manifest_hashes_nested_metadata_files(tmp_path):
    make_manifest_tree(tmp_path / "skills")
    nested = tmp_path / "skills" / "demo" / "SOURCE.md"
    nested.write_text("nested\n")
    manifest = json.loads((tmp_path / "skills" / "MANIFEST.json").read_text())
    manifest["files"]["demo/SOURCE.md"] = hashlib.sha256(b"nested\n").hexdigest()
    (tmp_path / "skills" / "MANIFEST.json").write_text(json.dumps(manifest))

    verify_manifest(tmp_path / "skills")

    nested.write_text("tampered\n")
    with pytest.raises(SkillIntegrityError, match="hash"):
        verify_manifest(tmp_path / "skills")


def test_verify_manifest_rejects_invalid_utf8_source(tmp_path):
    make_manifest_tree(tmp_path / "skills")
    (tmp_path / "skills" / "SOURCE.md").write_bytes(b"\xff\xfe")

    with pytest.raises(SkillIntegrityError, match="SOURCE.md"):
        verify_manifest(tmp_path / "skills")
