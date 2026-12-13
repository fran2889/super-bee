# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

import pytest

from super_bee import models


class _FakeChat:
    def __init__(self, **kw):
        self.kwargs = kw


def test_opencode_go_slash_form_and_headers(monkeypatch):
    captured = {}

    class FakeChat:
        def __init__(self, **kw):
            captured.update(kw)

    monkeypatch.setattr(models, "ChatOpenAI", FakeChat)
    models.build_chat_model(
        "opencode-go/kimi-k3",
        session_id="acme/widgets:7",
        environ={"OPENCODE_API_KEY": "k"},
    )
    assert captured["model"] == "kimi-k3"
    assert captured["base_url"] == models.GO_BASE_URL
    assert captured["default_headers"]["x-opencode-session"] == "acme/widgets:7"
    assert captured["default_headers"]["User-Agent"].startswith("super-bee/")


def test_missing_go_key_errors(monkeypatch):
    with pytest.raises(models.ModelConfigError):
        models.build_chat_model("opencode-go:kimi-k3", session_id="s", environ={})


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
    models.build_chat_model(
        spec,
        session_id="s",
        environ={
            "ANTHROPIC_API_KEY": "k",
            "GOOGLE_API_KEY": "k",
            "OPENAI_API_KEY": "k",
        },
    )
    assert seen["spec"] == spec


def test_missing_provider_package_is_a_config_error(monkeypatch):
    def fake_init(spec):
        raise ImportError("Initializing ChatGroq requires the langchain-groq package")

    monkeypatch.setattr(models, "init_chat_model", fake_init)
    with pytest.raises(models.ModelConfigError, match="langchain-groq"):
        models.build_chat_model("groq:llama-3.3-70b", session_id="s", environ={})


def test_model_config_error_is_a_config_error():
    from super_bee.config import ConfigError

    assert issubclass(models.ModelConfigError, ConfigError)


def test_go_api_key_forwarded(monkeypatch):
    captured = {}

    class FakeChat:
        def __init__(self, **kw):
            captured.update(kw)

    monkeypatch.setattr(models, "ChatOpenAI", FakeChat)
    models.build_chat_model(
        "opencode-go:kimi-k3", session_id="s", environ={"OPENCODE_API_KEY": "k"}
    )
    assert captured["api_key"].get_secret_value() == "k"


def test_go_key_reads_os_environ(monkeypatch):
    captured = {}

    class FakeChat:
        def __init__(self, **kw):
            captured.update(kw)

    monkeypatch.setattr(models, "ChatOpenAI", FakeChat)
    monkeypatch.setenv("OPENCODE_API_KEY", "from-env")
    models.build_chat_model("opencode-go/kimi-k3", session_id="s")
    assert captured["api_key"].get_secret_value() == "from-env"


def test_missing_go_key_is_value_error(monkeypatch):
    monkeypatch.setattr(models, "ChatOpenAI", _FakeChat)
    with pytest.raises(ValueError):
        models.build_chat_model("opencode-go:kimi-k3", session_id="s", environ={})


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("opencode-go/kimi-k3", ("opencode-go", "kimi-k3")),
        ("opencode-go:kimi-k3", ("opencode-go", "kimi-k3")),
        ("anthropic:claude-sonnet-4-6", ("anthropic", "claude-sonnet-4-6")),
        ("openai:gpt-5", ("openai", "gpt-5")),
    ],
)
def test_normalize_model_spec(spec, expected):
    assert models.normalize_model_spec(spec) == expected


@pytest.mark.parametrize(
    "spec",
    ["", "   ", "opencode-go", "opencode-go/", "opencode-go:", "anthropic", ":model"],
)
def test_normalize_model_spec_rejects_invalid(spec):
    with pytest.raises(models.ModelConfigError):
        models.normalize_model_spec(spec)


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
    monkeypatch.setattr(models, "init_chat_model", lambda spec: _Profiled(None))
    model = models.build_chat_model("x:y", session_id="s", environ={})
    assert model is not None


@pytest.mark.parametrize(
    ("spec", "variable"),
    [
        ("anthropic:claude-sonnet-4-6", "ANTHROPIC_API_KEY"),
        ("google_genai:gemini-2.5-pro", "GOOGLE_API_KEY"),
        ("openai:gpt-5.1", "OPENAI_API_KEY"),
    ],
)
def test_missing_provider_credentials_is_rejected(monkeypatch, spec, variable):
    def fake_init(value):
        raise AssertionError("must not construct a model without credentials")

    monkeypatch.setattr(models, "init_chat_model", fake_init)
    with pytest.raises(models.ModelConfigError, match=variable):
        models.build_chat_model(spec, session_id="s", environ={})


def test_opencode_go_ignores_inherited_openai_profile(monkeypatch):
    class FakeChat:
        profile = {"tool_calling": False, "structured_output": False}

        def __init__(self, **kwargs):
            self.kwargs = kwargs

    monkeypatch.setattr(models, "ChatOpenAI", FakeChat)
    model = models.build_chat_model(
        "opencode-go/gpt-3.5-turbo",
        session_id="s",
        environ={"OPENCODE_API_KEY": "k"},
    )
    assert isinstance(model, FakeChat)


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
