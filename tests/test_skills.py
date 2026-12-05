import hashlib
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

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


@pytest.fixture(scope="module")
def sync_module():
    spec = importlib.util.spec_from_file_location("sync_skills", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def make_upstream(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "upstream"
    repo.mkdir()
    (repo / "skills" / "alpha").mkdir(parents=True)
    (repo / "skills" / "alpha" / "SKILL.md").write_text("---\nname: alpha\n---\n")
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
