"""Resolve model configuration and build LangChain chat models.

Every supported provider speaks the OpenAI-compatible Chat Completions API.
Provider presets only fill in the default ``base_url`` and API-key environment
variable; model names, capabilities and pricing always come from configuration.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from reactmcp.core.config import ModelProvider, ModelSettings, ReActMCPConfig
from reactmcp.core.errors import ConfigurationError


@dataclass(frozen=True)
class ResolvedModel:
    config_name: str
    settings: ModelSettings
    provider: ModelProvider
    model: str
    base_url: str | None
    api_key: str | None
    requires_placeholder_key: bool = False


def resolve_model(
    settings: ModelSettings,
    *,
    config_name: str = "model",
    env: Mapping[str, str] | None = None,
    require_tool_calling: bool = False,
) -> ResolvedModel:
    """Validate capabilities/credentials and resolve connection details."""
    if require_tool_calling and not settings.capabilities.tool_calling:
        raise ConfigurationError(
            f"Model {config_name!r} does not support tool calling but the agent needs it",
            model=config_name,
        )
    base_url = settings.resolved_base_url
    if settings.provider is ModelProvider.CUSTOM and base_url is None:
        raise ConfigurationError(f"Model {config_name!r} uses provider 'custom' without a base_url")
    api_key = settings.resolve_api_key(env)
    requires_placeholder = api_key is None and settings.provider in {
        ModelProvider.VLLM,
        ModelProvider.OLLAMA,
    }
    return ResolvedModel(
        config_name=config_name,
        settings=settings,
        provider=settings.provider,
        model=settings.model,
        base_url=base_url,
        api_key=api_key,
        requires_placeholder_key=requires_placeholder,
    )


def build_chat_model(
    settings: ModelSettings,
    *,
    config_name: str = "model",
    env: Mapping[str, str] | None = None,
    streaming: bool = False,
    require_tool_calling: bool = True,
) -> Any:
    """Build a ``ChatOpenAI`` client for any OpenAI-compatible endpoint.

    ``use_responses_api=False`` pins the client to ``/chat/completions`` so the
    same configuration works against OpenAI, OpenRouter, vLLM and Ollama.
    """
    try:
        from langchain_openai import ChatOpenAI
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise ConfigurationError(
            "The agent runtime is not installed. Install it with: pip install 'reactmcp[agent]'"
        ) from exc

    resolved = resolve_model(
        settings,
        config_name=config_name,
        env=env,
        require_tool_calling=require_tool_calling,
    )
    api_key = resolved.api_key or "not-needed"
    kwargs: dict[str, Any] = {
        "model": resolved.model,
        "api_key": api_key,
        "timeout": settings.timeout_seconds,
        "max_retries": settings.max_retries,
        "streaming": streaming,
        "use_responses_api": False,
    }
    if streaming:
        kwargs["stream_usage"] = True
    if resolved.base_url is not None:
        kwargs["base_url"] = resolved.base_url
    if settings.temperature is not None:
        kwargs["temperature"] = settings.temperature
    try:
        return ChatOpenAI(**kwargs)
    except Exception as exc:
        raise ConfigurationError(
            f"Could not initialize chat model {config_name!r}: {type(exc).__name__}"
        ) from exc


def build_model_fallback_middleware(
    config: ReActMCPConfig,
    *,
    model_name: str | None = None,
    env: Mapping[str, str] | None = None,
    primary_model: Any | None = None,
) -> Any | None:
    """Build a model fallback middleware from ``settings.fallbacks`` if configured.

    Fallback models are tried only after the primary model. Chains longer than
    one level place intermediate fallbacks in breadth-first order, up to the
    configuration limit of three fallback models.
    """
    try:
        from langchain.agents.middleware import ModelFallbackMiddleware
    except ImportError as exc:  # pragma: no cover
        raise ConfigurationError(
            "The agent runtime is not installed. Install it with: pip install 'reactmcp[agent]'"
        ) from exc

    selected_name = model_name or config.default_model
    primary_settings = config.models[selected_name]
    if not primary_settings.fallbacks:
        return None

    ordered: list[str] = []
    frontier = list(primary_settings.fallbacks)
    seen = {selected_name}
    while frontier:
        name = frontier.pop(0)
        if name in seen:
            continue
        seen.add(name)
        ordered.append(name)
        frontier.extend(config.models[name].fallbacks)
        if len(ordered) >= 3:
            break
    models = [
        primary_model
        if primary_model is not None
        else build_chat_model(primary_settings, config_name=selected_name, env=env)
    ]
    for name in ordered:
        models.append(build_chat_model(config.models[name], config_name=name, env=env))
    return ModelFallbackMiddleware(*models)


def build_fallback_middleware(
    config: ReActMCPConfig, *, env: Mapping[str, str] | None = None
) -> Any | None:
    """Build a fallback middleware for the configured default model."""
    return build_model_fallback_middleware(config, env=env)


__all__ = [
    "ResolvedModel",
    "build_chat_model",
    "build_fallback_middleware",
    "build_model_fallback_middleware",
    "resolve_model",
]
