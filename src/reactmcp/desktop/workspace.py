"""Application lifecycle and data ownership for the ReActor desktop backend."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from reactmcp.desktop.backend import Backend, Emitter
from reactmcp.personal.assistant import AgentTurnRunner
from reactmcp.personal.storage import default_data_dir


class Workspace(Backend):
    """One per-user desktop workspace backed by the existing personal services."""

    def __init__(self, *, emit: Emitter | None = None) -> None:
        development = os.environ.get("REACTOR_DEV_MODE") == "1"
        config_path = self._config_path(development)
        env: dict[str, str] | None = None if development else {}
        super().__init__(
            config_path=config_path,
            emit=emit,
            runner=AgentTurnRunner(
                config_path,
                env=env,
                load_env_file=development,
            ),
            env=env,
            load_env_file=development,
        )
        self._started = False
        self._shutdown_requested = False

    @staticmethod
    def _config_path(development: bool) -> str:
        configured = os.environ.get("REACTOR_CONFIG")
        if configured:
            return configured
        if development:
            project = Path(__file__).resolve().parents[3]
            candidate = project / "reactmcp.yaml"
            if candidate.is_file():
                return str(candidate)
        return str(default_data_dir() / "reactor.yaml")

    async def start(self) -> None:
        if self._started:
            return
        if self._shutdown_requested:
            raise RuntimeError("workspace is shutting down")
        self._started = True

    def request_shutdown(self) -> None:
        self._shutdown_requested = True

    async def stop(self) -> None:
        self.shutdown()
        self._started = False

    async def provider_status(self) -> dict[str, Any]:
        status = await super().provider_status()
        status["streaming"] = self.streaming
        return status
