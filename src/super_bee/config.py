"""Configuration models and global/repo/environment resolution.

Two optional YAML files supply configuration: a global file with agent
profiles and portable defaults, and a repo file with overrides. Values are
resolved with the precedence ``CLI flag -> environment -> repo -> global ->
built-in default``.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from super_bee.verify import FAMILY_COMMANDS, Family

PROFILE_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_LABEL_MAX_LENGTH = 50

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

    def merged_with(self, overrides: dict[str, str]) -> LabelSet:
        """Return a new label set with the given per-key overrides applied."""
        return LabelSet.model_validate({**self.model_dump(), **overrides})


class AgentProfile(BaseModel):
    """A named model configuration from the global config."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: NonEmptyString
    review_model: NonEmptyString | None = None
    instructions: str = ""


class GlobalConfig(BaseModel):
    """The portable configuration file shared by every repository."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    default_agent: ProfileName | None = None
    agents: dict[str, AgentProfile] = Field(default_factory=dict)
    git_name: NonEmptyString | None = None
    git_email: NonEmptyString | None = None
    workers: int = Field(default=1, ge=1, le=8)
    max_review_rounds: int = Field(default=2, ge=1, le=5)
    allowed_commands: tuple[CommandPrefix, ...] = DEFAULT_ALLOWED_COMMANDS
    labels: dict[LabelKey, LabelName] = Field(default_factory=dict)
    base_branch: NonEmptyString = "main"

    @field_validator("agents")
    @classmethod
    def _validate_agent_names(
        cls, agents: dict[str, AgentProfile]
    ) -> dict[str, AgentProfile]:
        for name in agents:
            _validate_profile_name(name)
        return agents


class RepoConfig(BaseModel):
    """A repository-local override file; every field is optional."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent: ProfileName | None = None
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
    instructions: str = ""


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


def _model_from_text[ModelT: BaseModel](
    text: str, source: Path, model: type[ModelT]
) -> ModelT:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in config file {source}: {exc}") from exc

    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"config file {source} must contain a mapping of keys")

    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid config file {source}:\n{exc}") from exc


def _load_model[ModelT: BaseModel](path: Path, model: type[ModelT]) -> ModelT:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from exc
    return _model_from_text(text, path, model)


def load_global(path: Path) -> GlobalConfig:
    """Load and validate the global config file."""
    return _load_model(path, GlobalConfig)


def load_repo(path: Path) -> RepoConfig:
    """Load and validate a repository config file."""
    return _load_model(path, RepoConfig)


def load_repo_text(text: str, source: Path | str) -> RepoConfig:
    """Validate repository config text read from a git object rather than disk.

    ``source`` is reported in errors; it is often ``<slug>@<branch>:.super-bee.yml``.
    """
    return _model_from_text(text, Path(str(source)), RepoConfig)


def _env_value(env: Mapping[str, str], key: str) -> str | None:
    value = env.get(key)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _env_int(env: Mapping[str, str], key: str) -> int | None:
    value = _env_value(env, key)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        raise ConfigError(f"{key} must be an integer, got {value!r}") from None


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

    Raises :class:`ConfigError` when no agent profile or model can be
    selected, when the selected profile is unknown, or when an environment
    override is malformed.
    """
    agent_name = (
        _env_value(env, "SUPER_BEE_AGENT")
        or repo_config.agent
        or global_config.default_agent
    )

    profile = None
    if agent_name is not None:
        profile = global_config.agents.get(agent_name)
        if profile is None:
            raise ConfigError(f"unknown agent profile: {agent_name!r}")

    model = (
        _env_value(env, "SUPER_BEE_MODEL")
        or repo_config.model
        or (profile.model if profile is not None else None)
    )
    if model is None:
        raise ConfigError(
            "no agent profile or model configured: set default_agent, "
            "agent/model in the repo config, or SUPER_BEE_AGENT/SUPER_BEE_MODEL"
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
        workers = _env_int(env, "SUPER_BEE_WORKERS")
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

    instructions = "\n\n".join(
        part.strip()
        for part in (
            profile.instructions if profile is not None else "",
            repo_config.instructions,
        )
        if part.strip()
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
) -> tuple[str, ...]:
    """Return the command allowlist for a run.

    An explicit ``allowed_commands`` list always wins. Otherwise detected
    families replace the built-in defaults with their curated prefixes; with no
    detected family the defaults apply. The canonical verify command is always
    permitted as a whole command prefix, so the gate the graph must run is never
    denied and nothing wider is added.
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
    return _augment_with_verify(commands, verify_argv)


def _augment_with_verify(
    commands: Sequence[str], verify_argv: Sequence[str]
) -> tuple[str, ...]:
    """Add the canonical verify command when no prefix already covers it."""
    # Imported lazily: tools imports github, which imports this module.
    from super_bee.tools import CommandPolicy

    prefixes = CommandPolicy.from_commands(commands).allowed_prefixes
    tokens = tuple(verify_argv)
    if any(tokens[: len(prefix)] == prefix for prefix in prefixes):
        return tuple(commands)
    return (*commands, shlex.join(tokens))
