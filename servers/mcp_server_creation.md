# Creating a standalone ReActMCP MCP server

Standalone servers under `servers/` use the official MCP SDK v2 `MCPServer`
and the shared helpers in `servers/common.py`. They must not import the
`reactmcp` library, so each can be deployed with only `mcp`, `python-dotenv`,
and its provider SDK.

## Minimal server

```python
"""Example MCP server."""

from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

try:  # package import: tests, `python -m servers.example_server`
    from servers.common import (
        ToolError,
        load_env,
        redact_secret,
        require_env,
        run_server,
        safe_error,
    )
except ImportError:  # direct script: `python servers/example_server.py`
    from common import ToolError, load_env, redact_secret, require_env, run_server, safe_error

load_env()  # load_dotenv(override=False): never overrides existing env vars

mcp = MCPServer(
    name="example",
    description="Example MCP server.",
    version="1.0.0",
)


@mcp.tool(
    name="example_search",
    description="Search an example API and return markdown.",
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
)
async def example_search(query: str, limit: int | None = None) -> str:
    """Search with explicit validation.

    Args:
        query: Non-empty search query.
        limit: Optional number of results (1-50, default 5).
    """
    if not isinstance(query, str) or not query.strip():
        raise ToolError("query must be a non-empty string")
    if limit is None:
        resolved = 5
    elif isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ToolError("limit must be an integer between 1 and 50")
    else:
        resolved = limit

    api_key = require_env("EXAMPLE_API_KEY", purpose="Example search")
    try:
        from example_sdk import AsyncExampleClient

        client = AsyncExampleClient(
            api_key=api_key, timeout=float(os.getenv("EXAMPLE_TIMEOUT_SECONDS", "30"))
        )
        results = await client.search(query.strip(), limit=resolved)
    except Exception as exc:
        message = redact_secret(safe_error(exc), api_key)
        raise ToolError(f"Example search failed: {message}") from exc
    return format_results(results)


if __name__ == "__main__":
    run_server(mcp)
```

## Rules

1. **Use async clients.** Never call a synchronous HTTP/SDK client inside an
   async tool; it blocks the event loop. Prefer the provider's async client and
   `await` it.
2. **Raise `ToolError` for failures.** Do not catch exceptions and return
   `"An error occurred: ..."` as a successful string. Sanitize with
   `safe_error` and redact API keys with `redact_secret`.
3. **Validate inputs explicitly.** Do not use `value or default` when `0` or
   `False` are meaningful values; distinguish `None` from an explicit invalid
   value and raise `ToolError`.
4. **Load `.env` safely.** Use `load_env()` (`python-dotenv` with
   `override=False`). Read API keys lazily via `require_env` or at request time
   so missing credentials produce a clear `ToolError`.
5. **Declare annotations.** Mark read-only tools with
   `ToolAnnotations(readOnlyHint=True, openWorldHint=True)`; do not mark
   destructive tools read-only.
6. **Validate outbound URLs.** If a tool accepts arbitrary URLs, call
   `await validate_public_url(url)` from `servers.common` before any request.
   It rejects non-http(s) schemes, embedded credentials, control characters,
   local hostnames and non-public addresses. This is a pre-flight check, not a
   DNS pinning sandbox.
7. **Support both transports.** End with `run_server(mcp)`; it provides
   `--transport stdio|streamable-http`, `--host`, `--port`, `--path` and the
   `MCP_TRANSPORT`, `MCP_HOST`, `MCP_PORT`, `MCP_PATH` environment defaults.
8. **Preserve existing tool names.** Renaming a tool breaks MCP host
   integrations and saved prompts.
9. **Add tests.** Unit-test validation/formatting/normalization with fake async
   clients, and add a local stdio integration test if the server changes
   connection behavior.

## Testing the tool schema

```python
import asyncio
import servers.example_server as server


async def main():
    tools = await server.mcp.list_tools()
    print([(tool.name, tool.annotations) for tool in tools])


asyncio.run(main())
```

Do not add a `test_search()` block inside the server module; keep tests under
`tests/`.
