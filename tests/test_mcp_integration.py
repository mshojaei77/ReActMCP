"""MCP manager and transport tests (unit fakes + local stdio/HTTP integration)."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.types import CallToolResult, TextContent

from reactmcp.core.budget import CostGuard
from reactmcp.core.errors import (
    BudgetExceededError,
    ConfigurationError,
    MCPConnectionError,
    MCPDiscoveryError,
    MCPProtocolError,
    MCPToolError,
)
from reactmcp.core.events import EventKind, EventStatus
from reactmcp.mcp.manager import MCPManager, MCPServerConnection
from reactmcp.mcp.models import ToolCallResult
from reactmcp.observability.tracer import MemorySink, Tracer
from tests.helpers import load_test_config, make_tool

TEST_SERVER_SCRIPT = """
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

server = MCPServer(
    name="reactmcp-test",
    version="1.0.0",
    description="Local test MCP server for ReActMCP tests.",
)


@server.tool(
    name="echo",
    description="Echo text back.",
    annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
)
def echo(text: str) -> str:
    return "echo:" + text


@server.tool(
    name="fail",
    description="Always fails with a ToolError.",
    annotations=ToolAnnotations(read_only_hint=True),
)
def fail() -> str:
    raise ToolError("intentional failure")


@server.tool(
    name="mutate",
    description="Mutating tool with destructive annotation.",
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True),
)
def mutate(text: str) -> str:
    return "mutated:" + text


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "http":
        import uvicorn

        port = int(sys.argv[2])
        app = server.streamable_http_app()
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="error")
    else:
        server.run(transport="stdio")
"""


def _write_server_script(tmp_path: Path) -> Path:
    script = tmp_path / "test_mcp_server.py"
    script.write_text(TEST_SERVER_SCRIPT, encoding="utf-8")
    return script


def _stdio_server(script: Path, **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(script)],
        "timeout_seconds": 30,
    }
    data.update(extra)
    return data


# ---------------------------------------------------------------------------
# Unit tests with a fake MCP session
# ---------------------------------------------------------------------------


class FakeSession:
    def __init__(
        self,
        *,
        pages: list[SimpleNamespace] | None = None,
        list_error: Exception | None = None,
        call_result: Any = None,
        call_error: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self.pages = list(pages or [])
        self.list_error = list_error
        self.call_result = call_result
        self.call_error = call_error
        self.delay = delay
        self.list_calls: list[Any] = []
        self.call_calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self, params: Any = None) -> SimpleNamespace:
        self.list_calls.append(params)
        if self.list_error is not None:
            raise self.list_error
        if self.pages:
            return self.pages.pop(0)
        return SimpleNamespace(tools=[], next_cursor=None)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.call_calls.append((name, dict(arguments)))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.call_error is not None:
            raise self.call_error
        return self.call_result


def _fake_tool(
    name: str,
    *,
    description: str = "A tool",
    read_only: bool = True,
    destructive: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        description=description,
        input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
        annotations=SimpleNamespace(
            title=f"Title {name}",
            read_only_hint=read_only,
            destructive_hint=destructive,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )


def _connection_with_session(session: FakeSession, *, timeout: float = 5.0) -> MCPServerConnection:
    # Build a connection without spawning a process; inject the fake session.
    from reactmcp.core.config import StdioServerConfig

    conn = MCPServerConnection(
        "srv",
        StdioServerConfig(command=sys.executable, args=["-c", "pass"], timeout_seconds=timeout),
    )
    conn._connected = True
    conn._session = session
    return conn


class TestServerConnection:
    async def test_paginated_list_tools_and_annotations(self) -> None:
        session = FakeSession(
            pages=[
                SimpleNamespace(tools=[_fake_tool("first")], next_cursor="cursor-1"),
                SimpleNamespace(
                    tools=[_fake_tool("second", read_only=False, destructive=True)],
                    next_cursor=None,
                ),
            ]
        )
        conn = _connection_with_session(session)
        tools = await conn.list_tools()
        assert [tool.id for tool in tools] == ["srv.first", "srv.second"]
        assert [tool.model_name for tool in tools] == ["srv__first", "srv__second"]
        assert tools[0].annotations.read_only is True
        assert tools[0].annotations.title == "Title first"
        assert tools[1].annotations.read_only is False
        assert tools[1].annotations.destructive is True
        assert len(session.list_calls) == 2
        assert session.list_calls[0] is None
        assert getattr(session.list_calls[1], "cursor", None) == "cursor-1"

    async def test_repeated_cursor_stops_pagination(self) -> None:
        session = FakeSession(
            pages=[
                SimpleNamespace(tools=[_fake_tool("first")], next_cursor="same"),
                SimpleNamespace(tools=[_fake_tool("second")], next_cursor="same"),
            ]
        )
        conn = _connection_with_session(session)
        tools = await conn.list_tools()
        assert [tool.name for tool in tools] == ["first", "second"]
        assert len(session.list_calls) == 2

    async def test_list_tools_failure_is_discovery_error(self) -> None:
        session = FakeSession(list_error=RuntimeError("listing exploded"))
        conn = _connection_with_session(session)
        with pytest.raises(MCPDiscoveryError, match="Failed to list tools"):
            await conn.list_tools()

    async def test_call_tool_success_and_error_result(self) -> None:
        session = FakeSession(
            call_result=CallToolResult(
                content=[TextContent(type="text", text="hello result")],
                is_error=False,
            )
        )
        conn = _connection_with_session(session)
        result = await conn.call_tool("echo", {"text": "hi"})
        assert result.text == "hello result"
        assert result.is_error is False
        assert result.structured_content is None
        assert session.call_calls == [("echo", {"text": "hi"})]

        session.call_result = CallToolResult(
            content=[TextContent(type="text", text="tool said no")],
            is_error=True,
        )
        with pytest.raises(MCPToolError, match="tool said no"):
            await conn.call_tool("echo", {"text": "hi"})

    async def test_call_tool_structured_fallback_and_type_check(self) -> None:
        session = FakeSession(
            call_result=CallToolResult(
                content=[],
                structured_content={"answer": 42},
                is_error=False,
            )
        )
        conn = _connection_with_session(session)
        result = await conn.call_tool("echo", {})
        assert json.loads(result.text) == {"answer": 42}
        assert result.structured_content == {"answer": 42}

        session.call_result = object()
        with pytest.raises(MCPProtocolError, match="unexpected tool result type"):
            await conn.call_tool("echo", {})

    async def test_call_tool_exception_and_timeout_mapping(self) -> None:
        session = FakeSession(call_error=RuntimeError("transport failed"))
        conn = _connection_with_session(session)
        with pytest.raises(MCPConnectionError, match="failed"):
            await conn.call_tool("echo", {})

        slow_session = FakeSession(
            call_result=CallToolResult(
                content=[TextContent(type="text", text="late")], is_error=False
            ),
            delay=0.3,
        )
        slow_conn = _connection_with_session(slow_session, timeout=0.05)
        with pytest.raises(MCPToolError, match="timed out"):
            await slow_conn.call_tool("echo", {})


class TestManagerRetriesAndLifecycle:
    async def test_call_tool_retries_connection_errors(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr("reactmcp.mcp.manager.asyncio.sleep", fake_sleep)

        config = load_test_config(
            tmp_path,
            {
                "servers": {
                    "srv": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": ["-c", "pass"],
                        "trusted": True,
                        "max_retries": 2,
                    }
                }
            },
        )
        manager = MCPManager(config.enabled_servers)

        attempts = {"n": 0}

        class FlakyConnection:
            def __init__(self) -> None:
                self.closed = False

            async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
                del tool_name, arguments
                attempts["n"] += 1
                if attempts["n"] < 3:
                    raise MCPConnectionError("transient")
                from reactmcp.mcp.models import ToolCallResult

                return ToolCallResult(server="srv", tool="echo", text="ok")

            async def aclose(self) -> None:
                self.closed = True

        fake_conn = FlakyConnection()
        manager._connections["srv"] = fake_conn  # type: ignore[assignment]
        spec = make_tool(server="srv", name="echo")
        result = await manager.call_tool(spec, {"text": "hi"}, retry_safe=True)
        assert result.text == "ok"
        assert attempts["n"] == 3
        assert sleeps == [0.1, 0.2]
        await manager.aclose()
        assert fake_conn.closed is True
        assert manager.connected_servers == []

    async def test_call_tool_ignores_untrusted_retry_annotations(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fake_sleep(delay: float) -> None:
            raise AssertionError("mutating tool must not be retried by default")

        monkeypatch.setattr("reactmcp.mcp.manager.asyncio.sleep", fake_sleep)
        config = load_test_config(
            tmp_path,
            {
                "servers": {
                    "srv": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": ["-c", "pass"],
                        "trusted": False,
                        "max_retries": 2,
                    }
                }
            },
        )
        manager = MCPManager(config.enabled_servers)
        attempts = {"n": 0}

        class AlwaysFailing:
            async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
                del tool_name, arguments
                attempts["n"] += 1
                raise MCPConnectionError("down after possible execution")

            async def aclose(self) -> None:
                return None

        manager._connections["srv"] = AlwaysFailing()  # type: ignore[assignment]
        spec = make_tool(server="srv", name="echo", read_only=True, destructive=False)
        spec.annotations.idempotent = True
        with pytest.raises(MCPConnectionError, match="down after possible execution"):
            await manager.call_tool(spec, {"text": "hi"})
        assert attempts["n"] == 1
        await manager.aclose()

    async def test_each_retry_reserves_its_tool_cost(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fake_sleep(delay: float) -> None:
            return None

        monkeypatch.setattr("reactmcp.mcp.manager.asyncio.sleep", fake_sleep)
        config = load_test_config(
            tmp_path,
            {
                "servers": {
                    "srv": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": ["-c", "pass"],
                        "trusted": True,
                        "max_retries": 2,
                    }
                }
            },
        )
        guard = CostGuard(0.03, tool_costs={"srv.echo": 0.01})
        manager = MCPManager(
            config.enabled_servers, reserve_retry=lambda spec: guard.charge_tool(spec.id)
        )
        attempts = 0

        class FlakyConnection:
            async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
                nonlocal attempts
                del tool_name, arguments
                attempts += 1
                if attempts < 3:
                    raise MCPConnectionError("transient")
                return ToolCallResult(server="srv", tool="echo", text="ok")

            async def aclose(self) -> None:
                return None

        manager._connections["srv"] = FlakyConnection()  # type: ignore[assignment]
        spec = make_tool(server="srv", name="echo")
        guard.charge_tool(spec.id)

        result = await manager.call_tool(spec, {"text": "hi"}, retry_safe=True)

        assert result.text == "ok"
        assert attempts == 3
        assert guard.spent_usd == pytest.approx(0.03)
        assert len(guard.entries) == 3
        await manager.aclose()

    async def test_retry_budget_blocks_before_excess_dispatch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fake_sleep(delay: float) -> None:
            return None

        monkeypatch.setattr("reactmcp.mcp.manager.asyncio.sleep", fake_sleep)
        config = load_test_config(
            tmp_path,
            {
                "servers": {
                    "srv": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": ["-c", "pass"],
                        "trusted": True,
                        "max_retries": 2,
                    }
                }
            },
        )
        guard = CostGuard(0.02, tool_costs={"srv.echo": 0.01})
        manager = MCPManager(
            config.enabled_servers, reserve_retry=lambda spec: guard.charge_tool(spec.id)
        )
        attempts = 0

        class AlwaysFailing:
            async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
                nonlocal attempts
                del tool_name, arguments
                attempts += 1
                raise MCPConnectionError("transient")

            async def aclose(self) -> None:
                return None

        manager._connections["srv"] = AlwaysFailing()  # type: ignore[assignment]
        spec = make_tool(server="srv", name="echo")
        guard.charge_tool(spec.id)

        with pytest.raises(BudgetExceededError):
            await manager.call_tool(spec, {"text": "hi"}, retry_safe=True)

        assert attempts == 2
        assert guard.spent_usd == pytest.approx(0.02)
        await manager.aclose()

    async def test_manager_rejects_unapproved_mutating_retry(self, tmp_path: Path) -> None:
        config = load_test_config(
            tmp_path,
            {
                "servers": {
                    "srv": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": ["-c", "pass"],
                        "trusted": True,
                        "max_retries": 2,
                    }
                }
            },
        )
        with pytest.raises(ConfigurationError, match="approval-gated ToolInvoker"):
            MCPManager(config.enabled_servers, retry_mutating_tools=True)

    async def test_call_tool_exhausts_retries(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fake_sleep(delay: float) -> None:
            return None

        monkeypatch.setattr("reactmcp.mcp.manager.asyncio.sleep", fake_sleep)
        config = load_test_config(
            tmp_path,
            {
                "servers": {
                    "srv": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": ["-c", "pass"],
                        "trusted": True,
                        "max_retries": 1,
                    }
                }
            },
        )
        manager = MCPManager(config.enabled_servers)

        class BrokenConnection:
            def __init__(self) -> None:
                self.calls = 0

            async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
                del tool_name, arguments
                self.calls += 1
                raise MCPConnectionError("always down")

        fake_conn = BrokenConnection()
        manager._connections["srv"] = fake_conn  # type: ignore[assignment]
        spec = make_tool(server="srv", name="echo")
        with pytest.raises(MCPConnectionError, match="always down"):
            await manager.call_tool(spec, {"text": "hi"}, retry_safe=True)
        assert fake_conn.calls == 2

    async def test_call_tool_with_unconnected_server(self) -> None:
        manager = MCPManager({})
        spec = make_tool(server="srv", name="echo")
        with pytest.raises(MCPConnectionError, match="not connected"):
            await manager.call_tool(spec, {"text": "hi"})

    async def test_aclose_continues_after_connection_error(self, tmp_path: Path) -> None:
        config = load_test_config(
            tmp_path,
            {
                "servers": {
                    "a": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": ["-c", "pass"],
                    },
                    "b": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": ["-c", "pass"],
                    },
                }
            },
        )
        sink = MemorySink()
        tracer = Tracer(sinks=[sink])
        manager = MCPManager(config.enabled_servers, tracer=tracer)

        class CloseConnection:
            def __init__(self, name: str, fail: bool) -> None:
                self.name = name
                self.fail = fail
                self.closed = False

            async def aclose(self) -> None:
                self.closed = True
                if self.fail:
                    raise BaseException("teardown failure")

        first = CloseConnection("a", True)
        second = CloseConnection("b", False)
        manager._connections["a"] = first  # type: ignore[assignment]
        manager._connections["b"] = second  # type: ignore[assignment]
        await manager.aclose()
        assert first.closed is True
        assert second.closed is True
        assert manager.connected_servers == []
        closed_events = [event for event in sink.events if event.kind is EventKind.MCP_CLOSED]
        assert [event.data["server"] for event in closed_events] == ["b", "a"]
        assert closed_events[1].status is EventStatus.ERROR
        assert closed_events[0].status is EventStatus.OK


# ---------------------------------------------------------------------------
# Real local MCP servers over stdio and Streamable HTTP
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_stdio_server_discovery_call_and_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _write_server_script(tmp_path)
    config = load_test_config(tmp_path, {"servers": {"local": _stdio_server(script)}})
    sink = MemorySink()
    tracer = Tracer(sinks=[sink])
    manager = MCPManager(config.enabled_servers, tracer=tracer)
    try:
        tools, failures = await manager.discover_all()
        assert failures == []
        assert manager.connected_servers == ["local"]
        by_name = {tool.name: tool for tool in tools}
        assert set(by_name) == {"echo", "fail", "mutate"}
        echo_spec = by_name["echo"]
        assert echo_spec.id == "local.echo"
        assert echo_spec.model_name == "local__echo"
        assert echo_spec.description == "Echo text back."
        assert echo_spec.input_schema["properties"]["text"]["type"] == "string"
        assert echo_spec.input_schema["required"] == ["text"]
        assert echo_spec.annotations.read_only is True
        assert echo_spec.annotations.idempotent is True
        assert by_name["mutate"].annotations.read_only is False
        assert by_name["mutate"].annotations.destructive is True

        result = await manager.call_tool(echo_spec, {"text": "hello"})
        assert result.is_error is False
        assert result.text == "echo:hello"

        with pytest.raises(MCPToolError, match="intentional failure"):
            await manager.call_tool(by_name["fail"], {})

        mutate_result = await manager.call_tool(by_name["mutate"], {"text": "x"})
        assert mutate_result.text == "mutated:x"

        kinds = [event.kind for event in sink.events]
        assert EventKind.MCP_CONNECT in kinds
        assert EventKind.MCP_DISCOVER in kinds
    finally:
        await manager.aclose()
    assert manager.connected_servers == []
    assert any(event.kind is EventKind.MCP_CLOSED for event in sink.events)


@pytest.mark.integration
async def test_missing_required_env_is_isolated_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("REACTMCP_TEST_MISSING_ENV", raising=False)
    script = _write_server_script(tmp_path)
    config = load_test_config(
        tmp_path,
        {
            "servers": {
                "good": _stdio_server(script),
                "missing": _stdio_server(script, required_env=["REACTMCP_TEST_MISSING_ENV"]),
            }
        },
    )
    sink = MemorySink()
    manager = MCPManager(config.enabled_servers, tracer=Tracer(sinks=[sink]))
    try:
        tools, failures = await manager.discover_all()
        assert {tool.server for tool in tools} == {"good"}
        assert len(failures) == 1
        assert failures[0].server == "missing"
        assert failures[0].code == "missing_environment"
        assert "REACTMCP_TEST_MISSING_ENV" in failures[0].message
        assert manager.connected_servers == ["good"]

        good_echo = next(tool for tool in tools if tool.name == "echo")
        result = await manager.call_tool(good_echo, {"text": "still works"})
        assert result.text == "echo:still works"
    finally:
        await manager.aclose()
    error_events = [
        event
        for event in sink.events
        if event.kind is EventKind.MCP_CONNECT and event.status is EventStatus.ERROR
    ]
    assert len(error_events) == 1
    assert error_events[0].data["server"] == "missing"


@pytest.mark.integration
async def test_bad_command_is_isolated_failure(tmp_path: Path) -> None:
    config = load_test_config(
        tmp_path,
        {
            "servers": {
                "broken": {
                    "transport": "stdio",
                    "command": "reactmcp-definitely-missing-command-xyz",
                    "args": [],
                    "timeout_seconds": 5,
                }
            }
        },
    )
    manager = MCPManager(config.enabled_servers)
    try:
        tools, failures = await manager.discover_all()
        assert tools == []
        assert len(failures) == 1
        assert failures[0].server == "broken"
        assert failures[0].code == "connection_error"
    finally:
        await manager.aclose()
    assert manager.connected_servers == []


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        address = sock.getsockname()
        return int(address[1])


async def _wait_for_port(
    port: int, proc: subprocess.Popen[bytes], wait_seconds: float = 15.0
) -> None:
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            _stdout, stderr = proc.communicate(timeout=2)
            raise AssertionError(
                f"HTTP test server exited early ({proc.returncode}): "
                f"{stderr.decode(errors='replace')[:1000]}"
            )
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return
        except OSError:
            await asyncio.sleep(0.1)
    raise AssertionError("HTTP test server did not start in time")


def _stop_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


@pytest.mark.integration
async def test_streamable_http_server_discovery_and_call(tmp_path: Path) -> None:
    script = _write_server_script(tmp_path)
    port = _free_port()
    proc = subprocess.Popen(  # noqa: ASYNC220, S603 - test spawns a trusted local script
        [sys.executable, str(script), "http", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        cwd=str(tmp_path),
    )
    manager: MCPManager | None = None
    try:
        await _wait_for_port(port, proc)
        config = load_test_config(
            tmp_path,
            {
                "servers": {
                    "remote": {
                        "transport": "streamable_http",
                        "url": f"http://127.0.0.1:{port}/mcp",
                        "timeout_seconds": 30,
                    }
                }
            },
        )
        assert config.servers["remote"].transport == "streamable_http"
        manager = MCPManager(config.enabled_servers)
        tools, failures = await manager.discover_all()
        assert failures == []
        assert {tool.name for tool in tools} == {"echo", "fail", "mutate"}
        echo_spec = next(tool for tool in tools if tool.name == "echo")
        result = await manager.call_tool(echo_spec, {"text": "over http"})
        assert result.text == "echo:over http"
    finally:
        if manager is not None:
            await manager.aclose()
        _stop_process(proc)
        if proc.stderr is not None:
            proc.stderr.close()


@pytest.mark.integration
async def test_http_server_with_missing_header_env_is_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("REACTMCP_TEST_HEADER_TOKEN", raising=False)
    config = load_test_config(
        tmp_path,
        {
            "servers": {
                "remote": {
                    "transport": "streamable_http",
                    "url": "http://127.0.0.1:9/mcp",
                    "headers_env": {"Authorization": "REACTMCP_TEST_HEADER_TOKEN"},
                    "timeout_seconds": 5,
                }
            }
        },
    )
    manager = MCPManager(config.enabled_servers)
    try:
        tools, failures = await manager.discover_all()
        assert tools == []
        assert len(failures) == 1
        assert failures[0].code == "connection_error"
        assert "REACTMCP_TEST_HEADER_TOKEN" in failures[0].message
    finally:
        await manager.aclose()
