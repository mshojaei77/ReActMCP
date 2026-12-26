"""Event constructors for the desktop protocol.

Events are observable state changes only. They never carry model chain-of-thought.
"""

from __future__ import annotations

from reactmcp.desktop.protocol import Event, event


def system_ready(details: dict[str, object]) -> Event:
    return event("system.ready", details)


def system_health_changed(health: dict[str, object]) -> Event:
    return event("system.health_changed", {"health": health})


def system_error(message: str, *, details: dict[str, object] | None = None) -> Event:
    payload: dict[str, object] = {"message": message}
    if details:
        payload.update(details)
    return event("system.error", payload)


def chat_started(execution_id: str, preview: str) -> Event:
    return event(
        "chat.started",
        {"execution_id": execution_id, "preview": preview[:200]},
        correlation_id=execution_id,
    )


def chat_activity(execution_id: str, phase: str, label: str) -> Event:
    return event(
        "chat.activity",
        {"execution_id": execution_id, "phase": phase, "label": label},
        correlation_id=execution_id,
    )


def chat_completed(execution_id: str, payload: dict[str, object]) -> Event:
    return event(
        "chat.completed",
        {"execution_id": execution_id, **payload},
        correlation_id=execution_id,
    )


def chat_failed(execution_id: str, error: str) -> Event:
    return event(
        "chat.failed",
        {"execution_id": execution_id, "error": error},
        correlation_id=execution_id,
    )


def chat_cancelled(execution_id: str) -> Event:
    return event("chat.cancelled", {"execution_id": execution_id}, correlation_id=execution_id)


def task_updated(task_id: str, task: dict[str, object]) -> Event:
    return event("task.updated", {"task_id": task_id, "task": task})


def approval_required(request_id: str, operation: str) -> Event:
    return event(
        "approval.required",
        {"request_id": request_id, "operation": operation},
        correlation_id=request_id,
    )
