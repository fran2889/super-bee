"""Resolve model specs into LangChain chat models.

OpenCode Go is an OpenAI-compatible endpoint rather than a native LangChain
provider, so it is built with ``ChatOpenAI`` pointed at the Go base URL.
Every other spec is handed to ``init_chat_model`` unchanged.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI

from coder_bee import __version__
from coder_bee.config import ConfigError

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


class ModelConfigError(ConfigError):
    """Raised when a model spec cannot be turned into a chat model."""


def normalize_model_spec(spec: str) -> tuple[str, str]:
    """Split a model spec into ``(provider, model_id)``.

    ``opencode-go:<id>`` and ``opencode-go/<id>`` are both accepted, as is
    the standard ``provider:model`` form.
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
) -> BaseChatModel:
    """Build the chat model described by ``spec``.

    OpenCode Go requires an API key, so a missing ``OPENCODE_API_KEY`` is an
    error rather than a silent fallback.
    """
    provider, model_id = normalize_model_spec(spec)
    if provider != GO_PROVIDER:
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

    env = os.environ if environ is None else environ
    api_key = env.get("OPENCODE_API_KEY")
    if not api_key:
        raise ModelConfigError("OPENCODE_API_KEY is required for opencode-go models")

    return ChatOpenAI(
        model=model_id,
        base_url=GO_BASE_URL,
        api_key=api_key,
        default_headers={
            "User-Agent": f"coder-bee/{__version__}",
            "x-opencode-session": session_id,
        },
    )
