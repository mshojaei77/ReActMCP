"""Agent runtime tests with a scripted chat model and a fake MCP manager."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from reactmcp.agents.runtime import AgentRuntime, _extract_answer, _load_system_prompt
from reactmcp.core.config import ModelProvider, ModelSettings, ReActMCPConfig, load_config
from reactmcp.core.errors import ConfigurationError, MCPToolError
from reactmcp.core.events import EventKind, EventStatus
from reactmcp.decisions.models import DecisionTask
from reactmcp.decisions.telemetry import read_decision_records
from reactmcp.mcp.manager import ServerFailure
from reactmcp.mcp.models import ToolCallResult, ToolSpec
from reactmcp.observability.tracer import read_trace
from tests.helpers import base_config_data, deep_merge, load_test_config, make_tool, write_config


class ScriptedChatModel(BaseChatModel):
    """Minimal deterministic chat model for driving ``create_agent`` in tests."""

    script: list[AIMessage] = Field(default_factory=list)
    final: AIMessage | None = None
    delay: float = 0.0
    seen_messages: list[list[Any]] = Field(default_factory=list)
    bound_tool_names: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedChatModel:
        del kwargs
        self.bound_tool_names = [tool.name for tool in tools]
        return self

    def _generate(
        self,
        messages: Any,
        stop: Any = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        self.seen_messages.append(list(messages))
        if self.script:
            message = self.script.pop(0)
        elif self.final is not None:
            message = self.final
        else:
            message = AIMessage(content="Default final answer from the scripted model.")
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _agenerate(
        self,
        messages: Any,
        stop: Any = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        return self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


class FakeMCPManager:
    def __init__(
        self,
        *,
        tools: list[ToolSpec] | None = None,
        failures: list[ServerFailure] | None = None,
        responses: list[Any] | None = None,
        discover_error: Exception | None = None,
        aclose_error: Exception | None = None,
    ) -> None:
        self.tools = list(tools or [])
        self.failures = list(failures or [])
        self.responses = list(responses) if responses is not None else ["tool result"]
        self.discover_error = discover_error
        self.aclose_error = aclose_error
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.discovered = False
        self.closed = False

    async def discover_all(self) -> tuple[list[ToolSpec], list[ServerFailure]]:
        self.discovered = True
        if self.discover_error is not None:
            raise self.discover_error
        return self.tools, self.failures

    async def call_tool(
        self, spec: ToolSpec, arguments: dict[str, Any], *, retry_safe: bool = False
    ) -> ToolCallResult:
        del retry_safe
        self.calls.append((spec.id, dict(arguments)))
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, str):
            return ToolCallResult(server=spec.server, tool=spec.name, text=item)
        return cast(ToolCallResult, item)

    async def aclose(self) -> None:
        self.closed = True
        if self.aclose_error is not None:
            raise self.aclose_error


def _server_config() -> dict[str, Any]:
    return {
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-c", "pass"],
        "trusted": False,
    }


def _config(
    tmp_path: Path,
    *,
    models: dict[str, Any] | None = None,
    servers: dict[str, Any] | None = None,
    decisions: dict[str, Any] | None = None,
    execution: dict[str, Any] | None = None,
    observability: dict[str, Any] | None = None,
    agent: dict[str, Any] | None = None,
    policies: dict[str, Any] | None = None,
) -> ReActMCPConfig:
    base = base_config_data()
    if models is not None:
        base["models"] = models
        base["default_model"] = next(iter(models))
    overrides: dict[str, Any] = {
        "servers": servers if servers is not None else {},
        "policies": {"read_only_tools": ["srv.echo"]},
        "observability": {
            "enabled": True,
            "trace_dir": str(tmp_path / "traces"),
            **(observability or {}),
        },
    }
    if decisions is not None:
        overrides["decisions"] = decisions
    if execution is not None:
        overrides["execution"] = execution
    if agent is not None:
        overrides["agent"] = agent
    if policies is not None:
        overrides["policies"] = {"read_only_tools": ["srv.echo"], **policies}
    path = write_config(tmp_path, overrides, base=base)
    return load_config(path, env={}, load_env_file=False)


def _install_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    model: ScriptedChatModel,
    manager: FakeMCPManager,
    build_calls: list[dict[str, Any]] | None = None,
    manager_args: list[dict[str, Any]] | None = None,
) -> None:
    def fake_build(
        settings: ModelSettings,
        *,
        config_name: str = "model",
        env: Mapping[str, str] | None = None,
        streaming: bool = False,
        require_tool_calling: bool = True,
    ) -> ScriptedChatModel:
        del env, streaming
        if build_calls is not None:
            build_calls.append(
                {
                    "config_name": config_name,
                    "model": settings.model,
                    "require_tool_calling": require_tool_calling,
                }
            )
        return model

    def fake_manager(
        servers: Mapping[str, Any],
        *,
        tracer: Any = None,
        retry_mutating_tools: bool = False,
        reserve_retry: Any = None,
    ) -> FakeMCPManager:
        del tracer, retry_mutating_tools
        if manager_args is not None:
            manager_args.append({"servers": sorted(servers)})
        return manager

    monkeypatch.setattr("reactmcp.providers.models.base.build_chat_model", fake_build)
    monkeypatch.setattr("reactmcp.agents.runtime.MCPManager", fake_manager)


def _usage(input_tokens: int, output_tokens: int) -> dict[str, int]:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }


def _priced_models(**overrides: Any) -> dict[str, Any]:
    settings: dict[str, Any] = {
        "provider": "openai",
        "model": "test-model",
        "api_key_env": "TEST_API_KEY",
        "input_usd_per_mtok": 1.0,
        "output_usd_per_mtok": 1.0,
    }
    settings.update(overrides)
    return {"default": settings}


GOOD_ANSWER = "A complete answer with enough detail to pass result evaluation cleanly."


# ---------------------------------------------------------------------------
# Validation and helpers
# ---------------------------------------------------------------------------


class TestRuntimeValidation:
    async def test_empty_goal_is_rejected(self, tmp_path: Path) -> None:
        runtime = AgentRuntime(_config(tmp_path))
        with pytest.raises(ConfigurationError, match="Goal"):
            await runtime.run("   ")

    async def test_non_positive_budget_is_rejected(self, tmp_path: Path) -> None:
        runtime = AgentRuntime(_config(tmp_path))
        with pytest.raises(ConfigurationError, match="max_usd"):
            await runtime.run("do something", max_usd=0)
        with pytest.raises(ConfigurationError, match="max_usd"):
            await runtime.run("do something", max_usd=-1.0)

    async def test_unknown_model_override_is_rejected(self, tmp_path: Path) -> None:
        runtime = AgentRuntime(_config(tmp_path))
        with pytest.raises(ConfigurationError, match="not defined"):
            await runtime.run("do something", model_override="does-not-exist")

    async def test_system_prompt_file_and_untrusted_note(self, tmp_path: Path) -> None:
        prompt_file = tmp_path / "prompt.txt"
        prompt_file.write_text("Custom prompt without safety note.", encoding="utf-8")
        config = _config(tmp_path, agent={"system_prompt_path": "prompt.txt"})
        loaded = _load_system_prompt(config)
        assert loaded.startswith("Custom prompt without safety note.")
        assert "untrusted_tool_output" in loaded

        prompt_file.write_text("Prompt already mentions untrusted_tool_output.", encoding="utf-8")
        assert _load_system_prompt(config) == "Prompt already mentions untrusted_tool_output."

    def test_system_prompt_missing_file_is_config_error(self, tmp_path: Path) -> None:
        config = _config(tmp_path, agent={"system_prompt_path": "missing.txt"})
        with pytest.raises(ConfigurationError, match="Cannot read system prompt"):
            _load_system_prompt(config)

    def test_extract_answer_handles_text_blocks(self) -> None:
        messages = [
            AIMessage(content="first"),
            AIMessage(content=[{"type": "text", "text": "second"}]),
            AIMessage(content="   "),
        ]
        assert _extract_answer(messages) == "second"
        assert _extract_answer([AIMessage(content="")]) == ""


# ---------------------------------------------------------------------------
# Core lifecycle
# ---------------------------------------------------------------------------


class TestRuntimeLifecycle:
    async def test_direct_answer_writes_trace_and_closes_manager(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(tmp_path, decisions={"enabled": False})
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)])
        manager = FakeMCPManager()
        build_calls: list[dict[str, Any]] = []
        manager_args: list[dict[str, Any]] = []
        _install_fakes(
            monkeypatch,
            model=model,
            manager=manager,
            build_calls=build_calls,
            manager_args=manager_args,
        )

        result = await AgentRuntime(config).run("Say hello")

        assert result.status == "ok"
        assert result.answer == GOOD_ANSWER
        assert result.model == "test-model"
        assert result.model_config_name == "default"
        assert result.profile == "hybrid"
        assert result.tools_available == 0
        assert result.tools_used == 0
        assert result.needs_review is False
        assert result.error is None
        assert result.server_failures == []
        assert result.trace_path is not None

        assert manager.discovered is True
        assert manager.closed is True
        assert manager_args == [{"servers": []}]
        assert build_calls == [
            {"config_name": "default", "model": "test-model", "require_tool_calling": True}
        ]

        trace_path = Path(result.trace_path)
        assert trace_path.is_file()  # noqa: ASYNC240 - single local stat in a test
        events = read_trace(trace_path)
        kinds = [event.kind for event in events]
        assert kinds[0] is EventKind.RUN_STARTED
        assert EventKind.CONFIG_LOADED in kinds
        assert EventKind.AGENT_STARTED in kinds
        assert EventKind.BUDGET_UPDATED in kinds
        assert kinds[-1] is EventKind.RUN_COMPLETED
        assert events[-1].status is EventStatus.OK
        assert events[-1].data["status"] == "ok"
        assert events[-1].data["answer_chars"] == len(GOOD_ANSWER)
        assert all(event.run_id == result.run_id for event in events)

        # No model usage was reported: recorded as an unpriced call, not hidden.
        assert result.budget["max_usd"] == 1.0
        assert result.budget["unpriced_model_calls"] == 1
        assert result.budget["spent_usd"] == 0.0

    async def test_tracing_disabled_produces_no_trace_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(
            tmp_path,
            decisions={"enabled": False},
            observability={"enabled": False},
        )
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)])
        manager = FakeMCPManager()
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config).run("Say hello")

        assert result.status == "ok"
        assert result.trace_path is None
        assert not (tmp_path / "traces").exists()

    async def test_decisions_enabled_records_telemetry_and_evaluation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        models = {
            "default": {
                "provider": "openai",
                "model": "test-model",
                "api_key_env": "TEST_API_KEY",
            },
            "alt": {
                "provider": "openai",
                "model": "alt-model",
                "api_key_env": "TEST_API_KEY",
            },
        }
        config = _config(
            tmp_path,
            models=models,
            decisions={"enabled": True, "provider": "deterministic"},
        )
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)])
        manager = FakeMCPManager()
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config, env={}).run("Explain something")

        assert result.status == "ok"
        assert result.needs_review is False
        assert result.evaluation is not None
        assert result.evaluation["task"] == "result_evaluation"
        assert result.evaluation["value"] == 2.0
        assert result.evaluation["normalized"] == 1.0
        assert result.evaluation["provider"] == "deterministic"
        assert result.decision_summary["total"] >= 2
        assert result.decision_summary["success_rate"] == 1.0
        assert result.trace_path is not None

        trace_path = Path(result.trace_path)
        decisions_path = trace_path.with_name(f"{trace_path.stem}.decisions.jsonl")
        assert decisions_path.is_file()
        records = read_decision_records(decisions_path)
        tasks = {record.task for record in records}
        assert DecisionTask.MODEL_ROUTING in tasks
        assert DecisionTask.RESULT_EVALUATION in tasks
        assert all(record.run_id == result.run_id for record in records)

        events = read_trace(trace_path)
        kinds = {event.kind for event in events}
        assert EventKind.MODEL_ROUTED in kinds
        assert EventKind.DECISION_REQUESTED in kinds
        assert EventKind.DECISION_COMPLETED in kinds
        assert EventKind.RESULT_EVALUATED in kinds
        routed = next(event for event in events if event.kind is EventKind.MODEL_ROUTED)
        assert routed.data["requested"] == "default"
        assert routed.data["selected"] == "default"
        assert routed.data["provider_used"] == "deterministic"
        evaluated = next(event for event in events if event.kind is EventKind.RESULT_EVALUATED)
        assert evaluated.status is EventStatus.OK
        assert evaluated.data["flagged"] is False

    async def test_empty_answer_flags_needs_review(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(tmp_path, decisions={"enabled": True, "provider": "deterministic"})
        model = ScriptedChatModel(script=[AIMessage(content="")])
        manager = FakeMCPManager()
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config, env={}).run("Explain something")

        assert result.status == "needs_review"
        assert result.needs_review is True
        assert result.answer == ""
        assert result.evaluation is not None
        assert result.evaluation["value"] == 0.0
        assert result.evaluation["normalized"] == 0.0
        assert result.trace_path is not None
        events = read_trace(result.trace_path)
        assert events[-1].kind is EventKind.RUN_COMPLETED
        assert events[-1].status is EventStatus.PENDING

    async def test_short_answer_low_confidence_escalates_to_needs_review(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(tmp_path, decisions={"enabled": True, "provider": "deterministic"})
        model = ScriptedChatModel(script=[AIMessage(content="Short answer.")])
        manager = FakeMCPManager()
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config, env={}).run("Explain something")

        # The deterministic evaluator scores a short answer 1/2 with confidence 0.55,
        # below min_confidence (0.7): default escalate policy withholds the value
        # and the runtime flags the run for review.
        assert result.status == "needs_review"
        assert result.needs_review is True
        assert result.evaluation is not None
        assert result.evaluation["value"] is None
        assert result.evaluation["normalized"] is None
        assert result.evaluation["low_confidence"] is True
        assert result.evaluation["requires_escalation"] is True

    async def test_routing_fallback_to_eligible_model(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        models = {
            "default": {
                "provider": "openai",
                "model": "no-tools-model",
                "api_key_env": "TEST_API_KEY",
                "capabilities": {"tool_calling": False},
            },
            "alt": {
                "provider": "openai",
                "model": "alt-model",
                "api_key_env": "TEST_API_KEY",
                "capabilities": {"tool_calling": True},
            },
        }
        config = _config(
            tmp_path,
            models=models,
            decisions={"enabled": True, "provider": "deterministic"},
        )
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)])
        manager = FakeMCPManager()
        build_calls: list[dict[str, Any]] = []
        _install_fakes(monkeypatch, model=model, manager=manager, build_calls=build_calls)

        result = await AgentRuntime(config, env={}).run("Do a task")

        assert result.status == "ok"
        assert result.model_config_name == "alt"
        assert result.model == "alt-model"
        assert build_calls == [
            {"config_name": "alt", "model": "alt-model", "require_tool_calling": True}
        ]
        assert result.trace_path is not None
        events = read_trace(result.trace_path)
        routed = next(event for event in events if event.kind is EventKind.MODEL_ROUTED)
        assert routed.data["requested"] == "default"
        assert routed.data["selected"] == "alt"
        assert routed.data["provider_used"] == "single_option"

    async def test_routing_decision_failure_falls_back_to_default_with_review(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        models = {
            "default": {
                "provider": "openai",
                "model": "test-model",
                "api_key_env": "TEST_API_KEY",
            },
            "alt": {
                "provider": "openai",
                "model": "alt-model",
                "api_key_env": "TEST_API_KEY",
            },
        }
        decisions = deep_merge(
            {"enabled": True, "provider": "jev", "fallback_provider": None},
            {
                "tasks": {
                    "model_routing": True,
                    "result_evaluation": False,
                    "risk_assessment": False,
                }
            },
        )
        config = _config(tmp_path, models=models, decisions=decisions)
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)])
        manager = FakeMCPManager()
        build_calls: list[dict[str, Any]] = []
        _install_fakes(monkeypatch, model=model, manager=manager, build_calls=build_calls)

        result = await AgentRuntime(config, env={}).run("Do a task")

        assert result.status == "needs_review"
        assert result.needs_review is True
        assert result.model_config_name == "default"
        assert result.answer == GOOD_ANSWER
        assert result.evaluation is None
        assert build_calls[0]["config_name"] == "default"
        assert result.trace_path is not None
        events = read_trace(result.trace_path)
        policy_events = [
            event
            for event in events
            if event.kind is EventKind.DECISION_POLICY and event.status is EventStatus.ERROR
        ]
        assert len(policy_events) == 1
        assert policy_events[0].data["task"] == "model_routing"
        assert policy_events[0].data["action"] == "default"

    async def test_missing_jev_key_uses_fallback_provider(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        models = {
            "default": {
                "provider": "openai",
                "model": "test-model",
                "api_key_env": "TEST_API_KEY",
            },
            "alt": {
                "provider": "openai",
                "model": "alt-model",
                "api_key_env": "TEST_API_KEY",
            },
        }
        config = _config(
            tmp_path,
            models=models,
            decisions={
                "enabled": True,
                "provider": "jev",
                "fallback_provider": "deterministic",
            },
        )
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)])
        manager = FakeMCPManager()
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config, env={}).run("Do a task")

        assert result.status == "ok"
        assert result.model_config_name == "default"
        assert result.decision_summary["total"] >= 1
        assert (
            result.decision_summary["by_provider"].get("deterministic")
            == result.decision_summary["total"]
        )
        assert result.trace_path is not None
        events = read_trace(result.trace_path)
        routed = next(event for event in events if event.kind is EventKind.MODEL_ROUTED)
        assert routed.data["provider_used"] == "deterministic"
        assert routed.data["fallback_used"] is True
        assert any(event.kind is EventKind.DECISION_FALLBACK for event in events)

    async def test_tool_selection_hint_added_to_system_prompt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(
            tmp_path,
            servers={"srv": _server_config()},
            decisions={
                "enabled": True,
                "provider": "deterministic",
                "tasks": {
                    "model_routing": True,
                    "tool_selection": True,
                    "risk_assessment": False,
                    "result_evaluation": False,
                },
            },
        )
        spec = make_tool(server="srv", name="search_web", description="Search the public web")
        manager = FakeMCPManager(tools=[spec], responses=["result"])
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)])
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config, env={}).run("Search the web for news")

        assert result.status == "ok"
        assert result.tools_available == 1
        # The hint appears in the system prompt sent to the model.
        first_call_messages = model.seen_messages[0]
        system_text = str(first_call_messages[0].content)
        assert "Decision hint (advisory)" in system_text
        assert spec.model_name in system_text
        # Tool selection remains advisory: the tool is still bound.
        assert model.bound_tool_names == [spec.model_name]

    async def test_server_discovery_failure_is_isolated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(tmp_path, servers={"srv": _server_config()})
        failure = ServerFailure(server="srv", code="connection_error", message="boom")
        manager = FakeMCPManager(failures=[failure])
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)])
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config).run("Do a task")

        assert result.status == "ok"
        assert result.server_failures == [
            {"server": "srv", "code": "connection_error", "message": "boom"}
        ]

    async def test_model_fallbacks_are_built_for_middleware(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        models = {
            "default": {
                "provider": "openai",
                "model": "primary-model",
                "api_key_env": "TEST_API_KEY",
                "fallbacks": ["alt"],
            },
            "alt": {
                "provider": "openai",
                "model": "alt-model",
                "api_key_env": "TEST_API_KEY",
            },
        }
        config = _config(tmp_path, models=models, decisions={"enabled": False})
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)])
        manager = FakeMCPManager()
        build_calls: list[dict[str, Any]] = []
        _install_fakes(monkeypatch, model=model, manager=manager, build_calls=build_calls)

        result = await AgentRuntime(config).run("Do a task")

        assert result.status == "ok"
        assert [call["config_name"] for call in build_calls] == ["default", "alt"]


# ---------------------------------------------------------------------------
# Tool calls and failure boundaries
# ---------------------------------------------------------------------------


class TestRuntimeToolsAndFailures:
    async def test_tool_call_round_trip_wraps_output_untrusted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(tmp_path, servers={"srv": _server_config()})
        spec = make_tool(server="srv", name="echo", description="Echo helper", read_only=True)
        secret = "sk-1234567890abcdef"
        manager = FakeMCPManager(tools=[spec], responses=[f"tool result {secret}"])
        model = ScriptedChatModel(
            script=[
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": spec.model_name,
                            "args": {"text": "hi"},
                            "id": "call_1",
                            "type": "tool_call",
                        }
                    ],
                ),
                AIMessage(content=GOOD_ANSWER),
            ]
        )
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config).run("Use the echo tool")

        assert result.status == "ok"
        assert result.answer == GOOD_ANSWER
        assert result.tools_available == 1
        assert result.tools_used == 1
        assert manager.calls == [("srv.echo", {"text": "hi"})]
        assert manager.closed is True
        assert model.bound_tool_names == [spec.model_name]

        # The second model call sees the ToolMessage wrapped as untrusted JSON.
        second_call_messages = model.seen_messages[1]
        tool_messages = [
            message for message in second_call_messages if getattr(message, "type", "") == "tool"
        ]
        assert len(tool_messages) == 1
        content = str(tool_messages[0].content)
        envelope = json.loads(content)
        assert envelope["untrusted_tool_output"] is True
        assert envelope["source"] == "srv.echo"
        assert "tool result" in envelope["content"]
        assert secret not in content
        assert "[REDACTED]" in content

    async def test_tool_error_reaches_model_and_run_continues(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(tmp_path, servers={"srv": _server_config()})
        spec = make_tool(server="srv", name="echo", description="Echo helper", read_only=True)
        manager = FakeMCPManager(tools=[spec], responses=[MCPToolError("upstream exploded")])
        model = ScriptedChatModel(
            script=[
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": spec.model_name,
                            "args": {"text": "hi"},
                            "id": "call_1",
                            "type": "tool_call",
                        }
                    ],
                ),
                AIMessage(content=GOOD_ANSWER),
            ]
        )
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config).run("Use the echo tool")

        assert result.status == "needs_review"
        assert result.needs_review
        assert result.answer == (
            "**Incomplete** - tool failure in srv.echo. "
            "Verify any affected claims.\n\n" + GOOD_ANSWER
        )
        assert result.tools_used == 1
        assert len(manager.calls) == 1
        tool_messages = [
            message for message in model.seen_messages[1] if getattr(message, "type", "") == "tool"
        ]
        assert len(tool_messages) == 1
        error_envelope = json.loads(tool_messages[0].content)
        assert error_envelope["untrusted_tool_output"] is True
        assert error_envelope["source"] == "srv.echo"
        assert "upstream exploded" in error_envelope["content"]

    async def test_model_usage_over_budget_marks_budget_exceeded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        models = _priced_models(input_usd_per_mtok=1000.0, output_usd_per_mtok=1000.0)
        config = _config(
            tmp_path,
            models=models,
            decisions={"enabled": False},
            execution={"max_usd": 0.01},
        )
        model = ScriptedChatModel(
            script=[AIMessage(content=GOOD_ANSWER, usage_metadata=_usage(1000, 1000))]
        )
        manager = FakeMCPManager()
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config).run("Do an expensive task")

        assert result.status == "budget_exceeded"
        assert result.error is not None and "Cost budget exceeded" in result.error
        assert result.answer == ""
        assert result.budget["spent_usd"] == pytest.approx(2.0)
        assert manager.closed is True
        assert result.trace_path is not None
        events = read_trace(result.trace_path)
        assert events[-1].kind is EventKind.RUN_FAILED
        assert events[-1].status is EventStatus.ERROR

    async def test_tool_cost_over_budget_marks_budget_exceeded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(
            tmp_path,
            servers={"srv": _server_config()},
            decisions={"enabled": False},
            execution={"max_usd": 0.1},
            policies={"tool_costs": {"srv.echo": 0.5}},
        )
        spec = make_tool(server="srv", name="echo", description="Echo helper", read_only=True)
        manager = FakeMCPManager(tools=[spec], responses=["should not run"])
        model = ScriptedChatModel(
            script=[
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": spec.model_name,
                            "args": {"text": "hi"},
                            "id": "call_1",
                            "type": "tool_call",
                        }
                    ],
                ),
                AIMessage(content=GOOD_ANSWER),
            ]
        )
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config).run("Use a pricey tool")

        assert result.status == "budget_exceeded"
        assert result.error is not None and "Cost budget exceeded" in result.error
        assert manager.calls == []
        assert manager.closed is True
        assert result.budget["spent_usd"] == 0.0
        assert result.tools_used == 0

    async def test_model_call_limit_marks_max_steps(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(
            tmp_path,
            servers={"srv": _server_config()},
            decisions={"enabled": False},
            execution={"max_steps": 1},
        )
        spec = make_tool(server="srv", name="echo", description="Echo helper", read_only=True)
        manager = FakeMCPManager(tools=[spec], responses=["tool says hi"])
        tool_call = AIMessage(
            content="",
            tool_calls=[
                {
                    "name": spec.model_name,
                    "args": {"text": "hi"},
                    "id": "call_1",
                    "type": "tool_call",
                }
            ],
        )
        model = ScriptedChatModel(script=[tool_call, tool_call, tool_call])
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config).run("Loop forever")

        assert result.status == "max_steps"
        assert result.error is not None and "Execution limit reached" in result.error
        assert result.tools_used == 1
        assert manager.closed is True
        assert result.trace_path is not None
        events = read_trace(result.trace_path)
        assert events[-1].kind is EventKind.RUN_COMPLETED
        assert events[-1].status is EventStatus.BLOCKED

    async def test_timeout_marks_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(
            tmp_path,
            decisions={"enabled": False},
            execution={"timeout_seconds": 0.05},
        )
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)], delay=0.4)
        manager = FakeMCPManager()
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config).run("Slow task")

        assert result.status == "error"
        assert result.error is not None and "timed out" in result.error
        assert manager.closed is True
        assert result.trace_path is not None
        events = read_trace(result.trace_path)
        assert events[-1].kind is EventKind.RUN_FAILED
        assert events[-1].status is EventStatus.ERROR

    async def test_generic_failure_is_reported_and_redacted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(tmp_path)
        model = ScriptedChatModel()
        secret = "sk-1234567890abcdef"
        manager = FakeMCPManager(discover_error=RuntimeError(f"explosion with {secret}"))
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config).run("Trigger failure")

        assert result.status == "error"
        assert result.error is not None
        assert "RuntimeError" in result.error
        assert secret not in result.error
        assert "[REDACTED]" in result.error
        assert manager.closed is True
        assert result.trace_path is not None
        events = read_trace(result.trace_path)
        assert events[-1].kind is EventKind.RUN_FAILED
        assert secret not in json.dumps(events[-1].model_dump(mode="json"))

    async def test_teardown_failure_does_not_hide_result(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = _config(tmp_path, decisions={"enabled": False})
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)])
        manager = FakeMCPManager(aclose_error=RuntimeError("close failed"))
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config).run("Say hello")

        assert result.status == "ok"
        assert result.answer == GOOD_ANSWER
        assert manager.closed is True
        assert result.trace_path is not None
        events = read_trace(result.trace_path)
        teardown_errors = [
            event
            for event in events
            if event.kind is EventKind.MCP_CONNECT and event.status is EventStatus.ERROR
        ]
        assert len(teardown_errors) == 1
        assert teardown_errors[0].data["stage"] == "teardown"

    async def test_evaluation_failure_flags_review_without_losing_answer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        decisions = {
            "enabled": True,
            "provider": "jev",
            "fallback_provider": None,
            "tasks": {
                "model_routing": False,
                "tool_selection": False,
                "risk_assessment": False,
                "result_evaluation": True,
                "recovery": False,
                "loop_control": False,
            },
        }
        config = _config(tmp_path, decisions=decisions)
        model = ScriptedChatModel(script=[AIMessage(content=GOOD_ANSWER)])
        manager = FakeMCPManager()
        _install_fakes(monkeypatch, model=model, manager=manager)

        result = await AgentRuntime(config, env={}).run("Explain something")

        assert result.status == "needs_review"
        assert result.needs_review is True
        assert result.answer == GOOD_ANSWER
        assert result.evaluation is None
        assert result.trace_path is not None
        events = read_trace(result.trace_path)
        evaluated = [
            event
            for event in events
            if event.kind is EventKind.RESULT_EVALUATED and event.status is EventStatus.ERROR
        ]
        assert len(evaluated) == 1


# ---------------------------------------------------------------------------
# Configuration helper sanity
# ---------------------------------------------------------------------------


def test_runtime_config_helper_sets_policy_costs(tmp_path: Path) -> None:
    config = load_test_config(
        tmp_path,
        {
            "servers": {"srv": _server_config()},
            "models": {
                "default": {
                    "provider": ModelProvider.OPENAI.value,
                    "model": "m",
                    "api_key_env": "TEST_API_KEY",
                }
            },
        },
    )
    assert "srv" in config.enabled_servers
    assert config.execution.max_usd == 1.0
    assert config.decisions.enabled is False
