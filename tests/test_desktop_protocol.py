"""Protocol, dispatcher and sidecar tests for the desktop IPC boundary."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from reactmcp.desktop.backend import Backend
from reactmcp.desktop.dispatcher import Dispatcher
from reactmcp.desktop.protocol import (
    MAX_MESSAGE_BYTES,
    ProtocolError,
    Request,
    fail,
    parse_request,
)

SOURCE_ROOT = str(Path(__file__).resolve().parents[1] / "src")


class FakeRunner:
    def __init__(self, *, delay: float = 0.0, reply: str = "hello from the engine") -> None:
        self.delay = delay
        self.reply = reply
        self.calls: list[str] = []

    async def run(self, goal: str, history: list[dict], context: str) -> str:
        self.calls.append(goal)
        await asyncio.sleep(self.delay)
        return self.reply


def make_backend(tmp_path: Path, **kwargs: object) -> Backend:
    return Backend(
        db_path=tmp_path / "reactor.db",
        config_path=None,
        runner=kwargs.get("runner", FakeRunner()),  # type: ignore[arg-type]
    )


async def call(dispatcher: Dispatcher, method: str, params: dict, request_id: str = "1"):
    response = await dispatcher.dispatch(
        Request(protocol_version=1, id=request_id, method=method, params=params)
    )
    if response.error is not None:
        raise AssertionError(f"{method} failed: {response.error.code}: {response.error.message}")
    return response.result


async def call_raw(dispatcher: Dispatcher, method: str, params: dict, request_id: str = "1"):
    return await dispatcher.dispatch(
        Request(protocol_version=1, id=request_id, method=method, params=params)
    )


async def test_hello_health_and_settings(tmp_path: Path) -> None:
    backend = make_backend(tmp_path)
    dispatcher = Dispatcher(backend)
    try:
        hello = await call(dispatcher, "system.hello", {})
        assert hello["protocol_version"] == 1
        assert hello["capabilities"]["streaming"] is False

        health = await call(dispatcher, "system.health", {})
        assert health["ok"] is True
        assert health["streaming_supported"] is False
        assert health["runtime"]["task_engine"] is False
        assert health["runtime"]["bundled_runtime"] is False

        settings = await call(dispatcher, "settings.get", {})
        assert settings["history_limit"] == 8
        updated = await call(dispatcher, "settings.update", {"history_limit": 4, "memory_limit": 2})
        assert updated["settings"]["history_limit"] == 4
        assert updated["settings"]["memory_limit"] == 2
    finally:
        backend.shutdown()


async def test_chat_uses_real_chat_service_and_persists(tmp_path: Path) -> None:
    runner = FakeRunner(reply="the answer")
    backend = make_backend(tmp_path, runner=runner)
    dispatcher = Dispatcher(backend)
    try:
        first = await call(
            dispatcher,
            "chat.send",
            {"text": "What is 2+2?", "execution_id": "exec-1"},
        )
        assert first["reply"] == "the answer"
        assert first["conversation_id"]
        assert runner.calls == ["What is 2+2?"]

        history = await call(
            dispatcher, "chat.history", {"conversation_id": first["conversation_id"]}
        )
        assert [message["role"] for message in history["messages"]] == [
            "user",
            "assistant",
        ]
        assert history["messages"][-1]["content"] == "the answer"

        conversations = await call(dispatcher, "chat.conversations.list", {})
        assert any(c["id"] == first["conversation_id"] for c in conversations["conversations"])

        deleted = await call(
            dispatcher,
            "chat.conversations.delete",
            {"conversation_id": first["conversation_id"]},
        )
        assert deleted["deleted"] is True
        history_after = await call(
            dispatcher, "chat.history", {"conversation_id": first["conversation_id"]}
        )
        assert history_after["messages"] == []
    finally:
        backend.shutdown()


async def test_cancellation_acknowledges_and_stops_execution(tmp_path: Path) -> None:
    backend = make_backend(tmp_path, runner=FakeRunner(delay=30, reply="late"))
    dispatcher = Dispatcher(backend)
    try:
        task = asyncio.create_task(
            call_raw(
                dispatcher,
                "chat.send",
                {"text": "slow", "execution_id": "exec-slow"},
                "req-slow",
            )
        )
        for _ in range(50):
            if "exec-slow" in backend._executions:
                break
            await asyncio.sleep(0.01)
        assert "exec-slow" in backend._executions

        cancelled = await call(
            dispatcher, "chat.cancel", {"execution_id": "exec-slow"}, "req-cancel"
        )
        assert cancelled["cancelled"] is True

        response = await asyncio.wait_for(task, timeout=5)
        assert response.error is not None
        assert response.error.code == "CANCELLED"
    finally:
        backend.shutdown()


async def test_unknown_method_and_invalid_params(tmp_path: Path) -> None:
    backend = make_backend(tmp_path)
    dispatcher = Dispatcher(backend)
    try:
        unknown = await call_raw(dispatcher, "does.not.exist", {})
        assert unknown.error is not None
        assert unknown.error.code == "METHOD_NOT_FOUND"

        invalid = await call_raw(dispatcher, "chat.send", {"execution_id": "x"})
        assert invalid.error is not None
        assert invalid.error.code == "INVALID_PARAMS"

        bad_setting = await call_raw(dispatcher, "settings.update", {"history_limit": 1000})
        assert bad_setting.error is not None
        assert bad_setting.error.code == "INVALID_PARAMS"
    finally:
        backend.shutdown()


async def test_providers_tasks_and_integrations_are_real_reads(tmp_path: Path) -> None:
    backend = make_backend(tmp_path)
    dispatcher = Dispatcher(backend)
    try:
        providers = await call(dispatcher, "provider.list", {})
        assert providers["configured"] is False
        status = await call(dispatcher, "provider.status", {})
        assert status["configured"] is False

        tasks = await call(dispatcher, "task.list", {})
        assert tasks["tasks"] == []

        integrations = await call(dispatcher, "integrations.catalog", {})
        assert {item["id"] for item in integrations["integrations"]} >= {
            "exa",
            "firecrawl",
            "gmail",
        }
        connections = await call(dispatcher, "integrations.connections", {})
        assert connections["connections"] == []
    finally:
        backend.shutdown()


def test_protocol_rejects_version_unknown_fields_and_oversize() -> None:
    request = parse_request(
        json.dumps(
            {
                "protocol_version": 1,
                "id": "1",
                "method": "system.hello",
                "params": {},
            }
        )
    )
    assert request.method == "system.hello"

    with pytest.raises(ProtocolError):
        parse_request(
            json.dumps(
                {
                    "protocol_version": 2,
                    "id": "1",
                    "method": "system.hello",
                    "params": {},
                }
            )
        )
    with pytest.raises(ProtocolError):
        parse_request(
            json.dumps(
                {
                    "protocol_version": 1,
                    "id": "1",
                    "method": "system.hello",
                    "params": {},
                    "extra": True,
                }
            )
        )
    with pytest.raises(Exception) as excinfo:
        parse_request("x" * (MAX_MESSAGE_BYTES + 1))
    assert "maximum size" in str(excinfo.value)


def test_fail_envelope_is_structured() -> None:
    response = fail("bad", "METHOD_NOT_FOUND", "nope", data={"method": "x"})
    assert response.id == "bad"
    assert response.error is not None
    assert response.error.code == "METHOD_NOT_FOUND"


async def test_sidecar_subprocess_roundtrip(tmp_path: Path) -> None:
    env = os.environ.copy()
    env["REACTOR_DATA_DIR"] = str(tmp_path / "data")
    env["PYTHONPATH"] = SOURCE_ROOT
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "reactmcp.desktop.entrypoint",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    assert process.stdin is not None and process.stdout is not None

    async def request(method: str, params: dict, request_id: str) -> dict:
        process.stdin.write(
            (
                json.dumps(
                    {"protocol_version": 1, "id": request_id, "method": method, "params": params}
                )
                + "\n"
            ).encode()
        )
        await process.stdin.drain()
        while True:
            line = await asyncio.wait_for(process.stdout.readline(), timeout=10)
            response = json.loads(line)
            if response.get("type") == "response" and response.get("id") == request_id:
                return response

    try:
        hello = await request("system.hello", {}, "hello-1")
        assert hello["id"] == "hello-1"
        assert hello["result"]["protocol_version"] == 1

        ready_events = 0
        while True:
            try:
                line = await asyncio.wait_for(process.stdout.readline(), timeout=0.1)
            except TimeoutError:
                break
            if not line:
                break
            message = json.loads(line)
            if message.get("event") == "system.ready":
                ready_events += 1
        assert ready_events == 1

        listing = await request("chat.conversations.list", {}, "list-1")
        assert listing["result"]["conversations"] == []

        shutdown = await request("system.shutdown", {}, "shutdown-1")
        assert shutdown["result"] == {"shutdown": True}
    finally:
        if process.stdin is not None and not process.stdin.is_closing():
            process.stdin.close()
        await asyncio.wait_for(process.wait(), timeout=5)
