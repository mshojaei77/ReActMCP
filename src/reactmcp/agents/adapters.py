"""Convert MCP tool specifications into LangChain tools.

Tool output is always wrapped in an untrusted-content JSON envelope before it
reaches the model. Tool failures are surfaced to the agent as ``ToolException``
(the agent sees a failed tool call) except budget exhaustion, which stops the
run.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from langchain_core.tools import StructuredTool, ToolException

from reactmcp.agents.invoker import ToolInvoker
from reactmcp.core.errors import BudgetExceededError, ReActMCPError
from reactmcp.core.security import redact_text, sanitize_text
from reactmcp.mcp.models import ToolSpec


def build_langchain_tools(specs: Iterable[ToolSpec], invoker: ToolInvoker) -> list[StructuredTool]:
    tools: list[StructuredTool] = []

    for spec in specs:

        async def _call(_spec: ToolSpec = spec, **kwargs: Any) -> str:
            try:
                text = await invoker.invoke(_spec, kwargs)
            except BudgetExceededError:
                raise
            except ReActMCPError as exc:
                message, _ = sanitize_text(redact_text(str(exc)), max_chars=1500)
                raise ToolException(invoker.render_output(_spec, message)) from exc
            return invoker.render_output(_spec, text)

        schema = spec.input_schema or {"type": "object", "properties": {}}
        description = spec.description.strip() or f"MCP tool {spec.id}"
        tools.append(
            StructuredTool.from_function(
                coroutine=_call,
                name=spec.model_name,
                description=description,
                args_schema=schema,
                handle_tool_error=True,
                metadata={"mcp_tool_id": spec.id, "mcp_server": spec.server},
                tags=["mcp"],
            )
        )
    return tools


__all__ = ["build_langchain_tools"]
