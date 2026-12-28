# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Resolve model specs into LangChain chat models.

OpenCode Go is an OpenAI-compatible endpoint rather than a native LangChain
provider, so it is built with ``ChatOpenAI`` pointed at the Go base URL. Every
other spec is handed to ``init_chat_model`` unchanged.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from super_bee import __version__
from super_bee.config import ConfigError

GO_PROVIDER = "opencode-go"
GO_BASE_URL = "https://opencode.ai/inference/go/v1"
GO_PREFIXES = (f"{GO_PROVIDER}:", f"{GO_PROVIDER}/")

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

PROVIDER_CREDENTIALS = {
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"),
    "google_genai": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    "openai": ("OPENAI_API_KEY",),
}


class ModelConfigError(ConfigError):
    """Raised when a model spec cannot be turned into a chat model."""


def normalize_model_spec(spec: str) -> tuple[str, str]:
    """Split a model spec into ``(provider, model_id)``.

    ``opencode-go:<id>`` and ``opencode-go/<id>`` are both accepted, as is the
    standard ``provider:model`` form.
    """
    spec = spec.strip()
    if not spec:
        raise ModelConfigError("model spec must not be empty")

    for prefix in GO_PREFIXES:
        if spec.startswith(prefix):
            model_id = spec[len(prefix) :]
            if not model_id:
                raise ModelConfigError(f"model spec {spec!r} is missing a model id")
            return GO_PROVIDER, model_id

    provider, separator, model_id = spec.partition(":")
    if not separator or not provider or not model_id:
        raise ModelConfigError(
            f"model spec {spec!r} must be 'provider:model' or 'opencode-go/<id>'"
        )
    return provider, model_id


def build_chat_model(
    spec: str,
    *,
    session_id: str,
    environ: Mapping[str, str] | None = None,
    needs_tools: bool = True,
    needs_structured_output: bool = False,
) -> BaseChatModel:
    """Build the chat model described by ``spec``.

    OpenCode Go requires an API key, so a missing ``OPENCODE_API_KEY`` is an
    error rather than a silent fallback.
    """
    provider, model_id = normalize_model_spec(spec)
    env = os.environ if environ is None else environ
    if provider != GO_PROVIDER:
        _check_credentials(provider, env)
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
    else:
        api_key = env.get("OPENCODE_API_KEY")
        if not api_key:
            raise ModelConfigError(
                "OPENCODE_API_KEY is required for opencode-go models"
            )

        model = ChatOpenAI(
            model=model_id,
            base_url=GO_BASE_URL,
            api_key=SecretStr(api_key),
            default_headers={
                "User-Agent": f"super-bee/{__version__}",
                "x-opencode-session": session_id,
            },
        )

    if provider != GO_PROVIDER:
        _check_capabilities(
            model,
            spec,
            needs_tools=needs_tools,
            needs_structured_output=needs_structured_output,
        )
    return model


def _check_credentials(provider: str, env: Mapping[str, str]) -> None:
    variables = PROVIDER_CREDENTIALS.get(provider)
    if variables is None:
        return
    if any(env.get(name) for name in variables):
        return
    joined = " or ".join(variables)
    raise ModelConfigError(
        f"model provider {provider!r} requires {joined}; "
        "set it in the environment or .env"
    )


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
    if needs_structured_output and tool_calling is False and structured_output is False:
        raise ModelConfigError(
            f"model {spec!r} supports neither tool calling nor structured output; "
            "the review phase cannot use it"
        )


def validate_models(
    model: str,
    review_model: str,
    *,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Validate that both configured models can be constructed and used."""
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
