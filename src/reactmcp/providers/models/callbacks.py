"""LangChain callback that charges reported model usage to ``CostGuard``.

Token usage comes from ``AIMessage.usage_metadata`` (or the provider's
``llm_output.token_usage`` when present). If a completed call reports no usage
at all, it is recorded as an unpriced call so the gap is visible in the budget
snapshot instead of being hidden as zero cost.

Pricing attribution matches the model name reported by the provider against
the configured model names; when no name matches, the run's selected model
settings are used.
"""

from __future__ import annotations

from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

from reactmcp.core.budget import CostGuard
from reactmcp.core.config import ModelSettings


class CostTrackingCallback(BaseCallbackHandler):
    """Charges each completed chat model call to a shared ``CostGuard``.

    ``raise_error = True`` ensures a ``BudgetExceededError`` raised while
    charging propagates and stops the run instead of being logged and ignored.
    """

    raise_error = True

    def __init__(
        self,
        *,
        cost_guard: CostGuard,
        models: dict[str, ModelSettings],
        default_model: str,
    ) -> None:
        super().__init__()
        self._cost_guard = cost_guard
        self._models = dict(models)
        self._default_model = default_model
        self.model_calls = 0

    def _match_settings(self, reported_model: str | None) -> tuple[str, ModelSettings]:
        default = self._models[self._default_model]
        if reported_model:
            for name, settings in self._models.items():
                if reported_model in {name, settings.model}:
                    return name, settings
            # OpenRouter and some gateways report "vendor/model"; match on the suffix too.
            for name, settings in self._models.items():
                if reported_model.endswith(f"/{settings.model}"):
                    return name, settings
        return self._default_model, default

    @staticmethod
    def _extract_usage(response: LLMResult) -> tuple[int | None, int | None]:
        for generation_list in response.generations or []:
            for generation in generation_list:
                message = getattr(generation, "message", None)
                usage = getattr(message, "usage_metadata", None)
                if isinstance(usage, dict):
                    input_tokens = usage.get("input_tokens")
                    output_tokens = usage.get("output_tokens")
                    if input_tokens is not None or output_tokens is not None:
                        return (
                            int(input_tokens) if input_tokens is not None else None,
                            int(output_tokens) if output_tokens is not None else None,
                        )
        llm_output = response.llm_output or {}
        token_usage = llm_output.get("token_usage") or llm_output.get("usage")
        if isinstance(token_usage, dict):
            input_tokens = token_usage.get("prompt_tokens", token_usage.get("input_tokens"))
            output_tokens = token_usage.get("completion_tokens", token_usage.get("output_tokens"))
            if input_tokens is not None or output_tokens is not None:
                return (
                    int(input_tokens) if input_tokens is not None else None,
                    int(output_tokens) if output_tokens is not None else None,
                )
        return None, None

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        self.model_calls += 1
        llm_output = response.llm_output or {}
        reported_model = llm_output.get("model_name") or llm_output.get("model")
        if not isinstance(reported_model, str):
            reported_model = None
        _config_name, settings = self._match_settings(reported_model)
        input_tokens, output_tokens = self._extract_usage(response)
        self._cost_guard.charge_model(
            provider=settings.provider.value,
            model=reported_model or settings.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            input_usd_per_mtok=settings.input_usd_per_mtok,
            output_usd_per_mtok=settings.output_usd_per_mtok,
        )


__all__ = ["CostTrackingCallback"]
