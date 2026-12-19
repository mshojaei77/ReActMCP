"""Data models for discovered MCP tools and call results."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_NON_IDENTIFIER = re.compile(r"[^A-Za-z0-9_-]+")
MAX_TOOL_NAME_LENGTH = 64


def make_model_tool_name(server: str, tool: str) -> str:
    """Build an OpenAI/LangChain-safe tool name from a server and tool name.

    Format: ``<server>__<tool>`` with characters outside ``[A-Za-z0-9_-]``
    replaced by ``_``. Names longer than 64 characters are truncated with a
    stable 8-hex-character hash suffix.
    """
    server_part = _NON_IDENTIFIER.sub("_", server).strip("_") or "server"
    tool_part = _NON_IDENTIFIER.sub("_", tool).strip("_") or "tool"
    combined = f"{server_part}__{tool_part}"
    if len(combined) <= MAX_TOOL_NAME_LENGTH:
        return combined
    digest = hashlib.sha256(combined.encode("utf-8")).hexdigest()[:8]
    head = combined[: MAX_TOOL_NAME_LENGTH - len(digest) - 1].rstrip("_")
    return f"{head}_{digest}"


class ToolAnnotationsInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False
    open_world: bool = False


class ToolSpec(BaseModel):
    """A tool discovered from an MCP server."""

    model_config = ConfigDict(extra="forbid")

    server: str
    name: str
    model_name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    annotations: ToolAnnotationsInfo = Field(default_factory=ToolAnnotationsInfo)

    @property
    def id(self) -> str:
        return f"{self.server}.{self.name}"


class ToolCallResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server: str
    tool: str
    text: str
    structured_content: Any = None
    is_error: bool = False
