import importlib.util
from pathlib import Path

import pytest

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
)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_skills.py"


def test_skills_are_vendored():
    root = Path("skills")
    for name in NAMES:
        text = (root / name / "SKILL.md").read_text()
        assert text.startswith("---")
        assert "description:" in text
    assert "https://github.com/obra/superpowers" in (root / "SOURCE.md").read_text()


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
