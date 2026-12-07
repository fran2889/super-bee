# LLM Provider Support Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Anthropic, Google Gemini, OpenAI, and OpenCode Go explicit,
first-class model providers, with a clear configuration error when a provider
package or a required model capability is missing.

**Architecture:** Keep `init_chat_model` as the provider router and the existing
`ChatOpenAI` shim for OpenCode Go. Declare the provider integrations as direct
dependencies, wrap provider import failures in `ModelConfigError`, add
capability checks against `model.profile`, and call one `validate_models`
preflight from both the CLI and the direct graph entry point.

**Tech Stack:** Python 3.12, LangChain 1.5.2, `langchain-anthropic`,
`langchain-google-genai`, `langchain-openai`, pytest.

**Spec:** `docs/superpowers/specs/2026-11-27-llm-provider-support-design.md`

## Global Constraints

- Python 3.12; LangChain 1.5.2; model profiles require `langchain>=1.1`.
- Provider prefixes are exactly `anthropic:`, `google_genai:`, `openai:`, and
  `opencode-go/` or `opencode-go:`.
- `google:` and `gemini:` are not accepted; docs and tests use `google_genai:`.
- No LiteLLM, no generic provider registry, no arbitrary `base_url` config, no
  default model.
- `init_chat_model` already defaults to `max_retries=6`; do not add another
  retry layer.
- `ModelConfigError` must subclass `coder_bee.config.ConfigError` so the CLI
  exits 2.
- A model profile of `None` (OpenCode Go) is not a failure; only an explicit
  `False` blocks.
- Tests run with `uv run pytest`.

## Review Focus

- An unknown provider such as `foo:bar` must produce a configuration error
  naming the spec, not a traceback.
- OpenAI or Google with no API key must produce a configuration error (exit 2),
  not an uncaught SDK exception.
- `opencode-go/...` has no profile and must not be rejected for missing
  capabilities.
- A model whose profile says `tool_calling: False` must be rejected before
  `_prepared_repository` runs.
- A review model with `tool_calling: False` but `structured_output: True` must
  be accepted.

______________________________________________________________________

### Task 1: Declare provider integrations and document the matrix

**Files:**

- Modify: `pyproject.toml:6-15`
- Modify: `README.md:23-26`, and insert `### Providers` before `### OpenCode Go`
  around line 139
- Modify: `.env.example:1-12`
- Test: `tests/test_packaging.py` (create)

**Interfaces:**

- Consumes: nothing.

- Produces: direct dependencies `langchain-anthropic` and
  `langchain-google-genai`, alongside the existing `langchain-openai`.

- [ ] **Step 1: Write the failing packaging test**

Create `tests/test_packaging.py`:

```python
from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_provider_integrations_are_declared() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = project["project"]["dependencies"]

    for package in (
        "langchain-anthropic",
        "langchain-google-genai",
        "langchain-openai",
    ):
        assert any(
            dependency == package
            or dependency.startswith(f"{package}>")
            or dependency.startswith(f"{package}=")
            for dependency in dependencies
        ), f"{package} is not a direct dependency"
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest tests/test_packaging.py -v`

Expected: FAIL for `langchain-anthropic is not a direct dependency`.

- [ ] **Step 3: Add the dependencies**

In `pyproject.toml`, add after `"langchain-openai",`:

```toml
    "langchain-anthropic",
    "langchain-google-genai",
```

Run `uv lock` so `uv.lock` records the direct dependencies.

- [ ] **Step 4: Update the docs**

In `README.md`:

- Change the Requirements bullet to say the chat model must support tool
  calling, and the review model must support structured output (native or
  through tool calling), plus the provider's API key.
- Insert a `### Providers` section before `### OpenCode Go` with this table:

| Provider      | Prefix                           | Environment         |
| ------------- | -------------------------------- | ------------------- |
| Anthropic     | `anthropic:`                     | `ANTHROPIC_API_KEY` |
| Google Gemini | `google_genai:`                  | `GOOGLE_API_KEY`    |
| OpenAI        | `openai:`                        | `OPENAI_API_KEY`    |
| OpenCode Go   | `opencode-go/` or `opencode-go:` | `OPENCODE_API_KEY`  |

Add one sentence: the LangChain integrations ship with coder-bee, and
`google_genai:` is required because `google:` and `gemini:` are not Gemini API
prefixes.

In `.env.example`, change the "Other LangChain providers" comment to name
Anthropic, Google Gemini, and OpenAI as installed by default.

- [ ] **Step 5: Run the packaging test and the model tests**

Run: `uv run pytest tests/test_packaging.py tests/test_models.py -v`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock README.md .env.example tests/test_packaging.py
git commit -m "build: declare LLM provider integrations"
```

______________________________________________________________________

### Task 2: Surface provider install errors

**Files:**

- Modify: `src/coder_bee/models.py:8-81`
- Test: `tests/test_models.py:35-44` (replace the existing delegation test),
  then append

**Interfaces:**

- Consumes: `coder_bee.config.ConfigError`.

- Produces: `ModelConfigError(ConfigError)`;
  `PROVIDER_PACKAGES: dict[str, str]`; the existing
  `build_chat_model(spec, *, session_id, environ=None)` signature is unchanged
  in this task.

- [ ] **Step 1: Replace the delegation test and add the failure test**

In `tests/test_models.py`, replace `test_regular_provider_delegates` with:

```python
@pytest.mark.parametrize(
    "spec",
    [
        "anthropic:claude-sonnet-4-6",
        "google_genai:gemini-2.5-pro",
        "openai:gpt-5.1",
    ],
)
def test_native_provider_delegates(monkeypatch, spec):
    seen = {}

    class FakeModel:
        profile = {"tool_calling": True, "structured_output": True}

    def fake_init(value):
        seen["spec"] = value
        return FakeModel()

    monkeypatch.setattr(models, "init_chat_model", fake_init)
    models.build_chat_model(spec, session_id="s", environ={})
    assert seen["spec"] == spec
```

Append:

```python
def test_missing_provider_package_is_a_config_error(monkeypatch):
    def fake_init(spec):
        raise ImportError(
            "Initializing ChatGroq requires the langchain-groq package"
        )

    monkeypatch.setattr(models, "init_chat_model", fake_init)
    with pytest.raises(models.ModelConfigError, match="langchain-groq"):
        models.build_chat_model("groq:llama-3.3-70b", session_id="s", environ={})


def test_model_config_error_is_a_config_error():
    from coder_bee.config import ConfigError

    assert issubclass(models.ModelConfigError, ConfigError)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_models.py -v`

Expected: FAIL because `google_genai` is not in the parametrization target yet,
`ModelConfigError` is not a `ConfigError`, and the import error is not wrapped.

- [ ] **Step 3: Implement the dependency map and error wrapping**

In `src/coder_bee/models.py`:

- Add `from coder_bee.config import ConfigError`.
- Change `class ModelConfigError(ValueError)` to
  `class ModelConfigError(ConfigError)`.
- Add a small map:

```python
PROVIDER_PACKAGES = {
    "anthropic": "langchain-anthropic",
    "google_genai": "langchain-google-genai",
    "openai": "langchain-openai",
    "groq": "langchain-groq",
    "bedrock": "langchain-aws",
    "mistralai": "langchain-mistralai",
    "openrouter": "langchain-openrouter",
    "xai": "langchain-xai",
    "ollama": "langchain-ollama",
}
```

- In `build_chat_model`, wrap the non-OpenCode branch:

```python
try:
    model = init_chat_model(spec)
except ImportError as exc:
    package = PROVIDER_PACKAGES.get(provider)
    if package is None:
        raise ModelConfigError(
            f"cannot initialize model {spec!r}: {exc}"
        ) from exc
    raise ModelConfigError(
        f"model provider {provider!r} needs the {package!r} package; "
        f"install it with `uv add {package}`"
    ) from exc
return model
```

- [ ] **Step 4: Run the model tests**

Run: `uv run pytest tests/test_models.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/models.py tests/test_models.py
git commit -m "feat(models): surface provider install errors"
```

______________________________________________________________________

### Task 3: Reject missing capabilities and add `validate_models`

**Files:**

- Modify: `src/coder_bee/models.py`
- Test: `tests/test_models.py` (append)

**Interfaces:**

- Consumes: `ModelConfigError`, `PROVIDER_PACKAGES`, `build_chat_model`.

- Produces:

  - `build_chat_model(spec: str, *, session_id: str, environ: Mapping[str, str] | None = None, needs_tools: bool = True, needs_structured_output: bool = False) -> BaseChatModel`
  - `validate_models(model: str, review_model: str, *, environ: Mapping[str, str] | None = None) -> None`

- [ ] **Step 1: Write the failing capability tests**

Append to `tests/test_models.py`:

```python
class _Profiled:
    def __init__(self, profile):
        self.profile = profile


def test_tool_calling_false_is_rejected(monkeypatch):
    monkeypatch.setattr(
        models,
        "init_chat_model",
        lambda spec: _Profiled({"tool_calling": False, "structured_output": True}),
    )
    with pytest.raises(models.ModelConfigError, match="tool calling"):
        models.build_chat_model("x:y", session_id="s", environ={})


def test_structured_only_review_model_is_allowed(monkeypatch):
    monkeypatch.setattr(
        models,
        "init_chat_model",
        lambda spec: _Profiled({"tool_calling": False, "structured_output": True}),
    )
    model = models.build_chat_model(
        "x:y",
        session_id="s",
        environ={},
        needs_tools=False,
        needs_structured_output=True,
    )
    assert model is not None


def test_model_with_neither_capability_is_rejected_for_review(monkeypatch):
    monkeypatch.setattr(
        models,
        "init_chat_model",
        lambda spec: _Profiled({"tool_calling": False, "structured_output": False}),
    )
    with pytest.raises(models.ModelConfigError, match="structured output"):
        models.build_chat_model(
            "x:y",
            session_id="s",
            environ={},
            needs_tools=False,
            needs_structured_output=True,
        )


def test_missing_profile_passes(monkeypatch):
    monkeypatch.setattr(
        models, "init_chat_model", lambda spec: _Profiled(None)
    )
    model = models.build_chat_model("x:y", session_id="s", environ={})
    assert model is not None


def test_validate_models_uses_phase_requirements(monkeypatch):
    calls = []

    def fake_build(spec, **kwargs):
        calls.append((spec, kwargs))

    monkeypatch.setattr(models, "build_chat_model", fake_build)
    models.validate_models("a:b", "c:d")

    assert calls == [
        (
            "a:b",
            {
                "session_id": "preflight",
                "environ": None,
                "needs_tools": True,
                "needs_structured_output": False,
            },
        ),
        (
            "c:d",
            {
                "session_id": "preflight",
                "environ": None,
                "needs_tools": False,
                "needs_structured_output": True,
            },
        ),
    ]


@pytest.mark.parametrize(
    "error",
    [
        ValueError("Unable to infer model provider for model='foo:bar'"),
        RuntimeError("Missing credentials"),
    ],
)
def test_validate_models_wraps_construction_errors(monkeypatch, error):
    def fake_build(spec, **kwargs):
        raise error

    monkeypatch.setattr(models, "build_chat_model", fake_build)
    with pytest.raises(models.ModelConfigError, match="cannot use model"):
        models.validate_models("foo:bar", "foo:bar")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_models.py -v`

Expected: FAIL because `build_chat_model` does not accept the new keyword
arguments and `validate_models` does not exist.

- [ ] **Step 3: Implement the capability check and preflight**

In `src/coder_bee/models.py`:

- Extend the `build_chat_model` signature with `needs_tools: bool = True` and
  `needs_structured_output: bool = False`.
- Change the OpenCode Go branch to assign `model = ChatOpenAI(...)` instead of
  returning it, so both branches share one return path.
- After construction, call
  `_check_capabilities(model, spec, needs_tools=needs_tools, needs_structured_output=needs_structured_output)`
  and then `return model`.
- Implement the helper:

```python
def _check_capabilities(
    model: BaseChatModel,
    spec: str,
    *,
    needs_tools: bool,
    needs_structured_output: bool,
) -> None:
    profile = getattr(model, "profile", None)
    if not isinstance(profile, Mapping):
        return

    tool_calling = profile.get("tool_calling")
    structured_output = profile.get("structured_output")

    if needs_tools and tool_calling is False:
        raise ModelConfigError(
            f"model {spec!r} does not support tool calling; "
            "choose a model with tool support"
        )
    if (
        needs_structured_output
        and tool_calling is False
        and structured_output is False
    ):
        raise ModelConfigError(
            f"model {spec!r} supports neither tool calling nor structured output; "
            "the review phase cannot use it"
        )
```

- Implement `validate_models`:

```python
def validate_models(
    model: str,
    review_model: str,
    *,
    environ: Mapping[str, str] | None = None,
) -> None:
    for spec, needs_tools, needs_structured_output in (
        (model, True, False),
        (review_model, False, True),
    ):
        try:
            build_chat_model(
                spec,
                session_id="preflight",
                environ=environ,
                needs_tools=needs_tools,
                needs_structured_output=needs_structured_output,
            )
        except ModelConfigError:
            raise
        except Exception as exc:
            raise ModelConfigError(f"cannot use model {spec!r}: {exc}") from exc
```

- [ ] **Step 4: Run the model tests**

Run: `uv run pytest tests/test_models.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/models.py tests/test_models.py
git commit -m "feat(models): reject models without required capabilities"
```

______________________________________________________________________

### Task 4: Validate models in the CLI before preparing the repository

**Files:**

- Modify: `src/coder_bee/cli.py:33-57` (imports) and
  `src/coder_bee/cli.py:324-331`
- Test: `tests/test_cli.py:56-69`, `:159-173`, `:442-480`, plus a new test

**Interfaces:**

- Consumes: `validate_models` from Task 3.

- Produces: CLI exit 2 for an invalid or unconstructable model before
  `_prepared_repository` runs.

- [ ] **Step 1: Update the shared CLI test fixture and the dotenv specs**

In `tests/test_cli.py`, change `write_global_config` to use a real provider spec
and a dummy key:

```python
def write_global_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "global.yml"
    path.write_text(
        "default_agent: go\nagents:\n  go:\n    model: openai:gpt-5.1\n"
    )
    monkeypatch.setenv("CODER_BEE_GLOBAL_CONFIG", str(path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CODER_BEE_CONFIG", raising=False)
    monkeypatch.delenv("CODER_BEE_WORKERS", raising=False)
    monkeypatch.delenv("CODER_BEE_AGENT", raising=False)
    monkeypatch.delenv("CODER_BEE_MODEL", raising=False)
    return path
```

Update `test_dry_run_issue_prints_resolution` to assert
`"model=openai:gpt-5.1"`.

In both dotenv tests, change the `.env` value from `from-dotenv:model` to
`openai:gpt-5.2`. In the precedence test, change the exported value from
`exported:model` to `openai:gpt-5.3`, and update the two assertions accordingly.

Leave `resolution_for` and `test_build_services_builds_a_fresh_git_per_issue` on
`test:model`: they bypass `_resolve` or do not build a model.

- [ ] **Step 2: Write the failing CLI test**

Add near the other invalid-input tests:

```python
def test_invalid_model_exits_two_before_preparing_the_repository(
    capsys, monkeypatch, tmp_path
):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    global_config = tmp_path / "provider.yml"
    global_config.write_text(
        "default_agent: go\nagents:\n  go:\n    model: groq:llama-3.3-70b\n"
    )
    repo_config = write_repo_config(tmp_path, repo)

    def forbidden(_resolution):
        raise AssertionError("repository prepared before model validation")

    monkeypatch.setattr(cli, "_prepared_repository", forbidden)

    rc = cli.run(
        [
            ISSUE_URL,
            "--config",
            str(repo_config),
            "--global-config",
            str(global_config),
        ]
    )

    err = capsys.readouterr().err
    assert rc == 2
    assert "langchain-groq" in err
    assert "Traceback" not in err


def test_missing_provider_key_exits_two(capsys, monkeypatch, tmp_path):
    repo = make_repo(tmp_path)
    write_global_config(tmp_path, monkeypatch)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    repo_config = write_repo_config(tmp_path, repo)

    rc = cli.run([ISSUE_URL, "--config", str(repo_config), "--dry-run"])

    err = capsys.readouterr().err
    assert rc == 2
    assert "cannot use model 'openai:gpt-5.1'" in err
    assert "Traceback" not in err
```

- [ ] **Step 3: Run them to verify they fail**

Run:
`uv run pytest tests/test_cli.py::test_invalid_model_exits_two_before_preparing_the_repository tests/test_cli.py::test_missing_provider_key_exits_two -v`

Expected: both FAIL. The missing `langchain-groq` package is not detected by
`_resolve`, so `_prepared_repository` is reached; the missing `OPENAI_API_KEY`
surfaces as an uncaught SDK error.

- [ ] **Step 4: Wire `validate_models` into `_resolve`**

In `src/coder_bee/cli.py`, add `from coder_bee.models import validate_models`
with the other `coder_bee` imports.

Immediately after `config = resolve_config(...)`, add:

```python
validate_models(config.model, config.review_model)
```

- [ ] **Step 5: Run the CLI tests**

Run: `uv run pytest tests/test_cli.py -v`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/coder_bee/cli.py tests/test_cli.py
git commit -m "feat(cli): validate configured models before running"
```

______________________________________________________________________

### Task 5: Validate models in the direct graph entry point

**Files:**

- Modify: `src/coder_bee/graph.py:22-45` (imports) and `:241-255`
- Test: `tests/test_graph.py` (append near the `make_graph` tests)

**Interfaces:**

- Consumes: `validate_models` from Task 3.

- Produces: `_services_from_configurable` validates the resolved model pair
  before `prepare_checkout`.

- [ ] **Step 1: Write the failing graph test**

Append to `tests/test_graph.py`:

```python
def test_services_from_configurable_validates_models_before_checkout(monkeypatch):
    import coder_bee.graph as graph_module
    import pytest
    from coder_bee.config import ResolvedConfig

    calls = []
    monkeypatch.setattr(
        graph_module,
        "_resolved_config",
        lambda configurable: ResolvedConfig(model="a:b", review_model="c:d"),
    )
    monkeypatch.setattr(
        graph_module,
        "validate_models",
        lambda model, review_model: calls.append((model, review_model)),
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("checkout prepared before model validation")

    monkeypatch.setattr(graph_module, "prepare_checkout", forbidden)

    with pytest.raises(AssertionError, match="checkout prepared"):
        graph_module._services_from_configurable(
            {"repo": REPO, "config": {}, "global_config": {}}
        )

    assert calls == [("a:b", "c:d")]
```

- [ ] **Step 2: Run it to verify it fails**

Run:
`uv run pytest tests/test_graph.py::test_services_from_configurable_validates_models_before_checkout -v`

Expected: FAIL because `validate_models` is not called.

- [ ] **Step 3: Wire the preflight**

In `src/coder_bee/graph.py`, add `from coder_bee.models import validate_models`
with the other `coder_bee` imports.

In `_services_from_configurable`, immediately after
`resolved = _resolved_config(configurable)`, add:

```python
validate_models(resolved.model, resolved.review_model)
```

- [ ] **Step 4: Run the graph tests**

Run: `uv run pytest tests/test_graph.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/coder_bee/graph.py tests/test_graph.py
git commit -m "feat(graph): validate models in direct graph runs"
```

______________________________________________________________________

### Task 6: Ask for structured-output capability on the review model

**Files:**

- Modify: `src/coder_bee/agents.py:169-189` and `:230-231`
- Test: `tests/test_agents.py:55-64` and `:370-410`

**Interfaces:**

- Consumes: `build_chat_model` with `needs_tools` and `needs_structured_output`.

- Produces:
  `DeepAgentBackend._chat_model(spec, *, needs_tools: bool = True, needs_structured_output: bool = False)`;
  review builds with `needs_tools=False, needs_structured_output=True`.

- [ ] **Step 1: Update the test doubles and add the assertions**

In `tests/test_agents.py`, change `patch_model` to accept the new keywords:

```python
def patch_model(monkeypatch, model, seen=None):
    def fake_build(spec, *, session_id, **kwargs):
        if seen is not None:
            seen["model_spec"] = spec
            seen["session_id"] = session_id
            seen["model_options"] = kwargs
        return model

    monkeypatch.setattr(agents, "build_chat_model", fake_build)
```

In `test_review_uses_plain_review_model_with_structured_output`, change
`fake_build` to:

```python
def fake_build(spec, *, session_id, **kwargs):
    seen["spec"] = spec
    seen["session_id"] = session_id
    seen["options"] = kwargs
    return FakeChat()
```

Add after the existing review assertions:

```python
assert seen["options"] == {
    "needs_tools": False,
    "needs_structured_output": True,
}
```

In `test_brainstorm_uses_structured_output_and_skill_route`, add:

```python
assert seen["model_options"] == {
    "needs_tools": True,
    "needs_structured_output": False,
}
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_agents.py -v`

Expected: FAIL because `_chat_model` does not pass the capability keywords.

- [ ] **Step 3: Implement the phase-specific model requests**

In `src/coder_bee/agents.py`, change the review model construction to:

```python
model = self._chat_model(
    self.config.review_model,
    needs_tools=False,
    needs_structured_output=True,
)
```

Change `_chat_model` to:

```python
def _chat_model(
    self,
    spec: str,
    *,
    needs_tools: bool = True,
    needs_structured_output: bool = False,
) -> BaseChatModel:
    return build_chat_model(
        spec,
        session_id=self.session_id,
        needs_tools=needs_tools,
        needs_structured_output=needs_structured_output,
    )
```

- [ ] **Step 4: Run the agent tests**

Run: `uv run pytest tests/test_agents.py -v`

Expected: PASS.

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest -q`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/coder_bee/agents.py tests/test_agents.py
git commit -m "feat(agents): request structured-output capability for review"
```

______________________________________________________________________

## Self-Review

- Spec coverage: dependencies and docs (Task 1); import errors (Task 2);
  capability checks and preflight helper (Task 3); CLI preflight (Task 4);
  direct graph preflight (Task 5); phase-specific review capability (Task 6);
  all four providers tested in Task 2; `google_genai:` pinned in the
  parametrization.
- Type consistency: `validate_models(model, review_model, *, environ=None)` is
  used the same way in Tasks 4 and 5; `build_chat_model` keywords match between
  Tasks 3 and 6.
- Review Focus tests: unknown provider and credential errors (Task 3,
  parametrized); missing profile (Task 3); `tool_calling: False` rejection and
  structured-only review acceptance (Task 3); rejection before
  `_prepared_repository` (Task 4).
- No task depends on a package that is not declared in Task 1.
