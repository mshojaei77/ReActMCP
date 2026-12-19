"""Provider-independent decision engine.

Responsibilities:

* dispatch typed questions (choice / score / noul) to a configured provider;
* validate answers against the question before anything is adopted;
* apply confidence policy (fallback, escalate or deny);
* fall back to a second provider on provider errors or low confidence;
* record decision telemetry and emit trace events;
* keep costs honest by charging reported decision-provider usage to ``CostGuard``.

The engine returns decisions. It never grants permissions; callers must still
go through the policy engine.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reactmcp.core.budget import CostGuard
from reactmcp.core.config import DecisionsConfig, ModelSettings
from reactmcp.core.errors import (
    ConfigurationError,
    DecisionError,
    InvalidDecisionError,
    ReActMCPError,
)
from reactmcp.core.events import EventKind, EventStatus, new_decision_id, new_id
from reactmcp.core.security import redact_text, sanitize_text
from reactmcp.decisions.models import (
    DecisionQuestion,
    DecisionResult,
    DecisionTask,
    PrimitiveKind,
    ProviderAnswer,
    ToolBrief,
)
from reactmcp.decisions.providers.base import DecisionProvider
from reactmcp.decisions.providers.deterministic import DeterministicDecisionProvider
from reactmcp.decisions.providers.jev import JevProvider
from reactmcp.decisions.providers.llm import LLMDecisionProvider, LocalDecisionProvider
from reactmcp.decisions.tasks import (
    loop_control_question,
    model_routing_question,
    recovery_question,
    result_evaluation_question,
    risk_assessment_question,
    tool_selection_question,
)
from reactmcp.decisions.telemetry import DecisionTelemetry, make_record
from reactmcp.observability.tracer import Tracer

_FALLBACK_SUPPRESS_CLASSES = (DecisionError, ConfigurationError)


@dataclass(frozen=True)
class _ValidatedAnswer:
    answer: ProviderAnswer
    value: str | float
    normalized: float | None
    confidence: float | None
    probabilities: dict[str, float]


def _safe_reason(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    text, _ = sanitize_text(redact_text(text), max_chars=300)
    return text


def _validate_confidence(raw: float | None) -> float | None:
    if raw is None:
        return None
    if not math.isfinite(raw) or not 0.0 <= raw <= 1.0:
        raise InvalidDecisionError("Decision confidence must be between 0 and 1")
    return raw


def _validate_probabilities(raw: Mapping[str, float], allowed: set[str]) -> dict[str, float]:
    result: dict[str, float] = {}
    for key, value in raw.items():
        if key not in allowed:
            raise InvalidDecisionError(
                "Decision probabilities contain an unknown option", option=key
            )
        if not math.isfinite(value) or not 0.0 <= value <= 1.0:
            raise InvalidDecisionError("Decision probabilities must be between 0 and 1", option=key)
        result[key] = value
    return result


def _derive_confidence(explicit: float | None, probabilities: Mapping[str, float]) -> float | None:
    confidence = _validate_confidence(explicit)
    if confidence is None and probabilities:
        confidence = max(probabilities.values())
    return confidence


def validate_answer(question: DecisionQuestion, answer: ProviderAnswer) -> _ValidatedAnswer:
    """Validate a provider answer against its question, raising ``InvalidDecisionError``."""
    if answer.kind is not question.kind:
        raise InvalidDecisionError(
            "Decision answer kind does not match the question",
            expected=question.kind.value,
            received=answer.kind.value,
        )
    if question.kind is PrimitiveKind.CHOICE:
        options = set((question.options or {}).keys())
        if answer.choice not in options:
            raise InvalidDecisionError(
                "Decision chose an option that was not offered", choice=str(answer.choice)
            )
        probabilities = _validate_probabilities(answer.probabilities, options)
        confidence = _derive_confidence(answer.confidence, probabilities)
        return _ValidatedAnswer(answer, answer.choice, None, confidence, probabilities)
    if question.kind is PrimitiveKind.SCORE:
        if answer.score is None or not math.isfinite(answer.score):
            raise InvalidDecisionError("Score decision is missing a finite score")
        scale = question.scale or []
        maximum = float(len(scale) - 1)
        if answer.score < -1e-6 or answer.score > maximum + 1e-6:
            raise InvalidDecisionError(
                "Score decision is outside the rubric range", score=answer.score, maximum=maximum
            )
        score = min(max(answer.score, 0.0), maximum)
        allowed = {str(index) for index in range(len(scale))}
        probabilities = _validate_probabilities(answer.probabilities, allowed)
        confidence = _derive_confidence(answer.confidence, probabilities)
        normalized = score / maximum if maximum > 0 else 0.0
        return _ValidatedAnswer(answer, score, normalized, confidence, probabilities)
    if answer.noul is None or not math.isfinite(answer.noul) or not 0.0 <= answer.noul <= 1.0:
        raise InvalidDecisionError("Noul decision must be between 0 and 1")
    confidence = _validate_confidence(answer.confidence)
    return _ValidatedAnswer(answer, answer.noul, answer.noul, confidence, {})


class DecisionEngine:
    """Runs decision tasks against a configured provider with deterministic fallback."""

    def __init__(
        self,
        config: DecisionsConfig,
        *,
        tracer: Tracer | None = None,
        cost_guard: CostGuard | None = None,
        telemetry: DecisionTelemetry | None = None,
        env: Mapping[str, str] | None = None,
        providers: Mapping[str, DecisionProvider] | None = None,
    ) -> None:
        self._config = config
        self._tracer = tracer
        self._cost_guard = cost_guard
        self._env = os.environ if env is None else env
        self._run_id = tracer.run_id if tracer is not None else new_id("run")
        if telemetry is None:
            path: Path | None = None
            if tracer is not None and tracer.trace_paths:
                trace_path = tracer.trace_paths[0]
                path = trace_path.with_name(f"{trace_path.stem}.decisions.jsonl")
            telemetry = DecisionTelemetry(run_id=self._run_id, path=path)
        self._telemetry = telemetry
        self._providers: dict[str, DecisionProvider] = dict(providers or {})
        self._owned: set[str] = set()

    @property
    def telemetry(self) -> DecisionTelemetry:
        return self._telemetry

    @property
    def config(self) -> DecisionsConfig:
        return self._config

    def _active(self, task: DecisionTask) -> bool:
        return self._config.enabled and self._config.tasks.enabled(task.value)

    def _get_provider(self, name: str) -> DecisionProvider:
        if name in self._providers:
            return self._providers[name]
        provider: DecisionProvider
        if name == "deterministic":
            provider = DeterministicDecisionProvider()
        elif name == "jev":
            provider = JevProvider(self._config.jev, env=self._env)
        elif name == "llm":
            provider = LLMDecisionProvider(
                self._config.llm, name="llm", require_api_key=True, env=self._env
            )
        elif name == "local":
            provider = LocalDecisionProvider(self._config.llm, env=self._env)
        else:  # pragma: no cover - guarded by config validation
            raise ConfigurationError(f"Unknown decision provider {name!r}")
        self._providers[name] = provider
        self._owned.add(name)
        return provider

    def _charge(self, provider: DecisionProvider, answer: ProviderAnswer) -> None:
        if self._cost_guard is None:
            return
        if answer.input_tokens is None and answer.output_tokens is None:
            return
        input_rate: float | None
        output_rate: float | None
        if provider.name == "jev":
            input_rate = self._config.jev.input_usd_per_mtok
            output_rate = 0.0
        elif provider.name in {"llm", "local"}:
            input_rate = self._config.llm.input_usd_per_mtok
            output_rate = self._config.llm.output_usd_per_mtok
        else:
            return
        self._cost_guard.charge_model(
            provider=provider.name,
            model=answer.model or "unknown",
            input_tokens=answer.input_tokens,
            output_tokens=answer.output_tokens,
            input_usd_per_mtok=input_rate,
            output_usd_per_mtok=output_rate,
            kind="decision",
        )

    async def _ask_and_validate(
        self, provider: DecisionProvider, question: DecisionQuestion
    ) -> _ValidatedAnswer:
        answer = await provider.ask(question)
        self._charge(provider, answer)
        return validate_answer(question, answer)

    def _record(
        self,
        *,
        result: DecisionResult,
        question: DecisionQuestion,
        provider_requested: str,
        success: bool = True,
        error: str | None = None,
    ) -> None:
        subject = str(question.metadata.get("subject", question.id))
        self._telemetry.record(
            make_record(
                run_id=self._run_id,
                decision_id=result.decision_id,
                task=result.task,
                kind=result.kind,
                subject=subject,
                provider_requested=provider_requested,
                provider_used=result.provider,
                model=result.model,
                value=result.value,
                normalized=result.normalized,
                confidence=result.confidence,
                low_confidence=result.low_confidence,
                fallback_used=result.fallback_used,
                fallback_reason=result.fallback_reason,
                requires_escalation=result.requires_escalation,
                denied=result.denied,
                skipped=result.skipped,
                success=success,
                error=error,
                latency_ms=result.latency_ms,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
            )
        )

    def _emit_event(
        self,
        kind: EventKind,
        *,
        status: EventStatus | None = None,
        latency_ms: float | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        if self._tracer is not None:
            self._tracer.emit(kind, status=status, latency_ms=latency_ms, data=data)

    def _result_from_bundle(
        self,
        *,
        decision_id: str,
        question: DecisionQuestion,
        bundle: _ValidatedAnswer,
        provider: str,
        fallback_used: bool = False,
        fallback_reason: str | None = None,
        low_confidence: bool = False,
        requires_escalation: bool = False,
        denied: bool = False,
        adopt_value: bool = True,
    ) -> DecisionResult:
        answer = bundle.answer
        return DecisionResult(
            decision_id=decision_id,
            task=question.task,
            kind=question.kind,
            value=bundle.value if adopt_value else None,
            normalized=bundle.normalized if adopt_value else None,
            confidence=bundle.confidence,
            probabilities=bundle.probabilities,
            provider=provider,
            model=answer.model,
            fallback_used=fallback_used,
            fallback_reason=fallback_reason,
            low_confidence=low_confidence,
            requires_escalation=requires_escalation,
            denied=denied,
            rationale=answer.rationale,
            input_tokens=answer.input_tokens,
            output_tokens=answer.output_tokens,
        )

    def _record_failure(
        self,
        *,
        decision_id: str,
        question: DecisionQuestion,
        provider_requested: str,
        provider_used: str,
        error: str,
        latency_ms: float,
    ) -> None:
        subject = str(question.metadata.get("subject", question.id))
        self._telemetry.record(
            make_record(
                run_id=self._run_id,
                decision_id=decision_id,
                task=question.task,
                kind=question.kind,
                subject=subject,
                provider_requested=provider_requested,
                provider_used=provider_used,
                success=False,
                error=error,
                latency_ms=round(latency_ms, 3),
            )
        )

    def _finalize(
        self,
        *,
        result: DecisionResult,
        question: DecisionQuestion,
        provider_requested: str,
        started: float,
        success: bool = True,
        error: str | None = None,
    ) -> DecisionResult:
        latency = round((time.perf_counter() - started) * 1000, 3)
        result.latency_ms = latency
        self._record(
            result=result,
            question=question,
            provider_requested=provider_requested,
            success=success,
            error=error,
        )
        status = EventStatus.OK
        if not success:
            status = EventStatus.ERROR
        elif result.denied:
            status = EventStatus.BLOCKED
        elif result.requires_escalation:
            status = EventStatus.PENDING
        self._emit_event(
            EventKind.DECISION_COMPLETED,
            status=status,
            latency_ms=latency,
            data={
                "decision_id": result.decision_id,
                "task": result.task.value,
                "provider_requested": provider_requested,
                "provider_used": result.provider,
                "model": result.model,
                "value": result.value,
                "confidence": result.confidence,
                "low_confidence": result.low_confidence,
                "fallback_used": result.fallback_used,
                "requires_escalation": result.requires_escalation,
                "denied": result.denied,
                "success": success,
                "error": error,
            },
        )
        if result.fallback_used:
            self._emit_event(
                EventKind.DECISION_FALLBACK,
                data={
                    "decision_id": result.decision_id,
                    "task": result.task.value,
                    "from": provider_requested,
                    "to": result.provider,
                    "reason": result.fallback_reason,
                },
            )
        if result.requires_escalation or result.denied:
            self._emit_event(
                EventKind.DECISION_POLICY,
                status=EventStatus.BLOCKED if result.denied else EventStatus.PENDING,
                data={
                    "decision_id": result.decision_id,
                    "task": result.task.value,
                    "action": "deny" if result.denied else "escalate",
                    "reason": result.fallback_reason or "low confidence",
                },
            )
        return result

    def _skipped(self, task: DecisionTask, kind: PrimitiveKind) -> DecisionResult:
        return DecisionResult(
            decision_id=new_decision_id(),
            task=task,
            kind=kind,
            provider="disabled",
            skipped=True,
        )

    async def _decide(self, question: DecisionQuestion) -> DecisionResult:
        started = time.perf_counter()
        if not self._active(question.task):
            return self._skipped(question.task, question.kind)

        decision_id = new_decision_id()
        cfg = self._config
        requested = cfg.provider
        self._emit_event(
            EventKind.DECISION_REQUESTED,
            data={
                "decision_id": decision_id,
                "task": question.task.value,
                "kind": question.kind.value,
                "provider": requested,
            },
        )

        primary_bundle: _ValidatedAnswer | None = None
        primary_exc: BaseException | None = None
        try:
            primary = self._get_provider(requested)
            primary_bundle = await self._ask_and_validate(primary, question)
        except _FALLBACK_SUPPRESS_CLASSES as exc:
            primary_exc = exc

        if primary_bundle is None:
            if primary_exc is None:  # pragma: no cover - defensive
                primary_exc = DecisionError("Decision provider returned no answer")
            primary_reason = _safe_reason(primary_exc)
            fallback_name = cfg.fallback_provider
            if fallback_name is None:
                latency = round((time.perf_counter() - started) * 1000, 3)
                self._record_failure(
                    decision_id=decision_id,
                    question=question,
                    provider_requested=requested,
                    provider_used="none",
                    error=primary_reason,
                    latency_ms=latency,
                )
                self._emit_event(
                    EventKind.DECISION_COMPLETED,
                    status=EventStatus.ERROR,
                    latency_ms=latency,
                    data={
                        "decision_id": decision_id,
                        "task": question.task.value,
                        "error": primary_reason,
                    },
                )
                raise primary_exc
            try:
                fallback = self._get_provider(fallback_name)
                fallback_bundle = await self._ask_and_validate(fallback, question)
            except _FALLBACK_SUPPRESS_CLASSES as fallback_exc:
                latency = round((time.perf_counter() - started) * 1000, 3)
                fallback_reason = _safe_reason(fallback_exc)
                self._record_failure(
                    decision_id=decision_id,
                    question=question,
                    provider_requested=requested,
                    provider_used=fallback_name,
                    error=f"{primary_reason}; fallback failed: {fallback_reason}",
                    latency_ms=latency,
                )
                self._emit_event(
                    EventKind.DECISION_COMPLETED,
                    status=EventStatus.ERROR,
                    latency_ms=latency,
                    data={
                        "decision_id": decision_id,
                        "task": question.task.value,
                        "provider_requested": requested,
                        "provider_used": fallback_name,
                        "error": fallback_reason,
                    },
                )
                raise DecisionError(
                    "All decision providers failed",
                    primary=requested,
                    primary_error=primary_reason,
                    fallback=fallback_name,
                    fallback_error=fallback_reason,
                ) from fallback_exc
            result = self._result_from_bundle(
                decision_id=decision_id,
                question=question,
                bundle=fallback_bundle,
                provider=fallback_name,
                fallback_used=True,
                fallback_reason=primary_reason,
                low_confidence=False,
            )
            return self._finalize(
                result=result, question=question, provider_requested=requested, started=started
            )

        low_confidence = (
            primary_bundle.confidence is not None
            and question.kind in {PrimitiveKind.CHOICE, PrimitiveKind.SCORE}
            and primary_bundle.confidence < cfg.min_confidence
        )
        if not low_confidence:
            result = self._result_from_bundle(
                decision_id=decision_id,
                question=question,
                bundle=primary_bundle,
                provider=requested,
            )
            return self._finalize(
                result=result, question=question, provider_requested=requested, started=started
            )

        action = cfg.on_low_confidence
        low_conf_reason = (
            f"low confidence {primary_bundle.confidence:.3f} "
            f"< min_confidence {cfg.min_confidence:.3f}"
        )
        if action == "fallback":
            fallback_name = cfg.fallback_provider
            if fallback_name is not None:
                try:
                    fallback = self._get_provider(fallback_name)
                    fallback_bundle = await self._ask_and_validate(fallback, question)
                except _FALLBACK_SUPPRESS_CLASSES as fallback_exc:
                    reason = (
                        f"{low_conf_reason}; fallback {fallback_name} failed: "
                        f"{_safe_reason(fallback_exc)}"
                    )
                    result = self._result_from_bundle(
                        decision_id=decision_id,
                        question=question,
                        bundle=primary_bundle,
                        provider=requested,
                        fallback_reason=reason,
                        low_confidence=True,
                        requires_escalation=True,
                        adopt_value=False,
                    )
                    return self._finalize(
                        result=result,
                        question=question,
                        provider_requested=requested,
                        started=started,
                    )
                result = self._result_from_bundle(
                    decision_id=decision_id,
                    question=question,
                    bundle=fallback_bundle,
                    provider=fallback_name,
                    fallback_used=True,
                    fallback_reason=low_conf_reason,
                    low_confidence=True,
                )
                return self._finalize(
                    result=result, question=question, provider_requested=requested, started=started
                )
            result = self._result_from_bundle(
                decision_id=decision_id,
                question=question,
                bundle=primary_bundle,
                provider=requested,
                fallback_reason=f"{low_conf_reason}; no fallback provider configured",
                low_confidence=True,
                requires_escalation=True,
                adopt_value=False,
            )
            return self._finalize(
                result=result, question=question, provider_requested=requested, started=started
            )

        if action == "deny":
            result = self._result_from_bundle(
                decision_id=decision_id,
                question=question,
                bundle=primary_bundle,
                provider=requested,
                fallback_reason=low_conf_reason,
                low_confidence=True,
                denied=True,
                adopt_value=False,
            )
            return self._finalize(
                result=result, question=question, provider_requested=requested, started=started
            )

        # action == "escalate"
        result = self._result_from_bundle(
            decision_id=decision_id,
            question=question,
            bundle=primary_bundle,
            provider=requested,
            fallback_reason=low_conf_reason,
            low_confidence=True,
            requires_escalation=True,
            adopt_value=False,
        )
        return self._finalize(
            result=result, question=question, provider_requested=requested, started=started
        )

    # -- task-level helpers ---------------------------------------------------------

    async def route_model(
        self,
        goal: str,
        *,
        models: dict[str, ModelSettings],
        default_model: str,
        requires_tool_calling: bool = True,
    ) -> DecisionResult:
        eligible = [
            name
            for name, settings in models.items()
            if not requires_tool_calling or settings.capabilities.tool_calling
        ]
        if not eligible:
            raise ConfigurationError("No configured model supports tool calling")
        effective_default = default_model if default_model in eligible else eligible[0]
        if not self._active(DecisionTask.MODEL_ROUTING):
            return DecisionResult(
                decision_id=new_decision_id(),
                task=DecisionTask.MODEL_ROUTING,
                kind=PrimitiveKind.CHOICE,
                value=effective_default,
                provider="disabled",
                skipped=True,
            )
        if len(eligible) == 1:
            # A choice primitive needs at least two options; with a single
            # eligible model there is nothing to ask a provider.
            return DecisionResult(
                decision_id=new_decision_id(),
                task=DecisionTask.MODEL_ROUTING,
                kind=PrimitiveKind.CHOICE,
                value=eligible[0],
                confidence=1.0,
                provider="single_option",
                rationale="Only one eligible model is configured.",
            )
        question = model_routing_question(
            goal, models, effective_default, requires_tool_calling=requires_tool_calling
        )
        return await self._decide(question)

    async def select_tool(self, goal: str, tools: list[ToolBrief]) -> DecisionResult | None:
        if not tools or not self._active(DecisionTask.TOOL_SELECTION):
            return None
        unique: dict[str, ToolBrief] = {}
        for tool in tools:
            unique.setdefault(tool.name, tool)
        if len(unique) == 1:
            # A choice primitive needs at least two options; with a single
            # available tool there is nothing to ask a provider.
            only_name = next(iter(unique))
            return DecisionResult(
                decision_id=new_decision_id(),
                task=DecisionTask.TOOL_SELECTION,
                kind=PrimitiveKind.CHOICE,
                value=only_name,
                confidence=1.0,
                provider="single_option",
                rationale="Only one tool is available.",
            )
        return await self._decide(tool_selection_question(goal, list(unique.values())))

    async def assess_tool_risk(
        self,
        *,
        tool_id: str,
        tool_name: str,
        description: str,
        arguments: dict[str, Any],
        server_trusted: bool,
        read_only: bool,
        destructive: bool,
    ) -> DecisionResult | None:
        if not self._active(DecisionTask.RISK_ASSESSMENT):
            return None
        question = risk_assessment_question(
            tool_id=tool_id,
            tool_name=tool_name,
            description=description,
            arguments=arguments,
            server_trusted=server_trusted,
            read_only=read_only,
            destructive=destructive,
        )
        return await self._decide(question)

    async def evaluate_result(
        self, goal: str, answer: str, *, error: str | None = None
    ) -> DecisionResult | None:
        if not self._active(DecisionTask.RESULT_EVALUATION):
            return None
        return await self._decide(result_evaluation_question(goal, answer, error=error))

    async def decide_recovery(
        self,
        *,
        tool_id: str,
        error_kind: str,
        error_message: str,
        attempt: int,
        max_attempts: int,
        retryable: bool,
    ) -> DecisionResult | None:
        if not self._active(DecisionTask.RECOVERY):
            return None
        question = recovery_question(
            tool_id=tool_id,
            error_kind=error_kind,
            error_message=error_message,
            attempt=attempt,
            max_attempts=max_attempts,
            retryable=retryable,
        )
        return await self._decide(question)

    async def control_loop(
        self,
        *,
        tool_id: str,
        arguments: dict[str, Any],
        repeat_count: int,
        limit: int,
    ) -> DecisionResult | None:
        if not self._active(DecisionTask.LOOP_CONTROL):
            return None
        question = loop_control_question(
            tool_id=tool_id, arguments=arguments, repeat_count=repeat_count, limit=limit
        )
        return await self._decide(question)

    async def aclose(self) -> None:
        for name in list(self._owned):
            provider = self._providers.pop(name, None)
            if provider is not None:
                await provider.aclose()
        self._owned.clear()
        return None

    async def __aenter__(self) -> DecisionEngine:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    def __repr__(self) -> str:
        return f"DecisionEngine(provider={self._config.provider!r}, enabled={self._config.enabled})"


__all__ = ["DecisionEngine", "ReActMCPError", "validate_answer"]
