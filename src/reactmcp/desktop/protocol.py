"""Versioned JSON-RPC protocol for the ReActor desktop sidecar."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 1_000_000
BACKEND_VERSION = "0.1.0-alpha"

ProtocolLiteral = Literal[1]


class ProtocolError(Exception):
    """Raised when a line is not a valid protocol message."""

    def __init__(self, message: str, *, code: str = "INVALID_PROTOCOL") -> None:
        super().__init__(message)
        self.code = code


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Error(_Strict):
    code: str
    message: str
    data: Any = None


class Request(_Strict):
    protocol_version: ProtocolLiteral
    type: Literal["request"] = "request"
    id: str = Field(min_length=1)
    method: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)


class Response(_Strict):
    protocol_version: ProtocolLiteral
    type: Literal["response"] = "response"
    id: str
    result: Any = None
    error: Error | None = None


class Event(_Strict):
    protocol_version: ProtocolLiteral
    type: Literal["event"] = "event"
    event: str
    id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def parse_request(line: str) -> Request:
    """Parse and validate one newline-delimited request.

    The caller must enforce the byte-size limit before calling this. Unknown
    fields, wrong versions and wrong types are rejected rather than ignored.
    """
    if len(line.encode("utf-8")) > MAX_MESSAGE_BYTES:
        raise ProtocolError("message exceeds maximum size", code="MESSAGE_TOO_LARGE")
    try:
        raw = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"invalid JSON: {exc.msg}") from exc
    if not isinstance(raw, dict):
        raise ProtocolError("message must be a JSON object")
    try:
        return Request.model_validate(raw)
    except ValidationError as exc:
        raise ProtocolError(str(exc)) from exc


def ok(response_id: str, result: Any) -> Response:
    return Response(protocol_version=PROTOCOL_VERSION, id=response_id, result=result)


def fail(
    response_id: str,
    code: str,
    message: str,
    *,
    data: Any = None,
) -> Response:
    return Response(
        protocol_version=PROTOCOL_VERSION,
        id=response_id,
        error=Error(code=code, message=message, data=data),
    )


def event(
    name: str,
    payload: dict[str, Any],
    *,
    correlation_id: str | None = None,
) -> Event:
    return Event(
        protocol_version=PROTOCOL_VERSION,
        event=name,
        id=correlation_id,
        payload=payload,
    )


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()

