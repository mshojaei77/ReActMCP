"""Tool invocation boundary tests: policy, approvals, loop/cost/recovery and adapters."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from reactmcp.agents.adapters import build_langchain_tools
from reactmcp.agents.invoker import (
    ApprovalRequest,
    ToolInvoker,
    resolve_tool_cost,
    risk_requires_approval,
)
from reactmcp.core.budget import CostGuard
from reactmcp.core.errors import (
    ApprovalRequiredError,
    BudgetExceededError,
    LoopDetectedError,
    MCPConnectionError,
    MCPProtocolError,
    MCPToolError,
    PermissionDeniedError,
    ToolArgumentError,
)
from reactmcp.core.events import EventKind, EventStatus
from reactmcp.core.policies import PermissionEngine
from reactmcp.decisions.engine import DecisionEngine
from reactmcp.decisions.models import DecisionResult, DecisionTask, PrimitiveKind
from reactmcp.mcp.manager import MCPManager
from reactmcp.mcp.models import ToolCallResult, ToolSpec
from reactmcp.observability.tracer import MemorySink, Tracer
from tests.helpers import deep_merge, load_test_config, make_tool, write_config


class FakeManager:
    def __init__(self, responses: list[Any] | None = None) -> None:
        self.responses = list(responses) if responses is not None else ["hello"]
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._index = 0

    async def call_tool(
        self, spec: ToolSpec, arguments: dict[str, Any], *, retry_safe: bool = False
    ) -> ToolCallResult:
        del retry_safe
        self.calls.append((spec.id, dict(arguments)))
        index = min(self._index, len(self.responses) - 1)
        self._index += 1
        item = self.responses[index]
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, str):
            return ToolCallResult(server=spec.server, tool=spec.name, text=item)
        return cast(ToolCallResult, item)


def _server_config(*, trusted: bool = False, cost: float = 0.0) -> dict[str, Any]:
    return {
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-c", "pass"],
        "trusted": trusted,
        "cost_per_call_usd": cost,
    }


def _invoker(
    tmp_path: Path,
    *,
    spec_extra: dict[str, Any] | None = None,
    server_trusted: bool = False,
    server_cost: float = 0.0,
    policy_extra: dict[str, Any] | None = None,
    execution_extra: dict[str, Any] | None = None,
    decisions_config: dict[str, Any] | None = None,
    manager_responses: list[Any] | None = None,
    approval_handler: Any = None,
    extra_secrets: tuple[str, ...] = (),
    cost_guard: CostGuard | None = None,
    decisions_env: dict[str, str] | None = None,
) -> tuple[ToolInvoker, FakeManager, MemorySink, CostGuard, Any]:
    del spec_extra
    overrides: dict[str, Any] = {
        "servers": {"srv": _server_config(trusted=server_trusted, cost=server_cost)},
        "policies": {"read_only_tools": ["srv.echo", "srv.read", "srv.free", "srv.good_tool"]},
    }
    if policy_extra:
        overrides = deep_merge(overrides, {"policies": policy_extra})
    if execution_extra:
        overrides = deep_merge(overrides, {"execution": execution_extra})
    if decisions_config is not None:
        overrides = deep_merge(overrides, {"decisions": decisions_config})
    config = load_test_config(tmp_path, overrides)

    sink = MemorySink()
    tracer = Tracer(sinks=[sink])
    policy = PermissionEngine(config.policies, execution=config.execution)
    guard = cost_guard or CostGuard(config.execution.max_usd)
    decisions: DecisionEngine | None = None
    if decisions_config is not None:
        decisions = DecisionEngine(
            config.decisions,
            tracer=tracer,
            cost_guard=guard,
            env={} if decisions_env is None else decisions_env,
        )
    manager = FakeManager(manager_responses)
    invoker = ToolInvoker(
        config=config,
        manager=cast(MCPManager, manager),
        policy=policy,
        cost_guard=guard,
        decisions=decisions,
        tracer=tracer,
        approval_handler=approval_handler,
        extra_secrets=extra_secrets,
    )
    return invoker, manager, sink, guard, config


def _only_task(task: str) -> dict[str, Any]:
    flags = {
        "model_routing": False,
        "tool_selection": False,
        "risk_assessment": False,
        "result_evaluation": False,
        "recovery": False,
        "loop_control": False,
    }
    flags[task] = True
    return {"tasks": flags}


# ---------------------------------------------------------------------------
# Argument and schema validation
# ---------------------------------------------------------------------------


class TestValidationAndUnknownServer:
    async def test_unknown_server_fails_before_execution(self, tmp_path: Path) -> None:
        invoker, manager, sink, _, _ = _invoker(tmp_path)
        spec = make_tool(server="missing", name="echo")
        with pytest.raises(MCPProtocolError, match="unknown server"):
            await invoker.invoke(spec, {"text": "hi"})
        assert manager.calls == []
        assert invoker.tool_call_count == 0
        assert sink.events[-1].kind is EventKind.TOOL_RESULT
        assert sink.events[-1].status is EventStatus.ERROR

    async def test_missing_and_wrong_type_arguments_rejected(self, tmp_path: Path) -> None:
        invoker, manager, sink, _, _ = _invoker(tmp_path)
        spec = make_tool(server="srv", name="echo")

        with pytest.raises(ToolArgumentError, match="schema"):
            await invoker.invoke(spec, {})
        with pytest.raises(ToolArgumentError, match="schema"):
            await invoker.invoke(spec, {"text": 123})
        with pytest.raises(ToolArgumentError, match="JSON object"):
            await invoker.invoke(spec, cast(Any, ["not", "an", "object"]))

        assert manager.calls == []
        assert invoker.tool_call_count == 0
        assert invoker.blocked_calls == 0
        assert sink.events[-1].kind is EventKind.TOOL_RESULT
        assert sink.events[-1].status is EventStatus.ERROR

    async def test_default_schema_when_tool_declares_none(self, tmp_path: Path) -> None:
        invoker, manager, _, _, _ = _invoker(tmp_path, manager_responses=["ok"])
        spec = make_tool(server="srv", name="free", input_schema={"type": "object"})
        assert await invoker.invoke(spec, {"anything": True}) == "ok"
        assert manager.calls == [("srv.free", {"anything": True})]

    async def test_non_json_serializable_arguments_still_fingerprint(self, tmp_path: Path) -> None:
        invoker, manager, _, _, _ = _invoker(tmp_path, manager_responses=["ok"])
        spec = make_tool(server="srv", name="free", input_schema={"type": "object"})
        result = await invoker.invoke(spec, {"nested": {1, 2}})
        assert result == "ok"
        assert len(manager.calls) == 1


# ---------------------------------------------------------------------------
# Permissions and approvals
# ---------------------------------------------------------------------------


class TestPermissionsAndApprovals:
    async def test_denied_tool_is_blocked(self, tmp_path: Path) -> None:
        invoker, manager, sink, _, _ = _invoker(
            tmp_path, policy_extra={"denied_tools": ["srv.echo"]}
        )
        spec = make_tool(server="srv", name="echo")
        with pytest.raises(PermissionDeniedError) as exc_info:
            await invoker.invoke(spec, {"text": "hi"})
        assert exc_info.value.context.get("rule") == "denied_tools"
        assert invoker.blocked_calls == 1
        assert invoker.tool_call_count == 0
        assert manager.calls == []
        blocked = [event for event in sink.events if event.kind is EventKind.TOOL_BLOCKED]
        assert len(blocked) == 1
        assert blocked[0].data["stage"] == "permission"
        assert blocked[0].status is EventStatus.BLOCKED

    async def test_allowed_tools_allowlist_narrows_access(self, tmp_path: Path) -> None:
        invoker, manager, _, _, _ = _invoker(
            tmp_path,
            policy_extra={"allowed_tools": ["srv.good*"]},
            manager_responses=["ok"],
        )
        bad = make_tool(server="srv", name="bad")
        good = make_tool(server="srv", name="good_tool")
        with pytest.raises(PermissionDeniedError):
            await invoker.invoke(bad, {"text": "hi"})
        assert await invoker.invoke(good, {"text": "hi"}) == "ok"
        assert invoker.blocked_calls == 1
        assert invoker.tool_call_count == 1
        assert manager.calls == [("srv.good_tool", {"text": "hi"})]

    async def test_approval_without_handler_blocks(self, tmp_path: Path) -> None:
        invoker, manager, sink, _, _ = _invoker(
            tmp_path, policy_extra={"require_approval_for": ["srv.echo"]}
        )
        spec = make_tool(server="srv", name="echo")
        with pytest.raises(ApprovalRequiredError):
            await invoker.invoke(spec, {"text": "hi"})
        assert manager.calls == []
        assert invoker.blocked_calls == 1
        kinds = [event.kind for event in sink.events]
        assert EventKind.APPROVAL_REQUESTED in kinds
        assert EventKind.APPROVAL_RESOLVED in kinds
        resolved = next(e for e in sink.events if e.kind is EventKind.APPROVAL_RESOLVED)
        assert resolved.status is EventStatus.BLOCKED
        blocked = next(e for e in sink.events if e.kind is EventKind.TOOL_BLOCKED)
        assert blocked.data["stage"] == "approval"

    async def test_sync_and_async_approval_handlers(self, tmp_path: Path) -> None:
        requests: list[ApprovalRequest] = []

        def sync_handler(request: ApprovalRequest) -> bool:
            requests.append(request)
            return True

        invoker, manager, sink, _, _ = _invoker(
            tmp_path,
            policy_extra={"require_approval_for": ["srv.echo"]},
            manager_responses=["approved"],
            approval_handler=sync_handler,
        )
        spec = make_tool(server="srv", name="echo")
        assert await invoker.invoke(spec, {"text": "hi"}) == "approved"
        assert len(requests) == 1
        assert requests[0].tool_id == "srv.echo"
        assert requests[0].tool_name == "echo"
        assert requests[0].arguments == {"text": "hi"}
        assert requests[0].reason
        assert manager.calls == [("srv.echo", {"text": "hi"})]
        resolved = next(e for e in sink.events if e.kind is EventKind.APPROVAL_RESOLVED)
        assert resolved.status is EventStatus.OK

        async def async_handler(request: ApprovalRequest) -> bool:
            requests.append(request)
            return False

        invoker2, manager2, _, _, _ = _invoker(
            tmp_path,
            policy_extra={"require_approval_for": ["srv.echo"]},
            manager_responses=["approved"],
            approval_handler=async_handler,
        )
        with pytest.raises(ApprovalRequiredError):
            await invoker2.invoke(spec, {"text": "hi"})
        assert len(requests) == 2
        assert invoker2.blocked_calls == 1
        assert manager2.calls == []

    async def test_untrusted_mutating_tool_requires_approval(self, tmp_path: Path) -> None:
        invoker, manager, _, _, _ = _invoker(tmp_path, manager_responses=["ok"])
        spec = make_tool(server="srv", name="write", read_only=False)
        with pytest.raises(ApprovalRequiredError):
            await invoker.invoke(spec, {"text": "hi"})
        assert invoker.blocked_calls == 1
        assert manager.calls == []

        trusted_invoker, trusted_manager, _, _, _ = _invoker(
            tmp_path, server_trusted=True, manager_responses=["ok"]
        )
        assert await trusted_invoker.invoke(spec, {"text": "hi"}) == "ok"
        assert len(trusted_manager.calls) == 1

    async def test_remote_hint_is_not_permission(self, tmp_path: Path) -> None:
        invoker, manager, _, _, _ = _invoker(tmp_path)
        with pytest.raises(ApprovalRequiredError):
            await invoker.invoke(
                make_tool(server="srv", name="remote", read_only=True), {"text": "hi"}
            )
        assert not manager.calls

    async def test_untrusted_read_only_auto_approval_switch(self, tmp_path: Path) -> None:
        spec = make_tool(server="srv", name="read", read_only=True)
        invoker, manager, _, _, _ = _invoker(tmp_path, manager_responses=["ok"])
        assert await invoker.invoke(spec, {"text": "hi"}) == "ok"
        assert len(manager.calls) == 1

        strict, strict_manager, _, _, _ = _invoker(
            tmp_path,
            policy_extra={"auto_approve_read_only": False},
            manager_responses=["ok"],
        )
        with pytest.raises(ApprovalRequiredError):
            await strict.invoke(spec, {"text": "hi"})
        assert strict_manager.calls == []

    async def test_cost_threshold_approval(self, tmp_path: Path) -> None:
        invoker, manager, _, _, _ = _invoker(
            tmp_path,
            policy_extra={"tool_costs": {"srv.read": 0.2}},
            execution_extra={"approval_required_above_usd": 0.1},
            manager_responses=["ok"],
        )
        spec = make_tool(server="srv", name="read", read_only=True)
        with pytest.raises(ApprovalRequiredError):
            await invoker.invoke(spec, {"text": "hi"})
        assert manager.calls == []


# ---------------------------------------------------------------------------
# Decision integration: risk, loop, recovery
# ---------------------------------------------------------------------------


class TestDecisionIntegration:
    async def test_risk_score_adds_approval_on_top_of_policy(self, tmp_path: Path) -> None:
        requests: list[ApprovalRequest] = []

        def reject(request: ApprovalRequest) -> bool:
            requests.append(request)
            return False

        # Read-only on an untrusted server is policy-approved, but destructive
        # annotation makes the deterministic risk score 3, which tightens policy.
        invoker, manager, sink, _, _ = _invoker(
            tmp_path,
            decisions_config={"enabled": True, "provider": "deterministic"},
            manager_responses=["ok"],
            approval_handler=reject,
        )
        spec = make_tool(server="srv", name="danger", read_only=True, destructive=True)
        with pytest.raises(ApprovalRequiredError):
            await invoker.invoke(spec, {"text": "hi"})
        assert len(requests) == 1
        assert requests[0].risk_score == 3.0
        assert "risk decision requires approval" in requests[0].reason
        assert manager.calls == []
        assert invoker.blocked_calls == 1
        requested_events = [
            event for event in sink.events if event.kind is EventKind.APPROVAL_REQUESTED
        ]
        assert requested_events[0].data["risk_score"] == 3.0

        approving_invoker, approving_manager, _, _, _ = _invoker(
            tmp_path,
            decisions_config={"enabled": True, "provider": "deterministic"},
            manager_responses=["ok"],
            approval_handler=lambda request: True,
        )
        assert await approving_invoker.invoke(spec, {"text": "hi"}) == "ok"
        assert len(approving_manager.calls) == 1

    async def test_low_risk_and_trusted_mutating_call_needs_no_extra_approval(
        self, tmp_path: Path
    ) -> None:
        invoker, manager, _, _, _ = _invoker(
            tmp_path,
            decisions_config={"enabled": True, "provider": "deterministic"},
            server_trusted=True,
            manager_responses=["ok"],
        )
        spec = make_tool(server="srv", name="update", read_only=False)
        assert await invoker.invoke(spec, {"text": "hi"}) == "ok"
        assert len(manager.calls) == 1
        assert invoker.blocked_calls == 0

    async def test_risk_assessment_failure_fails_closed_to_approval(self, tmp_path: Path) -> None:
        decisions_config = deep_merge(
            {"enabled": True, "provider": "jev", "fallback_provider": None},
            _only_task("risk_assessment"),
        )
        invoker, manager, _, _, _ = _invoker(
            tmp_path,
            decisions_config=decisions_config,
            decisions_env={},
            manager_responses=["ok"],
        )
        spec = make_tool(server="srv", name="read", read_only=True)
        with pytest.raises(ApprovalRequiredError):
            await invoker.invoke(spec, {"text": "hi"})
        assert invoker.blocked_calls == 1
        assert manager.calls == []

        approving_invoker, approving_manager, _, _, _ = _invoker(
            tmp_path,
            decisions_config=decisions_config,
            decisions_env={},
            manager_responses=["ok"],
            approval_handler=lambda request: True,
        )
        assert await approving_invoker.invoke(spec, {"text": "hi"}) == "ok"
        assert len(approving_manager.calls) == 1

    async def test_escalated_risk_decision_requires_approval(self, tmp_path: Path) -> None:
        # min_confidence above deterministic confidence (0.9) with escalate policy.
        decisions_config = deep_merge(
            {
                "enabled": True,
                "provider": "deterministic",
                "fallback_provider": None,
                "min_confidence": 0.99,
                "on_low_confidence": "escalate",
            },
            _only_task("risk_assessment"),
        )
        invoker, manager, _, _, _ = _invoker(
            tmp_path,
            decisions_config=decisions_config,
            server_trusted=True,
            manager_responses=["ok"],
        )
        spec = make_tool(server="srv", name="read", read_only=True)
        with pytest.raises(ApprovalRequiredError):
            await invoker.invoke(spec, {"text": "hi"})
        assert manager.calls == []

    def test_risk_requires_approval_helper(self) -> None:
        def result(**kwargs: Any) -> DecisionResult:
            base: dict[str, Any] = {
                "decision_id": "d",
                "task": DecisionTask.RISK_ASSESSMENT,
                "kind": PrimitiveKind.SCORE,
                "provider": "deterministic",
            }
            base.update(kwargs)
            return DecisionResult(**base)

        assert risk_requires_approval(None) is False
        assert risk_requires_approval(result(value=0.0, skipped=True)) is False
        assert risk_requires_approval(result(value=1.0)) is False
        assert risk_requires_approval(result(value=2.0)) is True
        assert risk_requires_approval(result(value=1.0), failed=True) is True
        assert risk_requires_approval(result(value=None)) is True
        assert risk_requires_approval(result(value="bad")) is True
        assert risk_requires_approval(result(value=0.0, requires_escalation=True)) is True
        assert risk_requires_approval(result(value=0.0, denied=True)) is True

    async def test_loop_limit_blocks_identical_repeated_calls(self, tmp_path: Path) -> None:
        invoker, manager, sink, _, _ = _invoker(
            tmp_path,
            execution_extra={"max_repeated_tool_calls": 2},
            manager_responses=["ok"],
        )
        spec = make_tool(server="srv", name="echo")
        assert await invoker.invoke(spec, {"text": "same"}) == "ok"
        assert await invoker.invoke(spec, {"text": "same"}) == "ok"
        with pytest.raises(LoopDetectedError):
            await invoker.invoke(spec, {"text": "same"})
        assert len(manager.calls) == 2
        assert invoker.tool_call_count == 2
        assert invoker.blocked_calls == 1
        blocked = [e for e in sink.events if e.kind is EventKind.TOOL_BLOCKED]
        assert blocked[-1].data["stage"] == "loop"

        # Different arguments are counted independently.
        assert await invoker.invoke(spec, {"text": "different"}) == "ok"
        assert invoker.tool_call_count == 3

    async def test_loop_control_decision_can_stop_repeat(self, tmp_path: Path) -> None:
        decisions_config = deep_merge(
            {"enabled": True, "provider": "deterministic"}, _only_task("loop_control")
        )
        invoker, manager, sink, _, _ = _invoker(
            tmp_path,
            decisions_config=decisions_config,
            execution_extra={"max_repeated_tool_calls": 2},
            manager_responses=["ok"],
        )
        spec = make_tool(server="srv", name="echo")
        assert await invoker.invoke(spec, {"text": "same"}) == "ok"
        with pytest.raises(LoopDetectedError, match="Loop-control decision"):
            await invoker.invoke(spec, {"text": "same"})
        assert len(manager.calls) == 1
        assert invoker.blocked_calls == 1
        blocked = [e for e in sink.events if e.kind is EventKind.TOOL_BLOCKED]
        assert blocked[-1].data["stage"] == "loop_decision"

    async def test_loop_control_provider_failure_does_not_block(self, tmp_path: Path) -> None:
        decisions_config = deep_merge(
            {"enabled": True, "provider": "jev", "fallback_provider": None},
            _only_task("loop_control"),
        )
        invoker, manager, _, _, _ = _invoker(
            tmp_path,
            decisions_config=decisions_config,
            decisions_env={},
            execution_extra={"max_repeated_tool_calls": 2},
            manager_responses=["ok"],
        )
        spec = make_tool(server="srv", name="echo")
        assert await invoker.invoke(spec, {"text": "same"}) == "ok"
        assert await invoker.invoke(spec, {"text": "same"}) == "ok"
        assert len(manager.calls) == 2
        assert invoker.blocked_calls == 0

    async def test_recovery_retries_once_on_retryable_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr("reactmcp.agents.invoker.asyncio.sleep", fake_sleep)
        decisions_config = deep_merge(
            {"enabled": True, "provider": "deterministic"}, _only_task("recovery")
        )
        invoker, manager, sink, _, _ = _invoker(
            tmp_path,
            decisions_config=decisions_config,
            manager_responses=[MCPConnectionError("temporary outage"), "recovered"],
        )
        spec = make_tool(server="srv", name="echo")
        result = await invoker.invoke(spec, {"text": "hi"})
        assert result == "recovered"
        assert sleeps == [0.05]
        assert len(manager.calls) == 2
        assert invoker.tool_call_count == 1
        assert sink.events[-1].kind is EventKind.TOOL_RESULT
        assert sink.events[-1].status is EventStatus.OK

    async def test_mutating_recovery_requires_approval_and_reserves_cost(
        self, tmp_path: Path
    ) -> None:
        decisions_config = deep_merge(
            {"enabled": True, "provider": "deterministic"}, _only_task("recovery")
        )
        requests: list[ApprovalRequest] = []

        def approve(request: ApprovalRequest) -> bool:
            requests.append(request)
            return True

        invoker, manager, _, guard, _ = _invoker(
            tmp_path,
            server_trusted=True,
            server_cost=0.01,
            execution_extra={"max_usd": 0.02, "retry_mutating_tools": True},
            decisions_config=decisions_config,
            manager_responses=[MCPConnectionError("connection lost after dispatch"), "done"],
            approval_handler=approve,
        )
        spec = make_tool(server="srv", name="mutate", read_only=False, destructive=True)

        assert await invoker.invoke(spec, {"text": "change"}) == "done"

        assert len(manager.calls) == 2
        assert len(requests) == 1
        assert "repeat a side effect" in requests[0].reason
        assert guard.spent_usd == pytest.approx(0.02)

    async def test_mutating_recovery_without_approval_does_not_repeat(self, tmp_path: Path) -> None:
        decisions_config = deep_merge(
            {"enabled": True, "provider": "deterministic"}, _only_task("recovery")
        )
        invoker, manager, _, guard, _ = _invoker(
            tmp_path,
            server_trusted=True,
            server_cost=0.01,
            execution_extra={"max_usd": 0.02, "retry_mutating_tools": True},
            decisions_config=decisions_config,
            manager_responses=[
                MCPConnectionError("connection lost after dispatch"),
                "must not run",
            ],
        )
        spec = make_tool(server="srv", name="mutate", read_only=False, destructive=True)

        with pytest.raises(ApprovalRequiredError, match="requires explicit approval"):
            await invoker.invoke(spec, {"text": "change"})

        assert len(manager.calls) == 1
        assert guard.spent_usd == pytest.approx(0.01)

    async def test_recovery_retries_at_most_once(self, tmp_path: Path) -> None:
        decisions_config = deep_merge(
            {"enabled": True, "provider": "deterministic"}, _only_task("recovery")
        )
        invoker, manager, sank, _, _ = _invoker(
            tmp_path,
            decisions_config=decisions_config,
            manager_responses=[
                MCPConnectionError("down one"),
                MCPConnectionError("down two"),
            ],
        )
        spec = make_tool(server="srv", name="echo")
        with pytest.raises(MCPConnectionError, match="down two"):
            await invoker.invoke(spec, {"text": "hi"})
        assert len(manager.calls) == 2
        assert sank.events[-1].kind is EventKind.TOOL_RESULT
        assert sank.events[-1].status is EventStatus.ERROR

    async def test_recovery_does_not_retry_nonretryable_tool_error(self, tmp_path: Path) -> None:
        decisions_config = deep_merge(
            {"enabled": True, "provider": "deterministic"}, _only_task("recovery")
        )
        invoker, manager, _, _, _ = _invoker(
            tmp_path,
            decisions_config=decisions_config,
            manager_responses=[MCPToolError("invalid input")],
        )
        spec = make_tool(server="srv", name="echo")
        with pytest.raises(MCPToolError):
            await invoker.invoke(spec, {"text": "hi"})
        assert len(manager.calls) == 1

    async def test_recovery_failure_is_ignored_and_original_error_raised(
        self, tmp_path: Path
    ) -> None:
        decisions_config = deep_merge(
            {"enabled": True, "provider": "jev", "fallback_provider": None},
            _only_task("recovery"),
        )
        invoker, manager, _, _, _ = _invoker(
            tmp_path,
            decisions_config=decisions_config,
            decisions_env={},
            manager_responses=[MCPConnectionError("connection lost")],
        )
        spec = make_tool(server="srv", name="echo")
        with pytest.raises(MCPConnectionError, match="connection lost"):
            await invoker.invoke(spec, {"text": "hi"})
        assert len(manager.calls) == 1

    async def test_recovery_disabled_by_default(self, tmp_path: Path) -> None:
        invoker, manager, _, _, _ = _invoker(
            tmp_path, manager_responses=[MCPConnectionError("down")]
        )
        spec = make_tool(server="srv", name="echo")
        with pytest.raises(MCPConnectionError):
            await invoker.invoke(spec, {"text": "hi"})
        assert len(manager.calls) == 1


# ---------------------------------------------------------------------------
# Cost pre-flight and cost resolution
# ---------------------------------------------------------------------------


class TestCostEnforcement:
    async def test_budget_precheck_blocks_over_budget_tool(self, tmp_path: Path) -> None:
        invoker, manager, sink, guard, _ = _invoker(
            tmp_path,
            policy_extra={"tool_costs": {"srv.echo": 0.2}},
            execution_extra={"max_usd": 0.1},
            manager_responses=["ok"],
        )
        spec = make_tool(server="srv", name="echo")
        with pytest.raises(BudgetExceededError):
            await invoker.invoke(spec, {"text": "hi"})
        assert manager.calls == []
        assert guard.spent_usd == 0.0
        assert invoker.blocked_calls == 1
        assert invoker.tool_call_count == 0
        # Budget exhaustion stops the run; no success/error TOOL_RESULT is emitted.
        kinds = [event.kind for event in sink.events]
        assert kinds == [EventKind.TOOL_CALL, EventKind.TOOL_BLOCKED]
        assert sink.events[-1].data["stage"] == "budget"

    async def test_exact_budget_tool_succeeds_and_is_charged(self, tmp_path: Path) -> None:
        invoker, manager, _, guard, _ = _invoker(
            tmp_path,
            policy_extra={"tool_costs": {"srv.echo": 0.1}},
            execution_extra={"max_usd": 0.1},
            manager_responses=["ok"],
        )
        spec = make_tool(server="srv", name="echo")
        assert await invoker.invoke(spec, {"text": "hi"}) == "ok"
        assert guard.spent_usd == pytest.approx(0.1)
        assert len(manager.calls) == 1

    def test_resolve_tool_cost_precedence(self, tmp_path: Path) -> None:
        config = load_test_config(
            tmp_path,
            {
                "servers": {"srv": _server_config(trusted=True, cost=0.03)},
                "policies": {
                    "tool_costs": {
                        "srv.echo": 0.05,
                        "echo2": 0.04,
                        "*": 0.02,
                    }
                },
            },
        )
        assert resolve_tool_cost(config, make_tool(server="srv", name="echo")) == 0.05
        assert resolve_tool_cost(config, make_tool(server="srv", name="echo2")) == 0.04
        assert resolve_tool_cost(config, make_tool(server="srv", name="other")) == 0.02

        default_config = load_test_config(
            tmp_path, {"servers": {"srv": _server_config(trusted=True, cost=0.03)}}
        )
        assert resolve_tool_cost(default_config, make_tool(server="srv", name="other")) == 0.03
        unknown = make_tool(server="ghost", name="other")
        # No server entry and no wildcard cost configured.
        assert resolve_tool_cost(default_config, unknown) == 0.0


# ---------------------------------------------------------------------------
# Untrusted output rendering and counting
# ---------------------------------------------------------------------------


class TestOutputRendering:
    async def test_invoke_returns_raw_text_render_output_wraps_it(self, tmp_path: Path) -> None:
        invoker, manager, _, _, _ = _invoker(
            tmp_path, manager_responses=["raw sk-1234567890abcdef output"]
        )
        spec = make_tool(server="srv", name="echo")
        raw = await invoker.invoke(spec, {"text": "hi"})
        assert raw == "raw sk-1234567890abcdef output"
        assert len(manager.calls) == 1

        envelope = json.loads(invoker.render_output(spec, raw))
        assert envelope["untrusted_tool_output"] is True
        assert envelope["source"] == "srv.echo"
        assert "sk-1234567890abcdef" not in envelope["content"]
        assert "[REDACTED]" in envelope["content"]
        assert "truncated" not in envelope

    async def test_render_output_redacts_extra_secrets_and_truncates(self, tmp_path: Path) -> None:
        invoker, _, _, _, _ = _invoker(
            tmp_path,
            execution_extra={"max_tool_output_chars": 500},
            extra_secrets=("custom-secret-value",),
        )
        spec = make_tool(server="srv", name="echo")
        text = "custom-secret-value " + "x" * 2000
        envelope = json.loads(invoker.render_output(spec, text))
        assert envelope["untrusted_tool_output"] is True
        assert envelope["truncated"] is True
        assert "custom-secret-value" not in envelope["content"]
        assert "[REDACTED]" in envelope["content"]
        assert len(envelope["content"]) <= 500


# ---------------------------------------------------------------------------
# LangChain adapters
# ---------------------------------------------------------------------------


class TestAdapters:
    async def test_adapter_wraps_output_and_passes_arguments(self, tmp_path: Path) -> None:
        invoker, manager, _, _, _ = _invoker(
            tmp_path, manager_responses=["search result sk-1234567890abcdef"]
        )
        spec = make_tool(server="srv", name="echo", description="Echo helper")
        tools = build_langchain_tools([spec], invoker)
        assert len(tools) == 1
        tool = tools[0]
        assert tool.name == spec.model_name
        assert tool.description == "Echo helper"
        assert tool.metadata["mcp_tool_id"] == spec.id
        assert tool.metadata["mcp_server"] == "srv"
        assert "mcp" in tool.tags

        result = await tool.ainvoke({"text": "hi"})
        assert isinstance(result, str)
        envelope = json.loads(result)
        assert envelope["untrusted_tool_output"] is True
        assert envelope["source"] == "srv.echo"
        assert "sk-1234567890abcdef" not in envelope["content"]
        assert manager.calls == [("srv.echo", {"text": "hi"})]

    async def test_adapter_turns_policy_error_into_tool_error_string(self, tmp_path: Path) -> None:
        invoker, manager, _, _, _ = _invoker(
            tmp_path, policy_extra={"denied_tools": ["srv.echo"]}, manager_responses=["ok"]
        )
        spec = make_tool(server="srv", name="echo")
        tool = build_langchain_tools([spec], invoker)[0]
        result = await tool.ainvoke({"text": "hi"})
        assert isinstance(result, str)
        assert "srv.echo" in result
        assert "denied" in result.lower()
        assert manager.calls == []

    async def test_adapter_propagates_budget_exceeded(self, tmp_path: Path) -> None:
        invoker, manager, _, _, _ = _invoker(
            tmp_path,
            policy_extra={"tool_costs": {"srv.echo": 0.2}},
            execution_extra={"max_usd": 0.1},
            manager_responses=["ok"],
        )
        spec = make_tool(server="srv", name="echo")
        tool = build_langchain_tools([spec], invoker)[0]
        with pytest.raises(BudgetExceededError):
            await tool.ainvoke({"text": "hi"})
        assert manager.calls == []

    def test_config_helper_writes_file(self, tmp_path: Path) -> None:
        path = write_config(tmp_path, {"servers": {"srv": _server_config()}})
        assert path.is_file()
