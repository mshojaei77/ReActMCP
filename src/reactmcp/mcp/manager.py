"""MCP server connections and lifecycle management.

Connections are opened and closed in the same asyncio task. MCP transports use
AnyIO task groups internally, which are task-affine; do not hand a live
connection to another task for closing.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from typing import Any

from pydantic import BaseModel, ConfigDict

from reactmcp.core.config import HttpServerConfig, ServerConfig, StdioServerConfig
from reactmcp.core.errors import (
    ConfigurationError,
    MCPConnectionError,
    MCPDiscoveryError,
    MCPError,
    MCPProtocolError,
    MCPToolError,
    ReActMCPError,
)
from reactmcp.core.events import EventKind, EventStatus
from reactmcp.core.security import redact_text, sanitize_text
from reactmcp.mcp.models import ToolAnnotationsInfo, ToolCallResult, ToolSpec, make_model_tool_name
from reactmcp.observability.tracer import Tracer


class ServerFailure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server: str
    code: str
    message: str


def _safe_message(exc: BaseException) -> str:
    text, _ = sanitize_text(redact_text(f"{type(exc).__name__}: {exc}"), max_chars=400)
    return text


def _extract_result(result: Any) -> tuple[str, Any]:
    content = getattr(result, "content", None)
    parts: list[str] = []
    if isinstance(content, list):
        for item in content:
            kind = getattr(item, "type", None)
            if kind == "text":
                parts.append(str(getattr(item, "text", "")))
            elif kind == "resource":
                resource = getattr(item, "resource", None)
                resource_text = getattr(resource, "text", None)
                parts.append(
                    resource_text
                    if isinstance(resource_text, str)
                    else "[embedded resource omitted]"
                )
            elif kind in {"image", "audio"}:
                parts.append(f"[{kind} content omitted]")
            else:
                parts.append(f"[{kind or 'unknown'} content omitted]")
    structured = getattr(result, "structured_content", None)
    text = "\n".join(part for part in parts if part)
    if not text and structured is not None:
        text = json.dumps(structured, ensure_ascii=False, indent=2, default=str)
    return text, structured


class MCPServerConnection:
    """One live MCP session (stdio or Streamable HTTP)."""

    def __init__(self, name: str, config: ServerConfig) -> None:
        self.name = name
        self.config = config
        self._stack: AsyncExitStack | None = None
        self._session: Any = None
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        if self._connected:
            return
        stack = AsyncExitStack()
        try:
            await stack.__aenter__()
            self._stack = stack
            read_stream, write_stream = await self._open_transport(stack)
            from mcp import ClientSession

            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            await asyncio.wait_for(session.initialize(), timeout=self.config.timeout_seconds)
            self._session = session
            self._connected = True
        except ReActMCPError:
            await self._close_stack()
            raise
        except Exception as exc:
            await self._close_stack()
            raise MCPConnectionError(
                f"Failed to connect to MCP server {self.name!r}",
                server=self.name,
                transport=self.config.transport,
                error_type=type(exc).__name__,
                detail=redact_text(str(exc))[:300],
            ) from exc

    async def _open_transport(self, stack: AsyncExitStack) -> tuple[Any, Any]:
        config = self.config
        if isinstance(config, StdioServerConfig):
            from mcp.client.stdio import StdioServerParameters, stdio_client

            params = StdioServerParameters(
                command=config.command,
                args=list(config.args),
                env=dict(config.env) if config.env else None,
                cwd=config.cwd,
                encoding=config.encoding,
                encoding_error_handler=config.encoding_error_handler,
            )
            streams = await stack.enter_async_context(stdio_client(params))
            return streams[0], streams[1]
        if isinstance(config, HttpServerConfig):
            import httpx2
            from mcp.client.streamable_http import streamable_http_client

            headers = dict(config.headers)
            for header, env_name in config.headers_env.items():
                value = os.environ.get(env_name)
                if not value:
                    raise ConfigurationError(
                        f"Missing environment variable {env_name!r} for header "
                        f"{header!r} of server {self.name!r}",
                        env_var=env_name,
                        server=self.name,
                    )
                headers[header] = value
            http_client = httpx2.AsyncClient(
                headers=headers,
                verify=config.verify_tls,
                timeout=httpx2.Timeout(config.timeout_seconds, read=None),
                follow_redirects=False,
            )
            await stack.enter_async_context(http_client)
            streams = await stack.enter_async_context(
                streamable_http_client(config.url, http_client=http_client)
            )
            return streams[0], streams[1]
        raise ConfigurationError(
            f"Unsupported transport for server {self.name!r}"
        )  # pragma: no cover

    async def _close_stack(self) -> None:
        stack, self._stack = self._stack, None
        self._session = None
        self._connected = False
        if stack is not None:
            try:
                await stack.aclose()
            except BaseException as exc:  # pragma: no cover - best-effort teardown
                # AnyIO raises BaseExceptionGroup on teardown failures; never hide
                # the original error.
                if isinstance(exc, asyncio.CancelledError):
                    raise
        return None

    async def aclose(self) -> None:
        await self._close_stack()

    async def __aenter__(self) -> MCPServerConnection:
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    def _require_session(self) -> Any:
        if not self._connected or self._session is None:
            raise MCPConnectionError(f"MCP server {self.name!r} is not connected", server=self.name)
        return self._session

    async def list_tools(self) -> list[ToolSpec]:
        session = self._require_session()
        from mcp import types as mcp_types

        tools: list[ToolSpec] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        params_cls = getattr(mcp_types, "PaginatedRequestParams", None)
        for _ in range(100):
            try:
                if cursor is None or params_cls is None:
                    result = await asyncio.wait_for(
                        session.list_tools(), timeout=self.config.timeout_seconds
                    )
                else:
                    result = await asyncio.wait_for(
                        session.list_tools(params=params_cls(cursor=cursor)),
                        timeout=self.config.timeout_seconds,
                    )
            except Exception as exc:
                raise MCPDiscoveryError(
                    f"Failed to list tools from MCP server {self.name!r}",
                    server=self.name,
                    error_type=type(exc).__name__,
                ) from exc
            for tool in getattr(result, "tools", []) or []:
                raw_schema = getattr(tool, "input_schema", None)
                schema = (
                    dict(raw_schema)
                    if isinstance(raw_schema, dict)
                    else {"type": "object", "properties": {}}
                )
                annotations = getattr(tool, "annotations", None)
                info = ToolAnnotationsInfo(
                    title=getattr(annotations, "title", None) if annotations is not None else None,
                    read_only=bool(getattr(annotations, "read_only_hint", False))
                    if annotations is not None
                    else False,
                    destructive=bool(getattr(annotations, "destructive_hint", False))
                    if annotations is not None
                    else False,
                    idempotent=bool(getattr(annotations, "idempotent_hint", False))
                    if annotations is not None
                    else False,
                    open_world=bool(getattr(annotations, "open_world_hint", False))
                    if annotations is not None
                    else False,
                )
                name = str(getattr(tool, "name", ""))
                if not name:
                    continue
                tools.append(
                    ToolSpec(
                        server=self.name,
                        name=name,
                        model_name=make_model_tool_name(self.name, name),
                        description=str(getattr(tool, "description", "") or ""),
                        input_schema=schema,
                        annotations=info,
                    )
                )
            next_cursor = getattr(result, "next_cursor", None)
            if not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor = str(next_cursor)
        return tools

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> ToolCallResult:
        session = self._require_session()
        from mcp.types import CallToolResult

        try:
            result = await asyncio.wait_for(
                session.call_tool(tool_name, arguments),
                timeout=self.config.timeout_seconds,
            )
        except TimeoutError as exc:
            raise MCPToolError(
                f"Tool call timed out after {self.config.timeout_seconds}s",
                server=self.name,
                tool=tool_name,
            ) from exc
        except Exception as exc:
            raise MCPConnectionError(
                f"Tool call to MCP server {self.name!r} failed",
                server=self.name,
                tool=tool_name,
                error_type=type(exc).__name__,
            ) from exc
        if not isinstance(result, CallToolResult):
            raise MCPProtocolError(
                "MCP server returned an unexpected tool result type",
                server=self.name,
                tool=tool_name,
            )
        text, structured = _extract_result(result)
        if result.is_error:
            raise MCPToolError(
                text or "MCP tool returned an error",
                server=self.name,
                tool=tool_name,
            )
        return ToolCallResult(
            server=self.name,
            tool=tool_name,
            text=text,
            structured_content=structured,
            is_error=False,
        )


class MCPManager:
    """Connects configured servers, discovers tools and routes tool calls."""

    def __init__(
        self,
        servers: Mapping[str, ServerConfig],
        *,
        tracer: Tracer | None = None,
        retry_mutating_tools: bool = False,
        reserve_retry: Callable[[ToolSpec], object] | None = None,
    ) -> None:
        if retry_mutating_tools:
            raise ConfigurationError(
                "MCPManager cannot retry potentially mutating tools. "
                "Use the approval-gated ToolInvoker recovery path."
            )
        self._reserve_retry = reserve_retry
        self._configs = dict(servers)
        self._tracer = tracer
        self._connections: dict[str, MCPServerConnection] = {}
        self._failures: list[ServerFailure] = []

    @property
    def failures(self) -> list[ServerFailure]:
        return list(self._failures)

    @property
    def connected_servers(self) -> list[str]:
        return sorted(self._connections)

    def _emit(
        self,
        kind: EventKind,
        *,
        status: EventStatus | None = None,
        latency_ms: float | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        if self._tracer is not None:
            self._tracer.emit(kind, status=status, latency_ms=latency_ms, data=data)

    async def discover_all(self) -> tuple[list[ToolSpec], list[ServerFailure]]:
        """Connect every enabled server sequentially and discover its tools.

        A failure on one server is recorded and does not prevent discovery from
        the others. Connections are opened in the caller's task.
        """
        all_tools: list[ToolSpec] = []
        failures: list[ServerFailure] = []
        for name in sorted(self._configs):
            config = self._configs[name]
            if not config.enabled:
                continue
            started = time.perf_counter()
            server_tools = await self._discover_one(name, config)
            latency = round((time.perf_counter() - started) * 1000, 3)
            if isinstance(server_tools, ServerFailure):
                failures.append(server_tools)
                continue
            all_tools.extend(server_tools)
            self._emit(
                EventKind.MCP_DISCOVER,
                status=EventStatus.OK,
                latency_ms=latency,
                data={"server": name, "tools": len(server_tools)},
            )
        self._failures = failures
        return all_tools, failures

    async def _discover_one(
        self, name: str, config: ServerConfig
    ) -> list[ToolSpec] | ServerFailure:
        started = time.perf_counter()
        missing = [env for env in config.required_env if not os.environ.get(env)]
        if missing:
            failure = ServerFailure(
                server=name,
                code="missing_environment",
                message="Missing required environment variables: " + ", ".join(missing),
            )
            self._emit(
                EventKind.MCP_CONNECT,
                status=EventStatus.ERROR,
                latency_ms=round((time.perf_counter() - started) * 1000, 3),
                data={"server": name, "transport": config.transport, "error": failure.message},
            )
            return failure

        connection = MCPServerConnection(name, config)
        try:
            await connection.connect()
        except Exception as exc:
            failure = ServerFailure(
                server=name, code="connection_error", message=_safe_message(exc)
            )
            self._emit(
                EventKind.MCP_CONNECT,
                status=EventStatus.ERROR,
                latency_ms=round((time.perf_counter() - started) * 1000, 3),
                data={"server": name, "transport": config.transport, "error": failure.message},
            )
            return failure

        self._emit(
            EventKind.MCP_CONNECT,
            status=EventStatus.OK,
            latency_ms=round((time.perf_counter() - started) * 1000, 3),
            data={"server": name, "transport": config.transport},
        )
        try:
            tools = await connection.list_tools()
        except Exception as exc:
            await connection.aclose()
            failure = ServerFailure(server=name, code="discovery_error", message=_safe_message(exc))
            self._emit(
                EventKind.MCP_DISCOVER,
                status=EventStatus.ERROR,
                data={"server": name, "error": failure.message},
            )
            return failure
        self._connections[name] = connection
        return tools

    async def call_tool(
        self, spec: ToolSpec, arguments: dict[str, Any], *, retry_safe: bool = False
    ) -> ToolCallResult:
        connection = self._connections.get(spec.server)
        if connection is None:
            raise MCPConnectionError(
                f"MCP server {spec.server!r} is not connected", server=spec.server
            )
        config = self._configs[spec.server]
        # The invoker supplies this only after local policy classifies the call
        # as read-only. Remote idempotent hints do not make a mutation replayable.
        attempts = (config.max_retries + 1) if retry_safe else 1
        last_error: MCPConnectionError | None = None
        for attempt in range(attempts):
            try:
                return await connection.call_tool(spec.name, arguments)
            except MCPConnectionError as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.1 * (2**attempt))
                    if self._reserve_retry:
                        self._reserve_retry(spec)
                    continue
                raise
        assert last_error is not None  # pragma: no cover - loop always returns or raises
        raise last_error

    async def aclose(self) -> None:
        for name in reversed(self._connections):
            connection = self._connections[name]
            try:
                await connection.aclose()
            except BaseException as exc:
                if isinstance(exc, asyncio.CancelledError):
                    raise
                self._emit(
                    EventKind.MCP_CLOSED,
                    status=EventStatus.ERROR,
                    data={"server": name, "error": _safe_message(exc)},
                )
                continue
            self._emit(EventKind.MCP_CLOSED, status=EventStatus.OK, data={"server": name})
        self._connections.clear()
        return None

    async def __aenter__(self) -> MCPManager:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()


__all__ = ["MCPError", "MCPManager", "MCPServerConnection", "ServerFailure"]
