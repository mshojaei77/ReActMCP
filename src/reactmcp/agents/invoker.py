"""Policy-enforcing tool invocation boundary.

Every tool call goes through: schema validation, permission policy, loop
limits, optional risk decision, approval gate, cost pre-flight, MCP execution
(with optional recovery) and untrusted-output wrapping.

Decisions can only make this boundary stricter (for example requiring approval
for a high-risk call); they can never override a denial from the policy engine.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError

from reactmcp.core.budget import CostGuard
from reactmcp.core.config import ReActMCPConfig
from reactmcp.core.errors import (
    ApprovalRequiredError,
    BudgetExceededError,
    ConfigurationError,
    DecisionError,
    LoopDetectedError,
    MCPConnectionError,
    MCPProtocolError,
    MCPToolError,
    PermissionDeniedError,
    ToolArgumentError,
)
from reactmcp.core.events import EventKind, EventStatus
from reactmcp.core.policies import PermissionEngine
from reactmcp.core.security import wrap_untrusted_tool_output
from reactmcp.decisions.engine import DecisionEngine
from reactmcp.decisions.models import DecisionResult
from reactmcp.mcp.manager import MCPManager
from reactmcp.mcp.models import ToolSpec
from reactmcp.observability.tracer import Tracer

RISK_APPROVAL_THRESHOLD = 2.0


@dataclass(frozen=True)
class ApprovalRequest:
    tool_id: str
    tool_name: str
    description: str
    arguments: dict[str, Any]
    reason: str
    risk_score: float | None = None


ApprovalHandler = Callable[[ApprovalRequest], Awaitable[bool] | bool]


def resolve_tool_cost(config: ReActMCPConfig, spec: ToolSpec) -> float:
    """Resolve a per-call tool cost from policy overrides, then the server default."""
    costs = config.policies.tool_costs
    if spec.id in costs:
        return float(costs[spec.id])
    if spec.name in costs:
        return float(costs[spec.name])
    if "*" in costs:
        return float(costs["*"])
    server = config.servers.get(spec.server)
    return float(server.cost_per_call_usd) if server is not None else 0.0


def risk_requires_approval(result: DecisionResult | None, *, failed: bool = False) -> bool:
    """A risk decision may require approval; escalation/denial/unknown fails closed."""
    if failed:
        return True
    if result is None or result.skipped:
        return False
    if result.requires_escalation or result.denied or result.value is None:
        return True
    try:
        return float(result.value) >= RISK_APPROVAL_THRESHOLD
    except (TypeError, ValueError):
        return True


class ToolInvoker:
    def __init__(
        self,
        *,
        config: ReActMCPConfig,
        manager: MCPManager,
        policy: PermissionEngine,
        cost_guard: CostGuard,
        decisions: DecisionEngine | None = None,
        tracer: Tracer | None = None,
        approval_handler: ApprovalHandler | None = None,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        self._config = config
        self._manager = manager
        self._policy = policy
        self._cost_guard = cost_guard
        self._decisions = decisions
        self._tracer = tracer
        self._approval_handler = approval_handler
        self._extra_secrets = tuple(extra_secrets)
        self._call_counts: dict[str, int] = {}
        self.tool_call_count = 0
        self.blocked_calls = 0
        self.failed_tools: list[str] = []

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

    def render_output(self, spec: ToolSpec, text: str) -> str:
        return wrap_untrusted_tool_output(
            source=spec.id,
            content=text,
            max_chars=self._config.execution.max_tool_output_chars,
            extra_secrets=self._extra_secrets,
        )

    @staticmethod
    def _validate_arguments(spec: ToolSpec, arguments: dict[str, Any]) -> None:
        if not isinstance(arguments, dict):
            raise ToolArgumentError("Tool arguments must be a JSON object", tool=spec.id)
        try:
            validator = Draft202012Validator(spec.input_schema or {"type": "object"})
        except SchemaError as exc:
            raise MCPProtocolError(
                "Tool has an invalid input schema", tool=spec.id, server=spec.server
            ) from exc
        errors = sorted(validator.iter_errors(arguments), key=lambda error: list(error.path))
        if errors:
            first: ValidationError = errors[0]
            path = ".".join(str(part) for part in first.path) or "<root>"
            raise ToolArgumentError(
                "Tool arguments do not match the tool schema",
                tool=spec.id,
                path=path,
                detail=first.message,
            )

    async def _approve(self, request: ApprovalRequest) -> bool:
        if self._approval_handler is None:
            return False
        outcome = self._approval_handler(request)
        if inspect.isawaitable(outcome):
            outcome = await outcome
        return bool(outcome)

    async def invoke(self, spec: ToolSpec, arguments: dict[str, Any]) -> str:
        started = time.perf_counter()
        self._emit(EventKind.TOOL_CALL, data={"tool": spec.id, "arguments": arguments})
        try:
            text = await self._invoke(spec, arguments)
        except BudgetExceededError:
            raise
        except Exception as exc:
            self.failed_tools.append(spec.id)
            self._emit(
                EventKind.TOOL_RESULT,
                status=EventStatus.ERROR,
                latency_ms=round((time.perf_counter() - started) * 1000, 3),
                data={"tool": spec.id, "error_type": type(exc).__name__, "error": str(exc)},
            )
            raise
        self._emit(
            EventKind.TOOL_RESULT,
            status=EventStatus.OK,
            latency_ms=round((time.perf_counter() - started) * 1000, 3),
            data={
                "tool": spec.id,
                "chars": len(text),
                "digest": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
            },
        )
        return text

    async def _invoke(self, spec: ToolSpec, arguments: dict[str, Any]) -> str:
        execution = self._config.execution
        server = self._config.servers.get(spec.server)
        if server is None:
            raise MCPProtocolError(
                "Tool belongs to an unknown server", tool=spec.id, server=spec.server
            )

        self._validate_arguments(spec, arguments)

        read_only = self._policy.is_read_only(
            spec.id, spec.name, annotation_read_only=server.trusted and spec.annotations.read_only
        )
        estimated_cost = resolve_tool_cost(self._config, spec)
        authorization = self._policy.authorize(
            spec.id,
            tool_name=spec.name,
            read_only=read_only,
            server_trusted=server.trusted,
            estimated_cost_usd=estimated_cost,
        )
        if not authorization.allowed:
            self.blocked_calls += 1
            self._emit(
                EventKind.TOOL_BLOCKED,
                status=EventStatus.BLOCKED,
                data={
                    "tool": spec.id,
                    "stage": "permission",
                    "rule": authorization.rule,
                    "reason": authorization.reason,
                },
            )
            raise PermissionDeniedError(authorization.reason, tool=spec.id, rule=authorization.rule)

        fingerprint = hashlib.sha256(
            json.dumps(
                {"tool": spec.id, "arguments": arguments}, sort_keys=True, default=str
            ).encode("utf-8")
        ).hexdigest()
        previous = self._call_counts.get(fingerprint, 0)
        max_calls = execution.max_repeated_tool_calls
        if previous >= max_calls:
            self.blocked_calls += 1
            self._emit(
                EventKind.TOOL_BLOCKED,
                status=EventStatus.BLOCKED,
                data={
                    "tool": spec.id,
                    "stage": "loop",
                    "repeat_count": previous + 1,
                    "limit": max_calls,
                },
            )
            raise LoopDetectedError(
                "Identical tool call repeated too many times", tool=spec.id, limit=max_calls
            )

        if self._decisions is not None and previous >= 1:
            try:
                loop_result = await self._decisions.control_loop(
                    tool_id=spec.id,
                    arguments=arguments,
                    repeat_count=previous + 1,
                    limit=max_calls,
                )
            except (DecisionError, ConfigurationError):
                loop_result = None
            if (
                loop_result is not None
                and not loop_result.skipped
                and not loop_result.requires_escalation
                and not loop_result.denied
                and loop_result.value == "stop"
            ):
                self.blocked_calls += 1
                self._emit(
                    EventKind.TOOL_BLOCKED,
                    status=EventStatus.BLOCKED,
                    data={
                        "tool": spec.id,
                        "stage": "loop_decision",
                        "decision": loop_result.model_dump(mode="json"),
                    },
                )
                raise LoopDetectedError(
                    "Loop-control decision stopped a repeated tool call",
                    tool=spec.id,
                    repeat_count=previous + 1,
                )

        reasons: list[str] = []
        if authorization.requires_approval:
            reasons.append(authorization.reason)
        risk_score: float | None = None

        if self._decisions is not None:
            risk_failed = False
            risk_result: DecisionResult | None = None
            try:
                risk_result = await self._decisions.assess_tool_risk(
                    tool_id=spec.id,
                    tool_name=spec.name,
                    description=spec.description,
                    arguments=arguments,
                    server_trusted=server.trusted,
                    read_only=read_only,
                    destructive=spec.annotations.destructive,
                )
            except (DecisionError, ConfigurationError):
                risk_failed = True
            if risk_result is not None:
                if risk_result.value is not None:
                    try:
                        risk_score = float(risk_result.value)
                    except (TypeError, ValueError):
                        risk_score = None
                if risk_requires_approval(risk_result, failed=risk_failed):
                    detail = (
                        risk_result.fallback_reason or risk_result.rationale or "risk assessment"
                    )
                    reasons.append(f"risk decision requires approval ({detail})")
            elif risk_failed:
                reasons.append("risk assessment failed; requiring approval as a precaution")

        if reasons:
            request = ApprovalRequest(
                tool_id=spec.id,
                tool_name=spec.name,
                description=spec.description,
                arguments=arguments,
                reason="; ".join(dict.fromkeys(reasons)),
                risk_score=risk_score,
            )
            self._emit(
                EventKind.APPROVAL_REQUESTED,
                status=EventStatus.PENDING,
                data={"tool": spec.id, "reason": request.reason, "risk_score": risk_score},
            )
            approved = await self._approve(request)
            self._emit(
                EventKind.APPROVAL_RESOLVED,
                status=EventStatus.OK if approved else EventStatus.BLOCKED,
                data={"tool": spec.id, "approved": approved},
            )
            if not approved:
                self.blocked_calls += 1
                self._emit(
                    EventKind.TOOL_BLOCKED,
                    status=EventStatus.BLOCKED,
                    data={"tool": spec.id, "stage": "approval", "reason": request.reason},
                )
                raise ApprovalRequiredError(
                    f"Tool {spec.id!r} requires approval: {request.reason}",
                    tool=spec.id,
                    reason=request.reason,
                )

        try:
            self._cost_guard.charge_tool(spec.id, estimated_cost)
        except BudgetExceededError:
            self.blocked_calls += 1
            self._emit(
                EventKind.TOOL_BLOCKED,
                status=EventStatus.BLOCKED,
                data={"tool": spec.id, "stage": "budget", "cost_usd": estimated_cost},
            )
            raise

        self._call_counts[fingerprint] = previous + 1
        self.tool_call_count += 1
        recovery_retries = 0
        attempt = 0
        while True:
            attempt += 1
            try:
                result = await self._manager.call_tool(spec, arguments, retry_safe=read_only)
                return result.text
            except (MCPToolError, MCPConnectionError, MCPProtocolError) as exc:
                if (
                    self._decisions is not None
                    and recovery_retries < 1
                    and exc.retryable
                    and (read_only or self._config.execution.retry_mutating_tools)
                ):
                    try:
                        recovery = await self._decisions.decide_recovery(
                            tool_id=spec.id,
                            error_kind=type(exc).__name__,
                            error_message=str(exc),
                            attempt=attempt,
                            max_attempts=attempt + 1,
                            retryable=bool(getattr(exc, "retryable", False)),
                        )
                    except (DecisionError, ConfigurationError):
                        recovery = None
                    if (
                        recovery is not None
                        and not recovery.skipped
                        and not recovery.requires_escalation
                        and not recovery.denied
                        and recovery.value == "retry"
                    ):
                        if not read_only:
                            reason = (
                                "Retry may repeat a side effect after an ambiguous tool failure."
                            )
                            request = ApprovalRequest(
                                tool_id=spec.id,
                                tool_name=spec.name,
                                description=spec.description,
                                arguments=arguments,
                                reason=reason,
                                risk_score=risk_score,
                            )
                            self._emit(
                                EventKind.APPROVAL_REQUESTED,
                                status=EventStatus.PENDING,
                                data={"tool": spec.id, "reason": reason, "risk_score": risk_score},
                            )
                            approved = await self._approve(request)
                            self._emit(
                                EventKind.APPROVAL_RESOLVED,
                                status=EventStatus.OK if approved else EventStatus.BLOCKED,
                                data={"tool": spec.id, "approved": approved},
                            )
                            if not approved:
                                self.blocked_calls += 1
                                self._emit(
                                    EventKind.TOOL_BLOCKED,
                                    status=EventStatus.BLOCKED,
                                    data={"tool": spec.id, "stage": "retry_approval"},
                                )
                                raise ApprovalRequiredError(
                                    f"Retry of {spec.id!r} requires explicit approval",
                                    tool=spec.id,
                                    reason=reason,
                                ) from exc
                        self._cost_guard.charge_tool(spec.id, estimated_cost)
                        recovery_retries += 1
                        await asyncio.sleep(0.05)
                        continue
                raise


__all__ = [
    "RISK_APPROVAL_THRESHOLD",
    "ApprovalHandler",
    "ApprovalRequest",
    "ToolInvoker",
    "resolve_tool_cost",
    "risk_requires_approval",
]
