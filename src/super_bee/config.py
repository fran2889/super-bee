# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Configuration models and global/repo/environment resolution.

Two optional YAML files supply configuration: a global file with agent profiles
and portable defaults, and a repo file with overrides plus repo-specific
settings. Values are resolved with the precedence ``CLI flag -> environment ->
repo -> global -> built-in default``.

Environment values come from :mod:`pydantic_settings`; the YAML files keep
separate schemas because the repo file is normally read from a git object and
may only partially override the global agent catalog.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    SettingsConfigDict,
)
from pydantic_settings.sources import YamlConfigSettingsSource
from pydantic_settings.sources.utils import parse_env_vars

from super_bee.verify import FAMILY_COMMANDS, Family

PROFILE_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_LABEL_MAX_LENGTH = 50
_LABEL_DESCRIPTION_MAX_LENGTH = 100
_LABEL_COLOR_PATTERN = re.compile(r"^[0-9a-f]{6}$")

DEFAULT_ALLOWED_COMMANDS = (
    "uv run",
    "uv sync",
    "pytest",
    "python -m pytest",
    "npm test",
    "npm run",
    "pnpm test",
    "pnpm run",
    "yarn test",
    "yarn run",
    "cargo test",
    "go test",
    "make",
    "ruff",
    "mypy",
    "./scripts/verify.sh",
)

LabelKey = Literal[
    "ready", "in_progress", "needs_input", "review", "failed", "generated"
]


class ConfigError(ValueError):
    """Raised when configuration is unreadable, invalid, or under-specified."""


def _validate_label(value: str) -> str:
    if not value:
        raise ValueError("label must not be empty")
    if len(value) > _LABEL_MAX_LENGTH:
        raise ValueError(f"label must be at most {_LABEL_MAX_LENGTH} characters")
    if "\n" in value or "\r" in value:
        raise ValueError("label must be a single line")
    return value


def _validate_label_color(value: str) -> str:
    if _LABEL_COLOR_PATTERN.fullmatch(value) is None:
        raise ValueError("label color must be six hexadecimal characters without '#'")
    return value


def _validate_label_description(value: str) -> str:
    if len(value) > _LABEL_DESCRIPTION_MAX_LENGTH:
        raise ValueError(
            "label description must be at most "
            f"{_LABEL_DESCRIPTION_MAX_LENGTH} characters"
        )
    if "\n" in value or "\r" in value:
        raise ValueError("label description must be a single line")
    return value


def _validate_command_prefix(value: str) -> str:
    if not value.strip():
        raise ValueError("command prefix must not be empty")
    if "\n" in value or "\r" in value:
        raise ValueError("command prefix must be a single line")
    return value


def _validate_non_empty(value: str) -> str:
    if not value.strip():
        raise ValueError("value must not be empty")
    return value


def _validate_profile_name(value: str) -> str:
    if PROFILE_NAME_PATTERN.fullmatch(value) is None:
        raise ValueError(
            f"invalid agent profile name {value!r}: must match ^[a-z0-9][a-z0-9-]*$"
        )
    return value


LabelName = Annotated[str, AfterValidator(_validate_label)]
LabelColor = Annotated[str, AfterValidator(_validate_label_color)]
LabelDescription = Annotated[str, AfterValidator(_validate_label_description)]
CommandPrefix = Annotated[str, AfterValidator(_validate_command_prefix)]
NonEmptyString = Annotated[str, AfterValidator(_validate_non_empty)]
ProfileName = Annotated[str, AfterValidator(_validate_profile_name)]


class LabelSet(BaseModel):
    """The GitHub labels super-bee applies during a run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ready: LabelName = "agent:ready"
    in_progress: LabelName = "agent:in-progress"
    needs_input: LabelName = "agent:needs-input"
    review: LabelName = "agent:review"
    failed: LabelName = "agent:failed"
    generated: LabelName = "agent:generated"

    def merged_with(self, overrides: Mapping[LabelKey, str]) -> LabelSet:
        """Return a new label set with the given per-key overrides applied."""
        return LabelSet.model_validate({**self.model_dump(), **overrides})


class LabelStyle(BaseModel):
    """The color and description super-bee gives a label on GitHub."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    color: LabelColor
    description: LabelDescription


# Styles are keyed by label name, not by the role that points at it: a renamed
# label must not silently inherit the style of whichever role uses it.
LABEL_STYLES: dict[str, LabelStyle] = {
    "agent:ready": LabelStyle(
        color="0e8a16",
        description="Queued for super-bee repository mode.",
    ),
    "agent:in-progress": LabelStyle(
        color="fbca04",
        description=(
            "Claimed by a super-bee run and assigned to the authenticated account."
        ),
    ),
    "agent:needs-input": LabelStyle(
        color="d93f0b",
        description="Paused by super-bee until a human answers the open question.",
    ),
    "agent:review": LabelStyle(
        color="1d76db",
        description=(
            "super-bee opened a pull request and is waiting for human review."
        ),
    ),
    "agent:failed": LabelStyle(
        color="b60205",
        description="A super-bee run failed and needs attention.",
    ),
    "agent:generated": LabelStyle(
        color="5319e7",
        description=(
            "Applied to pull requests created by super-bee; "
            "excluded from style examples."
        ),
    ),
}

FALLBACK_LABEL_STYLE = LabelStyle(color="ededed", description="")


class _AgentEntry(BaseModel):
    """Shared validation for an agent profile or repo overlay."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _reject_instructions(cls, data: object) -> object:
        if isinstance(data, dict) and "instructions" in data:
            raise ValueError(
                "agent instructions moved to the top-level instructions key"
            )
        return data


class AgentProfile(_AgentEntry):
    """A named model configuration from the global config."""

    model: NonEmptyString
    review_model: NonEmptyString | None = None


class AgentOverride(_AgentEntry):
    """A partial agent profile read from the repo config."""

    model: NonEmptyString | None = None
    review_model: NonEmptyString | None = None


def _validate_agent_names[ProfileT](
    agents: dict[str, ProfileT],
) -> dict[str, ProfileT]:
    for name in agents:
        _validate_profile_name(name)
    return agents


class GlobalConfig(BaseModel):
    """The portable configuration file shared by every repository."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent: ProfileName | None = None
    agents: dict[str, AgentProfile] = Field(default_factory=dict)
    instructions: str = ""
    git_name: NonEmptyString | None = None
    git_email: NonEmptyString | None = None
    workers: int = Field(default=1, ge=1, le=8)
    max_review_rounds: int = Field(default=2, ge=1, le=5)
    allowed_commands: tuple[CommandPrefix, ...] = DEFAULT_ALLOWED_COMMANDS
    labels: dict[LabelKey, LabelName] = Field(default_factory=dict)
    base_branch: NonEmptyString = "main"

    @model_validator(mode="before")
    @classmethod
    def _reject_default_agent(cls, data: object) -> object:
        if isinstance(data, dict) and "default_agent" in data:
            raise ValueError("default_agent was renamed to agent")
        return data

    @field_validator("agents")
    @classmethod
    def _validate_agent_names(
        cls, agents: dict[str, AgentProfile]
    ) -> dict[str, AgentProfile]:
        return _validate_agent_names(agents)


class RepoConfig(BaseModel):
    """A repository-local override file; every field is optional."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent: ProfileName | None = None
    agents: dict[str, AgentOverride] = Field(default_factory=dict)
    model: NonEmptyString | None = None
    review_model: NonEmptyString | None = None
    git_name: NonEmptyString | None = None
    git_email: NonEmptyString | None = None
    base_branch: NonEmptyString | None = None
    repo_path: Path | None = None
    verify_command: NonEmptyString | None = None
    allowed_commands: tuple[CommandPrefix, ...] | None = None
    max_review_rounds: int | None = Field(default=None, ge=1, le=5)
    workers: int | None = Field(default=None, ge=1, le=8)
    labels: dict[LabelKey, LabelName] = Field(default_factory=dict)
    repo_instructions: str = ""

    @model_validator(mode="before")
    @classmethod
    def _reject_instructions(cls, data: object) -> object:
        if isinstance(data, dict) and "instructions" in data:
            raise ValueError("repo instructions were renamed to repo_instructions")
        return data

    @field_validator("agents")
    @classmethod
    def _validate_agent_names(
        cls, agents: dict[str, AgentOverride]
    ) -> dict[str, AgentOverride]:
        return _validate_agent_names(agents)


class EnvSettings(BaseSettings):
    """The ``SUPER_BEE_*`` process environment."""

    model_config = SettingsConfigDict(
        env_prefix="SUPER_BEE_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
    )

    agent: NonEmptyString | None = None
    model: NonEmptyString | None = None
    workers: int | None = Field(default=None, ge=1, le=8)

    @field_validator("agent", "model", "workers", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value


class _MappingEnvSource(EnvSettingsSource):
    """Read ``SUPER_BEE_*`` values from an explicit mapping.

    The settings class still owns prefix handling, blank filtering, and
    validation; this source only replaces ``os.environ`` as the input.
    """

    def __init__(self, settings_cls: type[EnvSettings], env: Mapping[str, str]) -> None:
        self._explicit_env = env
        super().__init__(settings_cls)

    def _load_env_vars(self) -> Mapping[str, str | None]:
        return parse_env_vars(
            self._explicit_env,
            self.case_sensitive,
            self.env_ignore_empty,
            self.env_parse_none_str,
        )


class ResolvedConfig(BaseModel):
    """Configuration after merging global, repo, environment, and CLI values."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent_name: str | None = None
    model: NonEmptyString
    review_model: NonEmptyString
    git_name: NonEmptyString | None = None
    git_email: NonEmptyString | None = None
    base_branch: NonEmptyString = "main"
    repo_path: Path | None = None
    verify_command: str | None = None
    allowed_commands: tuple[CommandPrefix, ...] = ()
    allowed_commands_explicit: bool = False
    max_review_rounds: int = Field(default=2, ge=1, le=5)
    workers: int = Field(default=1, ge=1, le=8)
    labels: LabelSet = Field(default_factory=LabelSet)
    instructions: str = ""
    global_config_path: Path | None = None
    repo_config_path: Path | None = None


def _validated[ModelT: BaseModel](
    data: object, source: Path, model: type[ModelT]
) -> ModelT:
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"config file {source} must contain a mapping of keys")

    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid config file {source}:\n{exc}") from exc


def _model_from_text[ModelT: BaseModel](
    text: str, source: Path, model: type[ModelT]
) -> ModelT:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in config file {source}: {exc}") from exc
    return _validated(data, source, model)


def _load_model[ModelT: BaseModel](path: Path, model: type[ModelT]) -> ModelT:
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"cannot read config file {path}: file does not exist")
    try:
        # YamlConfigSettingsSource is typed for BaseSettings, but the loader only
        # needs a pydantic model; GlobalConfig and RepoConfig are BaseModel.
        source = cast(Any, YamlConfigSettingsSource)(model, yaml_file=path)
        data = source.yaml_data
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in config file {path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from exc
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"config file {path} must contain a mapping of keys") from exc
    return _validated(data, path, model)


def load_global(path: Path) -> GlobalConfig:
    """Load and validate the global config file."""
    return _load_model(path, GlobalConfig)


def load_repo(path: Path) -> RepoConfig:
    """Load and validate a repository config file."""
    return _load_model(path, RepoConfig)


def load_repo_text(text: str, source: Path | str) -> RepoConfig:
    """Validate repository config text read from a git object rather than disk.

    ``source`` is reported in errors; it is often ``<slug>@<branch>:.super-
    bee.yml``.
    """
    return _model_from_text(text, Path(str(source)), RepoConfig)


def _env_settings(env: Mapping[str, str]) -> EnvSettings:
    source = _MappingEnvSource(EnvSettings, env)
    try:
        # pydantic-settings accepts _build_sources at runtime but omits it from
        # the public __init__ signature.
        return EnvSettings(**cast(Any, {"_build_sources": ((source,), {})}))
    except ValidationError as exc:
        raise ConfigError(f"invalid environment configuration:\n{exc}") from exc


def _merged_agents(
    global_config: GlobalConfig, repo_config: RepoConfig
) -> dict[str, AgentProfile]:
    """Overlay repo agent entries onto the global catalog, field by field."""
    merged = dict(global_config.agents)
    for name, override in repo_config.agents.items():
        base = merged.get(name)
        data: dict[str, Any] = base.model_dump() if base is not None else {}
        for field in override.model_fields_set:
            data[field] = getattr(override, field)
        if not data.get("model"):
            raise ConfigError(
                f"agent profile {name!r} has no model: set agents.{name}.model "
                "in the repo config or define the profile in the global config"
            )
        try:
            merged[name] = AgentProfile.model_validate(data)
        except ValidationError as exc:
            raise ConfigError(f"invalid agent profile {name!r}:\n{exc}") from exc
    return merged


def _join_instructions(*parts: str) -> str:
    return "\n\n".join(part.strip() for part in parts if part.strip())


def resolve_config(
    *,
    global_config: GlobalConfig,
    repo_config: RepoConfig,
    env: Mapping[str, str],
    cli_workers: int | None = None,
    global_config_path: Path | None = None,
    repo_config_path: Path | None = None,
) -> ResolvedConfig:
    """Merge global, repo, environment, and CLI configuration.

    Raises :class:`ConfigError` when no agent profile or model can be selected,
    when the selected profile is unknown, or when an environment override is
    malformed.
    """
    env_config = _env_settings(env)
    catalog = _merged_agents(global_config, repo_config)

    agent_name = env_config.agent or repo_config.agent or global_config.agent

    profile = None
    if agent_name is not None:
        profile = catalog.get(agent_name)
        if profile is None:
            raise ConfigError(f"unknown agent profile: {agent_name!r}")

    model = (
        env_config.model
        or repo_config.model
        or (profile.model if profile is not None else None)
    )
    if model is None:
        raise ConfigError(
            "no agent profile or model configured: set agent, "
            "agents.<name>.model, or model in the repo config, or "
            "SUPER_BEE_AGENT/SUPER_BEE_MODEL"
        )

    review_model = (
        repo_config.review_model
        or (profile.review_model if profile is not None else None)
        or model
    )

    git_name = repo_config.git_name or global_config.git_name
    git_email = repo_config.git_email or global_config.git_email
    if (git_name is None) != (git_email is None):
        raise ConfigError("git_name and git_email must be configured together")

    workers = cli_workers
    if workers is None:
        workers = env_config.workers
    if workers is None:
        workers = repo_config.workers
    if workers is None:
        workers = global_config.workers

    max_review_rounds = repo_config.max_review_rounds
    if max_review_rounds is None:
        max_review_rounds = global_config.max_review_rounds

    allowed_commands = (
        repo_config.allowed_commands
        if repo_config.allowed_commands is not None
        else global_config.allowed_commands
    )
    allowed_commands_explicit = (
        repo_config.allowed_commands is not None
        or "allowed_commands" in global_config.model_fields_set
    )

    labels = (
        LabelSet().merged_with(global_config.labels).merged_with(repo_config.labels)
    )

    instructions = _join_instructions(
        global_config.instructions, repo_config.repo_instructions
    )

    repo_path = repo_config.repo_path
    if repo_path is not None:
        repo_path = repo_path.expanduser()

    try:
        return ResolvedConfig(
            agent_name=agent_name,
            model=model,
            review_model=review_model,
            git_name=git_name,
            git_email=git_email,
            base_branch=repo_config.base_branch or global_config.base_branch,
            repo_path=repo_path,
            verify_command=repo_config.verify_command,
            allowed_commands=allowed_commands,
            allowed_commands_explicit=allowed_commands_explicit,
            max_review_rounds=max_review_rounds,
            workers=workers,
            labels=labels,
            instructions=instructions,
            global_config_path=global_config_path,
            repo_config_path=repo_config_path,
        )
    except ValidationError as exc:
        raise ConfigError(f"invalid resolved configuration:\n{exc}") from exc


def resolve_allowed_commands(
    config: ResolvedConfig,
    families: frozenset[Family],
    verify_argv: Sequence[str],
    setup_argv: Sequence[str] = (),
) -> tuple[str, ...]:
    """Return the command allowlist for a run.

    An explicit ``allowed_commands`` list always wins. Otherwise detected
    families replace the built-in defaults with their curated prefixes; with no
    detected family the defaults apply. The canonical verify and setup commands
    are always permitted as whole command prefixes, so the gate the graph must
    run is never denied and nothing wider is added.
    """
    if config.allowed_commands_explicit:
        commands = config.allowed_commands
    elif families:
        commands = tuple(
            command
            for family in sorted(families)
            for command in FAMILY_COMMANDS[family]
        )
    else:
        commands = config.allowed_commands or DEFAULT_ALLOWED_COMMANDS
    return _augment_with_verify(commands, verify_argv, setup_argv)


def _augment_with_verify(
    commands: Sequence[str],
    verify_argv: Sequence[str],
    setup_argv: Sequence[str] = (),
) -> tuple[str, ...]:
    """Add the canonical verify and setup commands when no prefix covers them."""
    # Imported lazily: tools imports github, which imports this module.
    from super_bee.tools import CommandPolicy

    prefixes = CommandPolicy.from_commands(commands).allowed_prefixes
    result = list(commands)
    for argv in (verify_argv, setup_argv):
        tokens = tuple(argv)
        if not tokens:
            continue
        if any(tokens[: len(prefix)] == prefix for prefix in prefixes):
            continue
        result.append(shlex.join(tokens))
    return tuple(result)
