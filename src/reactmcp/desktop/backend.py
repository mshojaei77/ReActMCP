"""Concrete backend operations behind the desktop JSON-RPC methods."""

from __future__ import annotations

import asyncio
import os
import platform
import sys
import uuid
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from reactmcp.core.config import load_config
from reactmcp.desktop.protocol import BACKEND_VERSION, event
from reactmcp.personal import (
    AgentTurnRunner,
    ChatService,
    IntegrationStore,
    PersonalStore,
    TaskStore,
)
from reactmcp.personal.sessions import TurnRunner
from reactmcp.personal.storage import default_db_path

Emitter = Callable[[object], None]


class Backend:
    streaming = False
    task_engine_active = False

    def request_shutdown(self) -> None:
        self.shutdown()

    def approve(self, params: dict[str, Any]) -> dict[str, bool]:
        raise ValueError("No approval pending")

    def __init__(
        self,
        *,
        config_path: str | None = None,
        db_path: str | Path | None = None,
        emit: Emitter | None = None,
        runner: TurnRunner | None = None,
        env: dict[str, str] | None = None,
        load_env_file: bool = True,
    ) -> None:
        self.version = BACKEND_VERSION
        self.config_path = config_path or os.environ.get("REACTOR_CONFIG") or None
        self.db_path = Path(db_path or os.environ.get("REACTOR_DB_PATH") or default_db_path())
        self._emit = emit
        self._env = env
        self._load_env_file = load_env_file
        self._history_limit = 8
        self._memory_limit = 5
        self._executions: dict[str, asyncio.Task[Any]] = {}
        self._shutting_down = False
        self._stores_closed = False

        self.store = PersonalStore(self.db_path)
        self.tasks = TaskStore(self.db_path)
        self.integrations = IntegrationStore(self.db_path)
        self.chat = ChatService(
            self.store,
            runner
            or AgentTurnRunner(
                self.config_path,
                env=self._env,
                load_env_file=self._load_env_file,
            ),
            history_limit=self._history_limit,
            memory_limit=self._memory_limit,
        )

    # ------------------------------------------------------------------
    def _emit_event(
        self, name: str, payload: dict[str, Any], *, correlation_id: str | None = None
    ) -> None:
        if self._emit is not None:
            self._emit(event(name, payload, correlation_id=correlation_id))

    def log_error(self, method: str, exc: BaseException) -> None:
        # Diagnostics only; never send exception text or locals to the client.
        print(
            f"[desktop] {method}: {type(exc).__name__}",
            file=sys.stderr,
            flush=True,
        )

    def new_id(self) -> str:
        return uuid.uuid4().hex

    # ------------------------------------------------------------------
    async def health(self) -> dict[str, Any]:
        config_path = self.config_path
        config_exists = (
            await asyncio.to_thread(Path(config_path).exists) if config_path is not None else False
        )
        return {
            "ok": True,
            "protocol_version": 1,
            "backend_version": self.version,
            "python": platform.python_version(),
            "database": {
                "path": str(self.db_path),
                "exists": self.db_path.exists(),
                "writable": os.access(self.db_path.parent, os.W_OK),
            },
            "config": {
                "path": config_path,
                "exists": config_exists,
            },
            "runtime": {
                "task_engine": self.task_engine_active,
                "chat_service": True,
                "agent_extra_installed": _agent_extra_installed(),
                "bundled_runtime": bool(getattr(sys, "frozen", False)),
            },
            "active_executions": len(self._executions),
            "streaming_supported": self.streaming,
        }

    # ------------------------------------------------------------------
    async def chat_send(
        self,
        text: str,
        *,
        conversation_id: str | None,
        include_memory: bool,
        execution_id: str,
    ) -> dict[str, Any]:
        task = asyncio.current_task()
        if not task or execution_id in self._executions:
            raise ValueError("Execution ID already active")
        self._executions[execution_id] = task
        self._emit_event(
            "chat.started",
            {"execution_id": execution_id, "preview": text[:200]},
            correlation_id=execution_id,
        )
        self._emit_event(
            "chat.activity",
            {"execution_id": execution_id, "phase": "preparing", "label": "Preparing your answer"},
            correlation_id=execution_id,
        )
        try:
            if conversation_id is None:
                conversation_id = self.chat.new_conversation(text[:64])
            result = await self.chat.send(
                conversation_id,
                text,
                include_memory=include_memory,
            )
            self._emit_event(
                "chat.completed",
                {
                    "execution_id": execution_id,
                    "conversation_id": conversation_id,
                    "reply": result.reply,
                    "context_chars": result.context_chars,
                    "context_truncated": result.context_truncated,
                    "memory_ids": list(result.memory_ids),
                },
                correlation_id=execution_id,
            )
            return {
                "execution_id": execution_id,
                "conversation_id": conversation_id,
                "reply": result.reply,
                "user_message_id": result.user_message_id,
                "assistant_message_id": result.assistant_message_id,
                "context_chars": result.context_chars,
                "context_truncated": result.context_truncated,
                "memory_ids": list(result.memory_ids),
                "elapsed_ms": result.elapsed_ms,
            }
        except asyncio.CancelledError:
            self._emit_event(
                "chat.cancelled",
                {"execution_id": execution_id, "conversation_id": conversation_id},
                correlation_id=execution_id,
            )
            raise
        except Exception as exc:
            self._emit_event(
                "chat.failed",
                {
                    "execution_id": execution_id,
                    "conversation_id": conversation_id,
                    "error": type(exc).__name__,
                },
                correlation_id=execution_id,
            )
            raise
        finally:
            self._executions.pop(execution_id, None)

    async def cancel_execution(self, execution_id: str) -> bool:
        task = self._executions.get(execution_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    async def chat_history(self, conversation_id: str, *, limit: int) -> list[dict[str, Any]]:
        return self.store.list_messages(conversation_id, limit=limit)

    async def conversations(self, *, limit: int) -> list[dict[str, Any]]:
        return self.store.list_conversations(limit)

    async def delete_conversation(self, conversation_id: str) -> bool:
        return self.store.delete_conversation(conversation_id)

    # ------------------------------------------------------------------
    async def settings_get(self) -> dict[str, Any]:
        return {
            "config_path": self.config_path,
            "data_dir": str(self.db_path.parent),
            "history_limit": self._history_limit,
            "memory_limit": self._memory_limit,
            "streaming_supported": self.streaming,
            "active_executions": len(self._executions),
        }

    async def settings_update(
        self,
        *,
        history_limit: int | None,
        memory_limit: int | None,
    ) -> dict[str, Any]:
        if history_limit is not None:
            if not isinstance(history_limit, int) or isinstance(history_limit, bool):
                raise ValueError("history_limit must be an integer")
            if not 1 <= history_limit <= 100:
                raise ValueError("history_limit must be between 1 and 100")
            self._history_limit = history_limit
            self.chat._history_limit = history_limit
        if memory_limit is not None:
            if not isinstance(memory_limit, int) or isinstance(memory_limit, bool):
                raise ValueError("memory_limit must be an integer")
            if not 0 <= memory_limit <= 50:
                raise ValueError("memory_limit must be between 0 and 50")
            self._memory_limit = memory_limit
            self.chat._memory_limit = memory_limit
        return await self.settings_get()

    # ------------------------------------------------------------------
    def _load_config(self) -> Any | None:
        if not self.config_path:
            return None
        path = Path(self.config_path)
        if not path.exists():
            return None
        return load_config(
            self.config_path,
            env=self._env,
            load_env_file=self._load_env_file,
        )

    async def provider_list(self) -> dict[str, Any]:
        config = self._load_config()
        if config is None:
            return {"configured": False, "models": [], "default_model": None}
        models = [
            {
                "name": name,
                "provider": model.provider.value,
                "model": model.model,
                "base_url": model.resolved_base_url,
                "streaming": model.capabilities.streaming,
            }
            for name, model in config.models.items()
        ]
        return {
            "configured": True,
            "default_model": config.default_model,
            "models": models,
        }

    async def provider_status(self) -> dict[str, Any]:
        config = self._load_config()
        if config is None:
            return {
                "configured": False,
                "reason": "no configuration file",
                "streaming": False,
            }
        model = config.models.get(config.default_model)
        if model is None:
            return {"configured": False, "reason": "default model missing", "streaming": False}
        env_name = model.resolved_api_key_env
        env = os.environ if self._env is None else self._env
        has_key = bool(env_name and env.get(env_name))
        return {
            "configured": True,
            "default_model": config.default_model,
            "provider": model.provider.value,
            "model": model.model,
            "api_key_env": env_name,
            "has_api_key": has_key,
            "base_url": model.resolved_base_url,
            "streaming": self.streaming and model.capabilities.streaming,
        }

    # ------------------------------------------------------------------
    async def task_list(self, *, limit: int) -> list[dict[str, Any]]:
        return self.tasks.list_tasks(limit=limit)

    async def task_get(self, task_id: str) -> dict[str, Any] | None:
        return self.tasks.get_task(task_id)

    async def task_cancel(self, task_id: str) -> bool:
        return self.tasks.cancel_task(task_id, "cancelled from desktop")

    # ------------------------------------------------------------------
    async def integration_catalog(self) -> list[dict[str, Any]]:
        return self.integrations.catalog()

    async def integration_connections(self) -> list[dict[str, Any]]:
        return self.integrations.list_connections()

    async def set_connection_enabled(self, connection_id: str, enabled: bool) -> bool:
        return self.integrations.set_enabled(connection_id, enabled)

    # ------------------------------------------------------------------
    def shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        for task in list(self._executions.values()):
            task.cancel()
        for store in (self.store, self.tasks, self.integrations):
            with suppress(Exception):
                store.close()
        self._stores_closed = True


def _agent_extra_installed() -> bool:
    try:
        import langchain  # noqa: F401
        import langgraph  # noqa: F401
    except Exception:
        return False
    return True
