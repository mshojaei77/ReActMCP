"""OpenAI-compatible chat model construction (OpenAI, OpenRouter, vLLM, Ollama)."""

from __future__ import annotations

from reactmcp.providers.models.base import (
    ResolvedModel,
    build_chat_model,
    build_fallback_middleware,
    build_model_fallback_middleware,
    resolve_model,
)

__all__ = [
    "ResolvedModel",
    "build_chat_model",
    "build_fallback_middleware",
    "build_model_fallback_middleware",
    "resolve_model",
]
