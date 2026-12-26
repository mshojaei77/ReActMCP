"""Adapter from ChatService to the existing ReActMCP agent runtime."""

from __future__ import annotations

from typing import Any

from reactmcp.personal.sessions import TurnRunner


class AgentTurnRunner(TurnRunner):
    """Run each turn through the existing LangGraph/ReAct runtime.

    The rendered context (history + memories) is prepended to the user goal so
    the agent has prior turns and personal context. The runtime itself owns
    model selection, tool discovery, permissions, budget and tracing.
    """

    def __init__(
        self,
        config_path: str | None = None,
        *,
        profile: str | None = None,
        max_usd: float | None = None,
        env: dict[str, str] | None = None,
        load_env_file: bool = True,
    ) -> None:
        self._config_path = config_path
        self._profile = profile
        self._max_usd = max_usd
        self._env = env
        self._load_env_file = load_env_file
        self._config: Any | None = None
        self._runtime: Any | None = None

    def _ensure_runtime(self) -> Any:
        if self._runtime is None:
            from reactmcp.agents.runtime import AgentRuntime
            from reactmcp.core.config import load_config

            self._config = load_config(
                self._config_path,
                env=self._env,
                load_env_file=self._load_env_file,
            )
            self._runtime = AgentRuntime(self._config, env=self._env)
        return self._runtime

    async def run(
        self,
        goal: str,
        history: list[dict[str, Any]],
        context: str,
    ) -> str:
        runtime = self._ensure_runtime()
        prompt = f"{context}\n\nUser: {goal}" if context else goal
        result = await runtime.run(
            prompt,
            profile=self._profile,
            max_usd=self._max_usd,
        )
        answer = str(getattr(result, "answer", "") or "").strip()
        if not answer:
            status = getattr(result, "status", "unknown")
            raise RuntimeError(f"assistant produced no answer (status={status})")
        return answer
