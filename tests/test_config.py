# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

from pathlib import Path

import pytest
from pydantic import ValidationError

from super_bee.config import (
    DEFAULT_ALLOWED_COMMANDS,
    AgentProfile,
    ConfigError,
    GlobalConfig,
    LabelSet,
    RepoConfig,
    ResolvedConfig,
    load_global,
    load_repo,
    resolve_allowed_commands,
    resolve_config,
)


def g(**kw):
    return GlobalConfig(agent="go", agents={"go": AgentProfile(model="m-go")}, **kw)


def test_profile_then_repo_then_env():
    assert (
        resolve_config(global_config=g(), repo_config=RepoConfig(), env={}).model
        == "m-go"
    )
    r = RepoConfig(agent="claude")
    cfg = resolve_config(
        global_config=GlobalConfig(
            agent="go",
            agents={
                "go": AgentProfile(model="m-go"),
                "claude": AgentProfile(model="m-claude"),
            },
        ),
        repo_config=r,
        env={},
    )
    assert cfg.model == "m-claude"
    assert (
        resolve_config(
            global_config=g(),
            repo_config=RepoConfig(model="m-repo"),
            env={"SUPER_BEE_MODEL": "m-env"},
        ).model
        == "m-env"
    )


def test_missing_or_unknown_agent_errors():
    with pytest.raises(ConfigError):
        resolve_config(global_config=GlobalConfig(), repo_config=RepoConfig(), env={})
    with pytest.raises(ConfigError):
        resolve_config(global_config=g(), repo_config=RepoConfig(agent="nope"), env={})


def test_env_agent_wins_over_repo():
    cfg = resolve_config(
        global_config=GlobalConfig(
            agent="go",
            agents={
                "go": AgentProfile(model="m-go"),
                "claude": AgentProfile(model="m-claude"),
            },
        ),
        repo_config=RepoConfig(agent="claude"),
        env={"SUPER_BEE_AGENT": "go"},
    )
    assert cfg.agent_name == "go" and cfg.model == "m-go"


def test_verify_command_is_repo_scope_only(tmp_path):
    p = tmp_path / "config.yml"
    p.write_text("verify_command: pytest\n")
    with pytest.raises(ConfigError):
        load_global(p)


def test_labels_merge_and_commands_replace():
    cfg = resolve_config(
        global_config=g(allowed_commands=["pytest"]),
        repo_config=RepoConfig(labels={"ready": "queue"}, allowed_commands=["npm"]),
        env={},
    )
    assert cfg.labels.ready == "queue"
    assert cfg.labels.failed == "agent:failed"
    assert cfg.allowed_commands == ("npm",)


def test_default_allowed_commands_come_from_tool_defaults():
    cfg = resolve_config(global_config=g(), repo_config=RepoConfig(), env={})
    assert "uv run" in cfg.allowed_commands
    assert "pytest" in cfg.allowed_commands


def test_explicit_empty_allowed_commands_overrides_default():
    cfg = resolve_config(
        global_config=g(), repo_config=RepoConfig(allowed_commands=[]), env={}
    )
    assert cfg.allowed_commands == ()


def test_instructions_concatenate_global_and_repo():
    cfg = resolve_config(
        global_config=GlobalConfig(
            agent="go",
            agents={"go": AgentProfile(model="m")},
            instructions="GLOBAL",
        ),
        repo_config=RepoConfig(repo_instructions="REPO"),
        env={},
    )
    assert cfg.instructions.index("GLOBAL") < cfg.instructions.index("REPO")


def test_repo_agent_overlay_changes_only_present_fields():
    cfg = resolve_config(
        global_config=GlobalConfig(
            agent="go",
            agents={"go": AgentProfile(model="m-global", review_model="r-global")},
        ),
        repo_config=RepoConfig(agents={"go": {"model": "m-repo"}}),
        env={},
    )
    assert cfg.agent_name == "go"
    assert cfg.model == "m-repo"
    assert cfg.review_model == "r-global"


def test_repo_agent_overlay_loads_from_yaml(tmp_path):
    path = tmp_path / "repo.yml"
    path.write_text("agent: go\nagents:\n  go:\n    review_model: r-repo\n")

    cfg = resolve_config(
        global_config=GlobalConfig(
            agents={"go": AgentProfile(model="m", review_model="r-global")}
        ),
        repo_config=load_repo(path),
        env={},
    )
    assert cfg.model == "m"
    assert cfg.review_model == "r-repo"


def test_repo_agent_overlay_can_clear_review_model():
    cfg = resolve_config(
        global_config=GlobalConfig(
            agent="go",
            agents={"go": AgentProfile(model="m-global", review_model="r-global")},
        ),
        repo_config=RepoConfig.model_validate(
            {"agents": {"go": {"review_model": None}}}
        ),
        env={},
    )
    assert cfg.review_model == "m-global"


def test_repo_can_add_an_agent_profile():
    cfg = resolve_config(
        global_config=GlobalConfig(),
        repo_config=RepoConfig(agent="fresh", agents={"fresh": {"model": "m-fresh"}}),
        env={},
    )
    assert cfg.agent_name == "fresh"
    assert cfg.model == "m-fresh"


def test_repo_only_agent_without_a_model_is_an_error():
    with pytest.raises(ConfigError, match="has no model"):
        resolve_config(
            global_config=GlobalConfig(),
            repo_config=RepoConfig(agents={"fresh": {"review_model": "r"}}),
            env={},
        )


def test_repo_run_model_wins_over_the_catalog():
    cfg = resolve_config(
        global_config=GlobalConfig(
            agent="go",
            agents={"go": AgentProfile(model="m-global", review_model="r-global")},
        ),
        repo_config=RepoConfig(model="m-run"),
        env={},
    )
    assert cfg.model == "m-run"
    assert cfg.review_model == "r-global"


def test_old_and_out_of_scope_keys_are_rejected(tmp_path):
    old_global = tmp_path / "old-global.yml"
    old_global.write_text("default_agent: go\n")
    with pytest.raises(ConfigError, match="renamed to agent"):
        load_global(old_global)

    global_repo_key = tmp_path / "global-repo-key.yml"
    global_repo_key.write_text("repo_instructions: nope\n")
    with pytest.raises(ConfigError):
        load_global(global_repo_key)

    repo_profile_key = tmp_path / "repo-profile-key.yml"
    repo_profile_key.write_text("agents:\n  go:\n    instructions: nope\n")
    with pytest.raises(ConfigError, match="top-level instructions"):
        load_repo(repo_profile_key)


def test_default_labels():
    cfg = resolve_config(global_config=g(), repo_config=RepoConfig(), env={})
    assert cfg.labels == LabelSet()
    assert (
        cfg.labels.ready,
        cfg.labels.in_progress,
        cfg.labels.needs_input,
        cfg.labels.review,
        cfg.labels.failed,
    ) == (
        "agent:ready",
        "agent:in-progress",
        "agent:needs-input",
        "agent:review",
        "agent:failed",
    )


def test_generated_label_defaults_and_can_be_overridden():
    assert LabelSet().generated == "agent:generated"
    assert LabelSet().merged_with({"generated": "bot:made"}).generated == "bot:made"


def test_label_set_merged_with():
    labels = LabelSet().merged_with({"in_progress": "doing", "failed": "broken"})
    assert labels.in_progress == "doing"
    assert labels.failed == "broken"
    assert labels.ready == "agent:ready"


def test_global_labels_merge_with_repo_labels():
    cfg = resolve_config(
        global_config=g(labels={"ready": "global-ready", "failed": "global-failed"}),
        repo_config=RepoConfig(labels={"ready": "repo-ready"}),
        env={},
    )
    assert cfg.labels.ready == "repo-ready"
    assert cfg.labels.failed == "global-failed"
    assert cfg.labels.review == "agent:review"


def test_workers_precedence_and_range():
    global_config = g(workers=2)
    assert (
        resolve_config(
            global_config=global_config, repo_config=RepoConfig(), env={}
        ).workers
        == 2
    )
    assert (
        resolve_config(
            global_config=global_config, repo_config=RepoConfig(workers=3), env={}
        ).workers
        == 3
    )
    assert (
        resolve_config(
            global_config=global_config,
            repo_config=RepoConfig(workers=3),
            env={"SUPER_BEE_WORKERS": "4"},
        ).workers
        == 4
    )
    assert (
        resolve_config(
            global_config=global_config,
            repo_config=RepoConfig(workers=3),
            env={"SUPER_BEE_WORKERS": "4"},
            cli_workers=5,
        ).workers
        == 5
    )
    assert (
        resolve_config(global_config=g(), repo_config=RepoConfig(), env={}).workers == 1
    )
    with pytest.raises(ConfigError):
        resolve_config(
            global_config=g(), repo_config=RepoConfig(), env={}, cli_workers=0
        )
    with pytest.raises(ConfigError):
        resolve_config(
            global_config=g(), repo_config=RepoConfig(), env={}, cli_workers=9
        )
    with pytest.raises(ConfigError):
        resolve_config(
            global_config=g(),
            repo_config=RepoConfig(),
            env={"SUPER_BEE_WORKERS": "many"},
        )


def test_repo_path_expands_user():
    cfg = resolve_config(
        global_config=g(),
        repo_config=RepoConfig(repo_path="~/src/widgets"),
        env={},
    )
    assert cfg.repo_path == Path.home() / "src" / "widgets"


def test_review_rounds_precedence_and_default():
    assert (
        resolve_config(
            global_config=g(), repo_config=RepoConfig(), env={}
        ).max_review_rounds
        == 2
    )
    assert (
        resolve_config(
            global_config=g(max_review_rounds=4), repo_config=RepoConfig(), env={}
        ).max_review_rounds
        == 4
    )
    assert (
        resolve_config(
            global_config=g(max_review_rounds=4),
            repo_config=RepoConfig(max_review_rounds=1),
            env={},
        ).max_review_rounds
        == 1
    )
    with pytest.raises(ValidationError):
        RepoConfig(max_review_rounds=6)


def test_base_branch_precedence_and_default():
    assert (
        resolve_config(global_config=g(), repo_config=RepoConfig(), env={}).base_branch
        == "main"
    )
    assert (
        resolve_config(
            global_config=g(base_branch="develop"), repo_config=RepoConfig(), env={}
        ).base_branch
        == "develop"
    )
    assert (
        resolve_config(
            global_config=g(base_branch="develop"),
            repo_config=RepoConfig(base_branch="trunk"),
            env={},
        ).base_branch
        == "trunk"
    )


def test_review_model_defaults_and_overrides():
    profile = AgentProfile(model="m", review_model="r-profile")
    cfg = resolve_config(
        global_config=GlobalConfig(agent="go", agents={"go": profile}),
        repo_config=RepoConfig(),
        env={},
    )
    assert cfg.review_model == "r-profile"
    assert (
        resolve_config(global_config=g(), repo_config=RepoConfig(), env={}).review_model
        == "m-go"
    )
    cfg = resolve_config(
        global_config=GlobalConfig(agent="go", agents={"go": profile}),
        repo_config=RepoConfig(review_model="r-repo"),
        env={},
    )
    assert cfg.review_model == "r-repo"
    cfg = resolve_config(
        global_config=GlobalConfig(agent="go", agents={"go": profile}),
        repo_config=RepoConfig(),
        env={"SUPER_BEE_MODEL": "m-env"},
    )
    assert cfg.model == "m-env"
    assert cfg.review_model == "r-profile"


def test_repo_model_without_agent_profile():
    cfg = resolve_config(
        global_config=GlobalConfig(), repo_config=RepoConfig(model="m-repo"), env={}
    )
    assert cfg.agent_name is None
    assert cfg.model == "m-repo"
    assert cfg.review_model == "m-repo"


def test_repo_fields_pass_through(tmp_path):
    repo_path = tmp_path / "checkout"
    global_path = tmp_path / "global.yml"
    repo_config_path = tmp_path / "repo.yml"
    cfg = resolve_config(
        global_config=g(),
        repo_config=RepoConfig(repo_path=repo_path, verify_command="uv run pytest -q"),
        env={},
        global_config_path=global_path,
        repo_config_path=repo_config_path,
    )
    assert cfg.repo_path == repo_path
    assert cfg.verify_command == "uv run pytest -q"
    assert cfg.global_config_path == global_path
    assert cfg.repo_config_path == repo_config_path


def test_empty_env_values_are_ignored():
    cfg = resolve_config(
        global_config=g(),
        repo_config=RepoConfig(),
        env={
            "SUPER_BEE_MODEL": "",
            "SUPER_BEE_WORKERS": "",
            "SUPER_BEE_AGENT": "   ",
        },
    )
    assert cfg.model == "m-go"
    assert cfg.workers == 1
    assert cfg.agent_name == "go"

    cfg = resolve_config(
        global_config=g(),
        repo_config=RepoConfig(),
        env={"SUPER_BEE_WORKERS": "   "},
    )
    assert cfg.workers == 1


def test_instructions_are_empty_when_unset():
    assert (
        resolve_config(global_config=g(), repo_config=RepoConfig(), env={}).instructions
        == ""
    )


def test_load_global_and_repo(tmp_path):
    global_path = tmp_path / "config.yml"
    global_path.write_text(
        "agent: go\n"
        "agents:\n"
        "  go:\n"
        "    model: m-go\n"
        "    review_model: r-go\n"
        "instructions: |\n"
        "  Prefer small commits.\n"
        "workers: 2\n"
        "labels:\n"
        "  ready: queue\n"
    )
    global_config = load_global(global_path)
    assert global_config.agent == "go"
    assert global_config.agents["go"].review_model == "r-go"
    assert global_config.instructions.strip() == "Prefer small commits."
    assert global_config.workers == 2
    assert global_config.labels == {"ready": "queue"}

    repo_path = tmp_path / ".super-bee.yml"
    repo_path.write_text(
        "agent: go\n"
        "base_branch: develop\n"
        "verify_command: uv run pytest -q\n"
        'allowed_commands: ["uv run"]\n'
    )
    repo_config = load_repo(repo_path)
    assert repo_config.agent == "go"
    assert repo_config.base_branch == "develop"
    assert repo_config.verify_command == "uv run pytest -q"
    assert repo_config.allowed_commands == ("uv run",)


def test_load_empty_file_uses_defaults(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("")
    assert load_global(path) == GlobalConfig()


def test_load_rejects_unknown_keys(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("workers: 2\nunknown_key: true\n")
    with pytest.raises(ConfigError):
        load_global(path)

    repo_path = tmp_path / "repo.yml"
    repo_path.write_text("instructions: global-only\n")
    with pytest.raises(ConfigError, match="renamed to repo_instructions"):
        load_repo(repo_path)


def test_load_rejects_invalid_profile_name(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("agents:\n  Bad_Name:\n    model: m\n")
    with pytest.raises(ConfigError):
        load_global(path)


def test_load_rejects_invalid_labels(tmp_path):
    unknown_key = tmp_path / "unknown.yml"
    unknown_key.write_text("labels:\n  done: agent:done\n")
    with pytest.raises(ConfigError):
        load_global(unknown_key)

    empty_value = tmp_path / "empty.yml"
    empty_value.write_text('labels:\n  ready: ""\n')
    with pytest.raises(ConfigError):
        load_global(empty_value)

    too_long = tmp_path / "long.yml"
    too_long.write_text(f"labels:\n  ready: {'x' * 51}\n")
    with pytest.raises(ConfigError):
        load_global(too_long)


def test_invalid_agent_selector_rejected():
    with pytest.raises(ValidationError):
        GlobalConfig(agent="Bad_Name")
    with pytest.raises(ValidationError):
        RepoConfig(agent="")


def test_load_missing_or_invalid_file_is_config_error(tmp_path):
    with pytest.raises(ConfigError):
        load_global(tmp_path / "missing.yml")

    path = tmp_path / "bad.yml"
    path.write_text("- just\n- a list\n")
    with pytest.raises(ConfigError):
        load_global(path)


def test_git_identity_resolves_and_requires_both_fields():
    cfg = resolve_config(
        global_config=GlobalConfig(
            agent="go",
            agents={"go": AgentProfile(model="m")},
            git_name="Global Name",
            git_email="global@example.com",
        ),
        repo_config=RepoConfig(git_email="repo@example.com"),
        env={},
    )
    assert cfg.git_name == "Global Name"
    assert cfg.git_email == "repo@example.com"

    with pytest.raises(ConfigError):
        resolve_config(
            global_config=GlobalConfig(
                agent="go",
                agents={"go": AgentProfile(model="m")},
                git_name="Only Name",
            ),
            repo_config=RepoConfig(),
            env={},
        )


def _resolved(commands, *, explicit):
    return ResolvedConfig(
        model="a:b",
        review_model="a:b",
        allowed_commands=commands,
        allowed_commands_explicit=explicit,
    )


def test_explicit_commands_win_over_detected_families():
    config = _resolved(("custom test",), explicit=True)
    assert resolve_allowed_commands(
        config, frozenset({"rust"}), ("custom", "test")
    ) == ("custom test",)


def test_detected_families_replace_the_defaults():
    config = _resolved(DEFAULT_ALLOWED_COMMANDS, explicit=False)
    commands = resolve_allowed_commands(config, frozenset({"go"}), ("go", "test"))
    assert commands == ("go test", "go vet", "go build")


def test_no_family_falls_back_to_the_defaults():
    config = _resolved(DEFAULT_ALLOWED_COMMANDS, explicit=False)
    assert resolve_allowed_commands(config, frozenset(), ("pytest", "-q")) == (
        *DEFAULT_ALLOWED_COMMANDS,
    )


def test_no_family_with_a_direct_config_falls_back_to_defaults():
    config = ResolvedConfig(model="a:b", review_model="a:b")
    assert resolve_allowed_commands(config, frozenset(), ("pytest", "-q")) == (
        *DEFAULT_ALLOWED_COMMANDS,
    )


def test_verify_command_is_appended_whole_when_not_covered():
    config = _resolved(("pytest",), explicit=True)
    assert resolve_allowed_commands(config, frozenset(), ("tool", "--check")) == (
        "pytest",
        "tool --check",
    )


def test_setup_command_is_appended_whole_when_not_covered():
    config = _resolved(("pytest",), explicit=True)
    assert resolve_allowed_commands(
        config, frozenset(), ("make", "test"), ("make", "install")
    ) == (
        "pytest",
        "make test",
        "make install",
    )


def test_setup_command_is_covered_by_a_make_prefix():
    config = _resolved(("make",), explicit=True)
    assert resolve_allowed_commands(
        config, frozenset(), ("make", "test"), ("make", "install")
    ) == ("make",)


def test_mvn_verify_command_does_not_add_a_bare_mvn_prefix():
    from super_bee.tools import CommandPolicy, CommandRejected

    config = _resolved(("pytest",), explicit=True)
    commands = resolve_allowed_commands(config, frozenset(), ("mvn", "test"))

    assert "mvn test" in commands
    assert "mvn" not in commands
    policy = CommandPolicy.from_commands(commands)
    policy.validate(("mvn", "test"))
    with pytest.raises(CommandRejected):
        policy.validate(("mvn", "deploy"))


def test_npx_verify_command_does_not_add_a_bare_npx_prefix():
    config = _resolved(("pytest",), explicit=True)
    commands = resolve_allowed_commands(config, frozenset(), ("npx", "jest"))

    assert "npx jest" in commands
    assert "npx" not in commands


def test_allowed_commands_explicitness_is_recorded():
    assert (
        resolve_config(
            global_config=g(), repo_config=RepoConfig(), env={}
        ).allowed_commands_explicit
        is False
    )
    assert (
        resolve_config(
            global_config=g(allowed_commands=["pytest"]),
            repo_config=RepoConfig(),
            env={},
        ).allowed_commands_explicit
        is True
    )
    assert (
        resolve_config(
            global_config=g(),
            repo_config=RepoConfig(allowed_commands=[]),
            env={},
        ).allowed_commands_explicit
        is True
    )
