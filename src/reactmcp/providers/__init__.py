"""Model provider abstraction.

Only configuration-level helpers are imported eagerly so that the base install
does not require the optional ``agent`` extra (LangChain).
"""

from __future__ import annotations

from reactmcp.providers.models.base import ResolvedModel, build_chat_model, resolve_model

__all__ = ["ResolvedModel", "build_chat_model", "resolve_model"]
