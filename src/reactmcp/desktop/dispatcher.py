"""Explicit method dispatch for the desktop sidecar.

Only methods registered here are callable. The dispatcher never evaluates
strings as code and never exposes arbitrary attribute access.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from reactmcp.desktop.backend import Backend
from reactmcp.desktop.protocol import (
    Error,
    Request,
    Response,
    event,
    fail,
    ok,
)

Handler = Callable[[dict[str, Any]], Awaitable[Any]]


class MethodNotFound(Exception):
    pass


class InvalidParams(Exception):
    pass


class Dispatcher:
    def __init__(self, backend: Backend) -> None:
        self._backend = backend
        self._handlers: dict[str, Handler] = {}
        self._register_defaults()

    def register(self, method: str, handler: Handler) -> None:
        if method in self._handlers:
            raise ValueError(f"duplicate method: {method}")
        self._handlers[method] = handler

    def _register_defaults(self) -> None:
        b = self._backend
        self.register("system.hello", self._hello)
        self.register("system.health", self._health)
        self.register("system.shutdown", self._shutdown)
        self.register("chat.send", self._chat_send)
        self.register("chat.cancel", self._chat_cancel)
        self.register("chat.history", self._chat_history)
        self.register("chat.conversations.list", self._conversations_list)
        self.register("chat.conversations.delete", self._conversations_delete)
        self.register("settings.get", self._settings_get)
        self.register("settings.update", self._settings_update)
        self.register("provider.list", self._provider_list)
        self.register("provider.status", self._provider_status)
        self.register("task.list", self._task_list)
        self.register("task.get", self._task_get)
        self.register("task.cancel", self._task_cancel)
        self.register("approval.respond", self._approval_respond)
        self.register("integrations.catalog", self._integrations_catalog)
        self.register("integrations.connections", self._integrations_connections)
        self.register("integrations.set_enabled", self._integrations_set_enabled)

    # ------------------------------------------------------------------
    async def dispatch(self, request: Request) -> Response:
        handler = self._handlers.get(request.method)
        if handler is None:
            return fail(request.id, "METHOD_NOT_FOUND", f"unknown method: {request.method}")
        try:
            result = await handler(request.params)
            return ok(request.id, result)
        except InvalidParams as exc:
            return fail(request.id, "INVALID_PARAMS", str(exc))
        except ValueError as exc:
            return fail(request.id, "INVALID_PARAMS", str(exc))
        except asyncio.CancelledError:
            return fail(request.id, "CANCELLED", "request cancelled")
        except Exception as exc:  # noqa: BLE001 - boundary serialization
            self._backend.log_error(request.method, exc)
            return fail(
                request.id,
                "INTERNAL_ERROR",
                "internal backend error",
                data={"method": request.method},
            )

    # ------------------------------------------------------------------
    @staticmethod
    def _require_str(params: dict[str, Any], name: str) -> str:
        value = params.get(name)
        if not isinstance(value, str) or not value.strip():
            raise InvalidParams(f"{name} must be a non-empty string")
        return value

    @staticmethod
    def _optional_str(params: dict[str, Any], name: str) -> str | None:
        value = params.get(name)
        return value if isinstance(value, str) and value else None

    @staticmethod
    def _optional_int(
        params: dict[str, Any],
        name: str,
        default: int,
        *,
        minimum: int,
        maximum: int,
    ) -> int:
        value = params.get(name, default)
        if not isinstance(value, int) or isinstance(value, bool):
            raise InvalidParams(f"{name} must be an integer")
        if not minimum <= value <= maximum:
            raise InvalidParams(f"{name} must be between {minimum} and {maximum}")
        return value

    async def _hello(self, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "protocol_version": 1,
            "backend_version": self._backend.version,
            "capabilities": {
                "streaming": self._backend.streaming,
                "tasks": True,
                "integrations": True,
                "cancellation": True,
            },
            "message": "ReActor desktop sidecar ready",
        }

    async def _health(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._backend.health()

    async def _shutdown(self, params: dict[str, Any]) -> dict[str, bool]:
        self._backend.request_shutdown()
        return {"shutdown": True}

    async def _chat_send(self, params: dict[str, Any]) -> dict[str, Any]:
        text = self._require_str(params, "text")
        conversation_id = self._optional_str(params, "conversation_id")
        include_memory = params.get("include_memory", True)
        if not isinstance(include_memory, bool):
            raise InvalidParams("include_memory must be a boolean")
        execution_id = self._optional_str(params, "execution_id") or self._backend.new_id()
        result = await self._backend.chat_send(
            text,
            conversation_id=conversation_id,
            include_memory=include_memory,
            execution_id=execution_id,
        )
        return result

    async def _chat_cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        execution_id = self._require_str(params, "execution_id")
        cancelled = await self._backend.cancel_execution(execution_id)
        return {"execution_id": execution_id, "cancelled": cancelled}

    async def _chat_history(self, params: dict[str, Any]) -> dict[str, Any]:
        conversation_id = self._require_str(params, "conversation_id")
        limit = self._optional_int(params, "limit", 100, minimum=1, maximum=1000)
        messages = await self._backend.chat_history(conversation_id, limit=limit)
        return {"conversation_id": conversation_id, "messages": messages}

    async def _conversations_list(self, params: dict[str, Any]) -> dict[str, Any]:
        limit = self._optional_int(params, "limit", 50, minimum=1, maximum=200)
        return {"conversations": await self._backend.conversations(limit=limit)}

    async def _conversations_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        conversation_id = self._require_str(params, "conversation_id")
        deleted = await self._backend.delete_conversation(conversation_id)
        return {"conversation_id": conversation_id, "deleted": deleted}

    async def _settings_get(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._backend.settings_get()

    async def _settings_update(self, params: dict[str, Any]) -> dict[str, Any]:
        settings = await self._backend.settings_update(
            history_limit=params.get("history_limit"),
            memory_limit=params.get("memory_limit"),
        )
        return {"settings": settings}

    async def _provider_list(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._backend.provider_list()

    async def _provider_status(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._backend.provider_status()

    async def _task_list(self, params: dict[str, Any]) -> dict[str, Any]:
        limit = self._optional_int(params, "limit", 50, minimum=1, maximum=200)
        return {"tasks": await self._backend.task_list(limit=limit)}

    async def _task_get(self, params: dict[str, Any]) -> dict[str, Any]:
        task_id = self._require_str(params, "task_id")
        task = await self._backend.task_get(task_id)
        if task is None:
            raise InvalidParams(f"unknown task: {task_id}")
        return {"task": task}

    async def _task_cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        task_id = self._require_str(params, "task_id")
        cancelled = await self._backend.task_cancel(task_id)
        return {"task_id": task_id, "cancelled": cancelled}

    async def _approval_respond(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._backend.approve(params)

    async def _integrations_catalog(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"integrations": await self._backend.integration_catalog()}

    async def _integrations_connections(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"connections": await self._backend.integration_connections()}

    async def _integrations_set_enabled(self, params: dict[str, Any]) -> dict[str, Any]:
        connection_id = self._require_str(params, "connection_id")
        enabled = params.get("enabled")
        if not isinstance(enabled, bool):
            raise InvalidParams("enabled must be a boolean")
        updated = await self._backend.set_connection_enabled(connection_id, enabled)
        return {"connection_id": connection_id, "enabled": updated}
