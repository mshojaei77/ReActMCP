"""ReActMCP: infrastructure for reliable tool-using AI agents over MCP.

ReActMCP owns MCP connectivity, tool orchestration, decision infrastructure,
execution policies, security and observability. It integrates with an agent
runtime (LangGraph by default) instead of replacing it.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "2.0.0"
