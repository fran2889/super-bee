# Configuration loading and schema consistency

Status: accepted (2026-12-05). Supersedes the configuration-schema section of
`2026-11-24-coder-bee-design.md`.

## Intent

Move environment parsing onto `pydantic-settings` and remove the asymmetry
between the global and repo configuration files, while keeping the resolved
`ResolvedConfig` shape and the rules that make resolution correct.

## Decisions

### One vocabulary for both files

Both files select an agent with `agent` (global supplies the default, repo the
override). `default_agent` is removed, not aliased.

Instructions become an explicit layered pair instead of a profile field:

- `instructions` (global, machine-wide guidance);
- `repo_instructions` (repo, project guidance);
- resolved `instructions` is the global text followed by the repo text.

Per-agent instructions are removed from `AgentProfile`. An agent profile is a
model configuration only (`model`, `review_model`).

### The repo may overlay the whole global configuration

The repo may override any global setting:

- `agent`;
- `agents` (partial per-agent overlay of `model`/`review_model`);
- `git_name`, `git_email`, `base_branch`, `workers`, `max_review_rounds`,
  `allowed_commands`, `labels`;
- run-level `model` and `review_model`;
- repo-only `repo_path`, `verify_command`, `repo_instructions`.

Instructions are the one documented exception: `repo_instructions` is additive,
not a replacement for the global `instructions`.

### Catalog overlay

An `agents.<name>` entry in the repo is a partial profile: only keys present in
the file change the global entry, using `model_fields_set`. A repo-only agent
is allowed if the merged profile has a `model`; otherwise resolution fails with
`ConfigError`. Agent names use the same format validation in both files.

### Precedence

```
agent        SUPER_BEE_AGENT > repo.agent > global.agent
profile      global.agents[name] overlaid by repo.agents[name]
model        SUPER_BEE_MODEL > repo.model > profile.model
review_model repo.review_model > profile.review_model > resolved model
instructions global.instructions + repo.repo_instructions
workers      --workers > SUPER_BEE_WORKERS > repo.workers > global.workers
```

`labels` merges per key; `allowed_commands` replaces; `git_name` and
`git_email` must be set together; `verify_command` and `repo_path` are
repo-scope only; the repo file still comes from the resolved base commit via
`load_repo_text`, not the working tree.

## Implementation shape

Two sibling pydantic models, not one flat settings class. A single
`YamlConfigSettingsSource` over both files cannot work because the files have
different schemas and the repo file is usually read from a git object.

- `EnvSettings(BaseSettings)` owns `SUPER_BEE_AGENT`, `SUPER_BEE_MODEL`, and
  `SUPER_BEE_WORKERS` with `env_prefix="SUPER_BEE_"` and `env_ignore_empty`.
  `resolve_config` still accepts an explicit `env` mapping so tests and callers
  are deterministic; the mapping is fed through an `EnvSettingsSource`
  subclass, not hand-parsed.
- File loading uses `YamlConfigSettingsSource` for `load_global` / `load_repo`.
  `load_repo_text` keeps `yaml.safe_load` + `model_validate` because it parses a
  git object's text, not a path.
- `resolve_config` keeps the domain merge: catalog overlay, model fallbacks,
  label merge, git identity pairing, worker/round precedence.
- `.env` loading stays in `cli._load_environment` (`find_dotenv`, no override)
  so exported variables still win; `graph.py` keeps reading `os.environ`.

## Compatibility

This is a deliberate breaking schema change at `0.1.0`:

- `default_agent` → `agent`;
- `agents.<name>.instructions` → top-level `instructions`;
- repo `instructions` → `repo_instructions`.

Unknown or old keys fail with `ConfigError` through `extra="forbid"`.

## Non-goals

- No provider registry, model router, or new default model.
- No change to graph routing, prompts, or review semantics.
- No changes to `.env` discovery beyond continuing to read it before resolution.

## Acceptance

- Existing behavior outside the renamed/moved keys is unchanged.
- Global-only, repo-only, env-only, and CLI-only values resolve as before.
- Repo catalog overlays change only the fields present in the repo file.
- A repo-only agent without a model is a clear `ConfigError`.
- Repo config still comes from the resolved base commit.
- `.env` values do not override exported variables.
- `uv run pytest -q` passes.
