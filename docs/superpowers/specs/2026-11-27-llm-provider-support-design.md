# LLM provider support: design

Date: 2026-11-27 Status: approved

## Intent

coder-bee documents `provider:model` specs but only declares `langchain-openai`
in `pyproject.toml`. The README example uses `anthropic:...`, and `deepagents`
happens to install the Anthropic and Google integrations transitively, so
support currently depends on another package's dependency list. Make Anthropic,
Google Gemini, OpenAI, and OpenCode Go explicit, first-class providers, and fail
before a run starts when the configured model cannot do what the agent needs.

## Why

- Every Deep Agent phase needs tool calling; naming, brainstorming, and review
  need structured output.
- `init_chat_model` already routes `provider:model` to the right integration
  package. The missing pieces are packaging, a clear install error, and a
  capability check.
- `deepagents 0.7.41` already hard-depends on `langchain-anthropic` and
  `langchain-google-genai`, so declaring both explicitly adds no install size
  today. It stops coder-bee's documented support from depending on a transitive
  dependency.
- The README's Anthropic example currently fails on a plain `uv sync` if
  `deepagents` ever drops either package.

## Goals

- `anthropic:...`, `google_genai:...`, `openai:...`, and `opencode-go/...` work
  after a plain `uv sync` from the checkout.
- A missing provider integration package produces an actionable configuration
  error naming the package and install command.
- A model whose profile explicitly says `tool_calling: false` is rejected before
  claiming, label changes, or worktree creation. Configuration is resolved while
  the repository lock is already held, so the check runs inside that lock.
- OpenCode Go behavior is unchanged: base URL, session header, user agent, API
  key.
- Tests and docs cover all four providers.

## Non-goals

- LiteLLM or another universal router.
- A generic provider registry or arbitrary `base_url` config. The OpenCode Go
  shim stays a special case.
- Choosing a default model or provider.
- Network smoke tests against provider APIs.
- Supporting providers beyond these four now. The error path should still be
  clear for them.

## Anti-goals

- Relying on a transitive dependency for a documented provider.
- Failing mid-run because the model cannot call tools.
- Silently falling back to another provider or model.
- Rejecting a model whose profile is unknown, such as OpenCode Go, just because
  `profile` is `None`.

## Constraints

- Python 3.12, LangChain 1.5.2. Model profiles require `langchain>=1.1`.
- `google_genai` is the provider prefix. `google:` is not valid and `gemini:`
  infers Vertex AI, so docs and tests must use `google_genai:`.
- `init_chat_model` infers the provider from the prefix and requires the
  matching integration package.
- OpenCode Go constructs `ChatOpenAI` directly and has no profile
  (`profile is None`), so capability checks only fail on an explicit `False`.
- `init_chat_model` already defaults to `max_retries=6`; no extra retry layer is
  added.

## Approaches

**A. Optional extras per provider.** `coder-bee[anthropic]`, `[google]`,
`[all]`. Rejected: it saves no install size because `deepagents` already
installs both packages, and a plain `uv sync` still leaves the README example
broken until the user discovers the extra.

**B. Explicit provider dependencies plus fail-fast checks (chosen).** Declare
the integration packages in coder-bee's own metadata, keep `init_chat_model`
routing, and validate the model before a run. Zero added install size today,
support is guaranteed by coder-bee, and the code stays small.

**C. LiteLLM universal router.** Rejected: large dependency, an extra
translation layer around tool calls and structured output, and unnecessary for
four known providers.

## Design

### 1. Dependencies

Add to `[project].dependencies`:

```toml
"langchain-anthropic",
"langchain-google-genai",
```

Keep `"langchain-openai"`. No optional extras.

### 2. Model construction (`models.py`)

- Keep `normalize_model_spec` and the `opencode-go/` and `opencode-go:`
  handling.
- For every other spec, call `init_chat_model(spec)` as today.
- Wrap `ImportError` in `ModelConfigError` with the provider, the integration
  package, and an install hint. Use a small map for known providers
  (`anthropic`, `google_genai`, `openai`, `groq`, `bedrock`, ...); fall back to
  the original message when unknown.
- Extend `build_chat_model` with capability requirements:

```python
build_chat_model(
    spec,
    *,
    session_id,
    environ=None,
    needs_tools=True,
    needs_structured_output=False,
)
```

After construction, read `getattr(model, "profile", None)`:

- if it is a mapping and `tool_calling is False`, raise when `needs_tools`;
- if it is a mapping and both `tool_calling` and `structured_output` are
  `False`, raise when `needs_structured_output`;
- a missing or `None` profile passes.
- Make `ModelConfigError` a configuration error so the CLI reports it as invalid
  input (exit 2), not a runtime failure (exit 1).

### 3. Where the check runs

- `cli._resolve` validates `config.model` (tools) and `config.review_model`
  (structured output) after configuration is resolved and before claiming,
  labels, or a worktree. It uses a preflight session id. The repository lock
  already covers config resolution, so the check runs inside it.
- `graph._services_from_configurable` validates the same way for `langgraph dev`
  or a direct graph run.
- `DeepAgentBackend` builds phase models with the same requirements: agent
  phases need tools; review needs structured output.
- `--dry-run` therefore also surfaces an invalid model.

### 4. Config surface

| Provider      | Prefix                           | Integration              | Environment         |
| ------------- | -------------------------------- | ------------------------ | ------------------- |
| Anthropic     | `anthropic:`                     | `langchain-anthropic`    | `ANTHROPIC_API_KEY` |
| Google Gemini | `google_genai:`                  | `langchain-google-genai` | `GOOGLE_API_KEY`    |
| OpenAI        | `openai:`                        | `langchain-openai`       | `OPENAI_API_KEY`    |
| OpenCode Go   | `opencode-go/` or `opencode-go:` | built in                 | `OPENCODE_API_KEY`  |

Examples:

```yaml
model: anthropic:claude-sonnet-4-6
# model: google_genai:gemini-2.5-pro
# model: openai:gpt-5.1
# model: opencode-go/kimi-k3
```

There is still no default model.

### 5. Tests

- Keep the existing OpenCode Go tests.
- Parametrized delegation for the three native providers; assert
  `ChatAnthropic`, `ChatGoogleGenerativeAI`, and `ChatOpenAI` with dummy keys.
- `ImportError` mapping to `ModelConfigError` with the package and install hint.
- Capability checks: `tool_calling: false`, both capabilities false,
  `profile is None`, and a healthy profile.
- A CLI test that an invalid model exits 2 before the repository is touched.
- A packaging test that the three integration packages are declared, so support
  cannot silently fall back to a transitive dependency.

### 6. Docs

- README: provider table, the `google_genai:` prefix, and the install story.
- `.env.example`: keep the existing keys; align comments with the table.
- This design doc.

## Delivery

One PR. The other proposed changes — `ghapi`, `pydantic-settings`, skills
packaging, and the small cleanups — are separate PRs and are not part of this
design.

## What's left to the builder

- Exact error wording, and whether `ModelConfigError` subclasses `ConfigError`
  or is added to the CLI's configuration-error tuple.
- Whether preflight constructs real model objects or uses a cheap constructor;
  either is fine, and neither makes a network call.
- Test placement (`test_models.py` vs `test_cli.py`) and whether native-provider
  tests use real classes or mocks.
- README wording.
