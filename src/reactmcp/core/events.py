"""Execution event primitives shared by tracing, metrics and decisions."""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


def new_id(prefix: str) -> str:
    """Return a short, sortable-enough unique identifier with a prefix."""
    return f"{prefix}_{uuid.uuid4().hex}"


def new_run_id() -> str:
    return new_id("run")


def new_session_id() -> str:
    return new_id("ses")


def new_decision_id() -> str:
    return new_id("dec")


class EventKind(StrEnum):
    """Stable trace event names. Treat these as a versioned schema."""

    RUN_STARTED = "run.started"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"

    CONFIG_LOADED = "config.loaded"
    MCP_CONNECT = "mcp.connect"
    MCP_DISCOVER = "mcp.discover"
    MCP_CLOSED = "mcp.closed"

    DECISION_REQUESTED = "decision.requested"
    DECISION_COMPLETED = "decision.completed"
    DECISION_FALLBACK = "decision.fallback"
    DECISION_POLICY = "decision.policy"

    MODEL_ROUTED = "model.routed"
    MODEL_REQUEST = "model.request"
    MODEL_RESPONSE = "model.response"

    TOOL_CALL = "tool.call"
    TOOL_RESULT = "tool.result"
    TOOL_BLOCKED = "tool.blocked"

    AGENT_STARTED = "agent.started"
    AGENT_COMPLETED = "agent.completed"

    RESULT_EVALUATED = "result.evaluated"
    BUDGET_UPDATED = "budget.updated"
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_RESOLVED = "approval.resolved"


class EventStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    BLOCKED = "blocked"
    SKIPPED = "skipped"
    PENDING = "pending"


class TraceEvent(BaseModel):
    """One line in a JSONL execution trace.

    ``schema_version`` is part of the wire contract. Bump it when a field is
    removed or changes meaning; additive fields do not require a bump.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    event_id: str = Field(default_factory=lambda: new_id("evt"))
    run_id: str
    session_id: str
    kind: EventKind
    timestamp: str
    status: EventStatus | None = None
    latency_ms: float | None = None
    data: dict[str, Any] = Field(default_factory=dict)
