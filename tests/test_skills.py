import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

from super_bee.skills import (
    SkillIntegrityError,
    load_manifest,
    verify_manifest,
)

NAMES = (
    "brainstorming",
    "writing-plans",
    "executing-plans",
    "test-driven-development",
    "verification-before-completion",
    "requesting-code-review",
    "receiving-code-review",
    "using-git-worktrees",
    "finishing-a-development-branch",
    "subagent-driven-development",
    "using-superpowers",
)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_skills.py"

ROOT = Path(__file__).resolve().parents[1]

_REFERENCE = re.compile(r"\.\./([A-Za-z0-9][A-Za-z0-9_.-]*)/")


def test_skills_are_vendored():
    root = ROOT / "src" / "super_bee" / "skills"
    for name in NAMES:
        text = (root / name / "SKILL.md").read_text()
        assert text.startswith("---")
        assert "description:" in text
    assert "https://github.com/obra/superpowers" in (root / "SOURCE.md").read_text()
    skill_dirs = sorted(path.name for path in root.iterdir() if path.is_dir())
    assert skill_dirs == sorted(NAMES)
    assert len(skill_dirs) == 11


def test_skills_have_no_symlinks():
    root = ROOT / "src" / "super_bee" / "skills"
    assert [str(path) for path in root.rglob("*") if path.is_symlink()] == []


def test_license_is_vendored():
    root = ROOT / "src" / "super_bee" / "skills"
    license_text = (root / "LICENSE").read_text()
    assert license_text.startswith("MIT License")
    assert "Copyright (c) 2025 Jesse Vincent" in license_text
    source = (root / "SOURCE.md").read_text()
    assert "- License: MIT" in source
    assert "Jesse Vincent" in source


def test_skill_references_resolve():
    root = ROOT / "src" / "super_bee" / "skills"
    files = [
        root / name / "SKILL.md"
        for name in NAMES
        if (root / name / "SKILL.md").is_file()
    ]
    files += [path for path in root.glob("*/scripts/**/*") if path.is_file()]

    missing = []
    for path in files:
        for name in _REFERENCE.findall(path.read_text(encoding="utf-8")):
            if not (root / name).is_dir():
                missing.append(f"{path}: ../{name}/")

    assert missing == []


def test_skills_dir_points_at_the_packaged_tree():
    from super_bee.skills import skills_dir

    assert skills_dir().resolve() == (ROOT / "src" / "super_bee" / "skills").resolve()
    assert (skills_dir() / "SOURCE.md").is_file()
    assert (skills_dir() / "brainstorming" / "SKILL.md").is_file()


@pytest.fixture(scope="module")
def sync_module():
    spec = importlib.util.spec_from_file_location("sync_skills", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_skill_names_match_script(sync_module):
    assert sync_module.SKILL_NAMES == NAMES


def _populate(source: Path, names: tuple[str, ...] = NAMES) -> None:
    for name in names:
        skill = source / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n")
    (source / "brainstorming" / "helper.md").write_text("supporting file\n")


def test_sync_copies_trees_and_records_pin(tmp_path, sync_module):
    source = tmp_path / "source"
    dest = tmp_path / "dest"
    _populate(source)

    sync_module.sync_skills(source, dest, "abc123")

    assert (dest / "brainstorming" / "SKILL.md").is_file()
    assert (dest / "brainstorming" / "helper.md").read_text() == "supporting file\n"
    for name in NAMES:
        assert (dest / name / "SKILL.md").is_file()
    text = (dest / "SOURCE.md").read_text()
    assert "https://github.com/obra/superpowers" in text
    assert "abc123" in text
    assert "- License: MIT" in text


def test_sync_rejects_missing_skill_md(tmp_path, sync_module):
    source = tmp_path / "source"
    _populate(source, tuple(n for n in NAMES if n != "writing-plans"))

    with pytest.raises(FileNotFoundError, match="writing-plans"):
        sync_module.sync_skills(source, tmp_path / "dest", "abc123")

    assert not (tmp_path / "dest").exists()


def test_sync_is_idempotent_and_removes_stale_files(tmp_path, sync_module):
    source = tmp_path / "source"
    dest = tmp_path / "dest"
    _populate(source)

    sync_module.sync_skills(source, dest, "abc123")
    stale = dest / "brainstorming" / "stale.md"
    stale.write_text("old\n")
    sync_module.sync_skills(source, dest, "abc123")

    assert not stale.exists()
    assert (dest / "brainstorming" / "SKILL.md").is_file()
    assert (dest / "SOURCE.md").read_text().count("# Vendored skills") == 1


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
