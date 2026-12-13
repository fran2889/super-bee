# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

import json
from pathlib import Path

import pytest

from super_bee.verify import (
    FAMILY_COMMANDS,
    SetupCommand,
    VerifyCommand,
    VerifyError,
    detect_families,
    resolve_verify_command,
)


def _write(path: Path, text: str = "") -> None:
    path.write_text(text)


def _uv_pytest_repo(root: Path) -> None:
    _write(root / "uv.lock")
    _write(root / "pyproject.toml", "[project]\nname='x'\n[tool.pytest.ini_options]\n")


# --- brief tests -----------------------------------------------------------


def test_explicit_wins(tmp_path):
    _write(tmp_path / "pyproject.toml", "[tool.pytest.ini_options]\n")
    cmd = resolve_verify_command("npm test -- --run", tmp_path)
    assert cmd.argv == ("npm", "test", "--", "--run")
    assert cmd.source == "config"


def test_uv_pytest(tmp_path):
    _write(tmp_path / "uv.lock")
    _write(
        tmp_path / "pyproject.toml", "[project]\nname='x'\n[tool.pytest.ini_options]\n"
    )
    assert resolve_verify_command(None, tmp_path).command == "uv run pytest -q"


def test_no_candidate_errors(tmp_path):
    with pytest.raises(VerifyError):
        resolve_verify_command(None, tmp_path)


def test_ambiguous_candidates_error(tmp_path):
    _write(tmp_path / "Cargo.toml", "[package]\n")
    _write(tmp_path / "go.mod", "module x\n")
    with pytest.raises(VerifyError):
        resolve_verify_command(None, tmp_path)


def test_rejects_shell_metacharacters(tmp_path):
    with pytest.raises(VerifyError):
        resolve_verify_command("pytest -q && rm -rf /", tmp_path)


# --- explicit command handling ---------------------------------------------


def test_explicit_command_is_parsed_and_detected_is_ignored(tmp_path):
    _write(tmp_path / "Cargo.toml", "[package]\n")
    _write(tmp_path / "go.mod", "module x\n")
    cmd = resolve_verify_command("  uv run pytest -q  ", tmp_path)
    assert cmd == VerifyCommand(
        command="uv run pytest -q",
        argv=("uv", "run", "pytest", "-q"),
        source="config",
    )


def test_detected_command_reports_source_and_argv(tmp_path):
    _write(tmp_path / "go.mod", "module x\n")
    cmd = resolve_verify_command(None, tmp_path)
    assert cmd == VerifyCommand(
        command="go test ./...",
        argv=("go", "test", "./..."),
        source="detected",
    )


@pytest.mark.parametrize(
    "configured",
    [
        "",
        "   ",
        "pytest -q | tee out",
        "pytest > log",
        "pytest < in",
        "pytest ; true",
        "pytest &",
        "pytest '-q\n'",
    ],
)
def test_invalid_explicit_commands_are_rejected(tmp_path, configured):
    with pytest.raises(VerifyError):
        resolve_verify_command(configured, tmp_path)


def test_unbalanced_quotes_are_rejected(tmp_path):
    with pytest.raises(VerifyError):
        resolve_verify_command("pytest -k 'unclosed", tmp_path)


# --- detection table -------------------------------------------------------


@pytest.mark.parametrize("marker", ["pytest.ini", "tox.ini", "conftest.py"])
def test_pytest_marker_files_detect_pytest(tmp_path, marker):
    _write(tmp_path / marker)
    assert resolve_verify_command(None, tmp_path).command == "pytest -q"


def test_pytest_marker_and_conftest_are_one_candidate(tmp_path):
    _write(tmp_path / "pytest.ini")
    _write(tmp_path / "conftest.py")
    assert resolve_verify_command(None, tmp_path).command == "pytest -q"


def test_uv_pytest_wins_over_conftest_without_ambiguity(tmp_path):
    _uv_pytest_repo(tmp_path)
    _write(tmp_path / "conftest.py")
    assert resolve_verify_command(None, tmp_path).command == "uv run pytest -q"


def test_pyproject_pytest_without_uv_lock_is_not_a_candidate(tmp_path):
    _write(tmp_path / "pyproject.toml", "[tool.pytest.ini_options]\n")
    with pytest.raises(VerifyError):
        resolve_verify_command(None, tmp_path)


def test_uv_lock_without_pytest_is_not_a_candidate(tmp_path):
    _write(tmp_path / "uv.lock")
    _write(tmp_path / "pyproject.toml", "[project]\nname='x'\n")
    with pytest.raises(VerifyError):
        resolve_verify_command(None, tmp_path)


def test_package_json_test_script(tmp_path):
    _write(
        tmp_path / "package.json",
        json.dumps({"scripts": {"test": "vitest run"}}),
    )
    assert resolve_verify_command(None, tmp_path).command == "npm test"


@pytest.mark.parametrize(
    "package",
    [
        "{",
        "[]",
        '{"scripts": {}}',
        '{"scripts": {"test": "   "}}',
        '{"scripts": {"build": "tsc"}}',
        '{"scripts": "test"}',
    ],
)
def test_package_json_without_usable_test_script_is_not_a_candidate(tmp_path, package):
    _write(tmp_path / "package.json", package)
    with pytest.raises(VerifyError):
        resolve_verify_command(None, tmp_path)


def test_cargo_project(tmp_path):
    _write(tmp_path / "Cargo.toml", "[package]\n")
    assert resolve_verify_command(None, tmp_path).command == "cargo test --quiet"


def test_go_project(tmp_path):
    _write(tmp_path / "go.mod", "module x\n")
    assert resolve_verify_command(None, tmp_path).command == "go test ./..."


def test_makefile_test_target(tmp_path):
    _write(tmp_path / "Makefile", "build:\n\ttrue\n\ntest:\n\tpytest\n")
    cmd = resolve_verify_command(None, tmp_path)
    assert cmd.command == "make test"
    assert cmd.setup is None


def test_makefile_test_target_wins_over_uv_pytest(tmp_path):
    _uv_pytest_repo(tmp_path)
    _write(tmp_path / "Makefile", "test:\n\t$(PYTHON) -m pytest\n")
    assert resolve_verify_command(None, tmp_path).command == "make test"


def test_makefile_test_target_wins_over_another_runner(tmp_path):
    _write(tmp_path / "Cargo.toml", "[package]\n")
    _write(tmp_path / "Makefile", "test:\n\tcargo test --quiet\n")
    assert resolve_verify_command(None, tmp_path).command == "make test"


def test_makefile_target_that_ignores_the_runner_still_wins(tmp_path):
    _write(tmp_path / "Cargo.toml", "[package]\n")
    _write(tmp_path / "Makefile", "test:\n\t./scripts/test.sh\n")
    assert resolve_verify_command(None, tmp_path).command == "make test"


def test_makefile_install_target_is_the_setup_command(tmp_path):
    _write(tmp_path / "Makefile", "install:\n\tuv sync\ntest:\n\tpytest\n")
    cmd = resolve_verify_command(None, tmp_path)
    assert cmd.setup == SetupCommand("make install", ("make", "install"))


def test_configured_make_test_gets_the_install_setup(tmp_path):
    _write(tmp_path / "Makefile", "install:\n\tuv sync\ntest:\n\tpytest\n")
    cmd = resolve_verify_command("make test", tmp_path)
    assert cmd.setup == SetupCommand("make install", ("make", "install"))


def test_install_target_without_make_test_is_not_setup(tmp_path):
    _write(tmp_path / "pytest.ini")
    _write(tmp_path / "Makefile", "install:\n\tuv sync\n")
    cmd = resolve_verify_command(None, tmp_path)
    assert cmd.command == "pytest -q"
    assert cmd.setup is None


@pytest.mark.parametrize(
    "makefile",
    ["build:\n\ttrue\n", "testing:\n\ttrue\n", "# test: not a target\n"],
)
def test_makefile_without_test_target_is_not_a_candidate(tmp_path, makefile):
    _write(tmp_path / "Makefile", makefile)
    with pytest.raises(VerifyError):
        resolve_verify_command(None, tmp_path)


# --- ambiguity reporting ---------------------------------------------------


def test_ambiguous_error_lists_candidates(tmp_path):
    _write(tmp_path / "pytest.ini")
    _write(tmp_path / "Cargo.toml", "[package]\n")
    with pytest.raises(VerifyError) as excinfo:
        resolve_verify_command(None, tmp_path)
    message = str(excinfo.value)
    assert "pytest -q" in message
    assert "cargo test --quiet" in message
    assert excinfo.value.candidates == ("pytest -q", "cargo test --quiet")


def test_no_candidate_error_names_the_repo(tmp_path):
    with pytest.raises(VerifyError) as excinfo:
        resolve_verify_command(None, tmp_path)
    assert str(tmp_path) in str(excinfo.value)
    assert excinfo.value.candidates == ()


def test_python_markers_detect_python(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    assert detect_families(tmp_path) == frozenset({"python"})


def test_node_and_go_markers_union(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts": {"test": "jest"}}')
    (tmp_path / "go.mod").write_text("module x\n")
    assert detect_families(tmp_path) == frozenset({"node", "go"})


def test_package_json_without_test_script_still_detects_node(tmp_path):
    (tmp_path / "package.json").write_text('{"name": "app"}')
    assert detect_families(tmp_path) == frozenset({"node"})


def test_verify_argv_detects_a_family_without_markers(tmp_path):
    assert detect_families(tmp_path, ("cargo", "test")) == frozenset({"rust"})
    assert detect_families(tmp_path, ("./gradlew", "test")) == frozenset({"jvm"})


def test_make_needs_a_test_target(tmp_path):
    (tmp_path / "Makefile").write_text("test:\n\tpytest\n")
    assert "make" in detect_families(tmp_path)


def test_unknown_repo_has_no_family(tmp_path):
    assert detect_families(tmp_path) == frozenset()


def test_family_commands_are_token_prefixes():
    assert FAMILY_COMMANDS["go"] == ("go test", "go vet", "go build")
    assert "yarn" not in FAMILY_COMMANDS["node"]
