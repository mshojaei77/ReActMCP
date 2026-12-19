"""Decision layer tests: primitives, engine policies, providers and telemetry."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from reactmcp.core.budget import CostGuard
from reactmcp.core.config import (
    DecisionsConfig,
    DecisionTaskFlags,
    JevConfig,
    LLMDecisionConfig,
    ModelProvider,
    ModelSettings,
)
from reactmcp.core.errors import (
    ConfigurationError,
    DecisionError,
    DecisionProviderUnavailableError,
    DecisionTimeoutError,
    InvalidDecisionError,
)
from reactmcp.core.events import EventKind
from reactmcp.decisions.engine import DecisionEngine, validate_answer
from reactmcp.decisions.models import (
    DecisionQuestion,
    DecisionTask,
    PrimitiveKind,
    ProviderAnswer,
    ToolBrief,
)
from reactmcp.decisions.providers.base import DecisionProvider
from reactmcp.decisions.providers.deterministic import (
    DeterministicDecisionProvider,
    result_confidence,
)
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
from reactmcp.decisions.telemetry import (
    DecisionTelemetry,
    DecisionTelemetryRecord,
    make_record,
    read_decision_records,
)
from reactmcp.evaluation.decisions import agreement_rate, summarize_decisions
from reactmcp.observability.tracer import JsonlTraceSink, MemorySink, Tracer, read_trace


class FakeProvider(DecisionProvider):
    def __init__(
        self,
        name: str,
        handler: Callable[[DecisionQuestion], Awaitable[ProviderAnswer]],
    ) -> None:
        self.name = name
        self._handler = handler
        self.calls: list[DecisionQuestion] = []
        self.closed = False

    async def ask(self, question: DecisionQuestion) -> ProviderAnswer:
        self.calls.append(question)
        return await self._handler(question)

    async def aclose(self) -> None:
        self.closed = True


class FailingProvider(DecisionProvider):
    def __init__(self, name: str, error: Exception) -> None:
        self.name = name
        self.error = error
        self.calls = 0

    async def ask(self, question: DecisionQuestion) -> ProviderAnswer:
        self.calls += 1
        raise self.error


async def _constant(answer: ProviderAnswer) -> ProviderAnswer:
    return answer


def _choice_question(
    options: dict[str, str | None] | None = None,
    *,
    task: DecisionTask = DecisionTask.TOOL_SELECTION,
    metadata: dict[str, Any] | None = None,
) -> DecisionQuestion:
    return DecisionQuestion(
        id="decision",
        task=task,
        kind=PrimitiveKind.CHOICE,
        instructions="Pick one",
        state="state",
        options=options if options is not None else {"a": "first", "b": "second"},
        metadata=metadata or {},
    )


def _score_question(scale: list[str] | None = None) -> DecisionQuestion:
    return DecisionQuestion(
        id="decision",
        task=DecisionTask.RISK_ASSESSMENT,
        kind=PrimitiveKind.SCORE,
        instructions="Rate it",
        state={"x": 1},
        scale=scale or ["low", "medium", "high"],
    )


def _noul_question(*, criteria: dict[str, str] | None = None) -> DecisionQuestion:
    return DecisionQuestion(
        id="decision",
        task=DecisionTask.RESULT_EVALUATION,
        kind=PrimitiveKind.NOUL,
        instructions="Is the claim true?",
        state="The sky is blue",
        noul_criteria=criteria,
    )


def _models() -> dict[str, ModelSettings]:
    return {
        "a": ModelSettings(
            provider=ModelProvider.OPENAI,
            model="model-a",
            input_usd_per_mtok=0.5,
            output_usd_per_mtok=1.0,
        ),
        "b": ModelSettings(
            provider=ModelProvider.OPENAI,
            model="model-b",
            input_usd_per_mtok=0.1,
            output_usd_per_mtok=0.2,
        ),
    }


def _record(
    task: DecisionTask,
    kind: PrimitiveKind,
    value: str | float | None,
    *,
    decision_id: str = "dec_1",
    provider_used: str = "deterministic",
    skipped: bool = False,
    confidence: float | None = 0.9,
    fallback_used: bool = False,
    requires_escalation: bool = False,
    denied: bool = False,
    success: bool = True,
    latency_ms: float = 1.0,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    low_confidence: bool = False,
) -> DecisionTelemetryRecord:
    return make_record(
        run_id="run_1",
        decision_id=decision_id,
        task=task,
        kind=kind,
        subject="subject",
        provider_requested="deterministic",
        provider_used=provider_used,
        value=value,
        confidence=confidence,
        skipped=skipped,
        fallback_used=fallback_used,
        requires_escalation=requires_escalation,
        denied=denied,
        success=success,
        latency_ms=latency_ms,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        low_confidence=low_confidence,
    )


# ---------------------------------------------------------------------------
# Primitives and validation
# ---------------------------------------------------------------------------


class TestQuestionValidation:
    def test_choice_requires_two_options(self) -> None:
        with pytest.raises(ValidationError):
            _choice_question({"only": "one"})
        with pytest.raises(ValidationError):
            _choice_question({})
        assert len(_choice_question({"a": None, "b": None}).options or {}) == 2

    def test_score_scale_bounds(self) -> None:
        assert _score_question(["low", "high"]).scale == ["low", "high"]
        with pytest.raises(ValidationError):
            _score_question(["only"])
        with pytest.raises(ValidationError):
            _score_question([f"l{i}" for i in range(11)])
        with pytest.raises(ValidationError):
            _score_question(["ok", "  "])

    def test_kind_criteria_must_match(self) -> None:
        with pytest.raises(ValidationError):
            DecisionQuestion(
                task=DecisionTask.TOOL_SELECTION,
                kind=PrimitiveKind.CHOICE,
                instructions="x",
                state="s",
                options={"a": None, "b": None},
                scale=["bad", "nope"],
            )
        with pytest.raises(ValidationError):
            DecisionQuestion(
                task=DecisionTask.RISK_ASSESSMENT,
                kind=PrimitiveKind.SCORE,
                instructions="x",
                state="s",
                scale=["low", "high"],
                options={"a": None, "b": None},
            )
        with pytest.raises(ValidationError):
            DecisionQuestion(
                task=DecisionTask.RESULT_EVALUATION,
                kind=PrimitiveKind.NOUL,
                instructions="x",
                state="s",
                options={"a": None, "b": None},
            )


class TestAnswerValidation:
    def test_choice_answer_and_confidence_derivation(self) -> None:
        question = _choice_question()
        validated = validate_answer(
            question,
            ProviderAnswer(
                kind=PrimitiveKind.CHOICE,
                choice="a",
                probabilities={"a": 0.7, "b": 0.3},
            ),
        )
        assert validated.value == "a"
        assert validated.confidence == 0.7
        assert validated.normalized is None

        explicit = validate_answer(
            question,
            ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="b", confidence=0.6),
        )
        assert explicit.confidence == 0.6

    @pytest.mark.parametrize(
        "answer",
        [
            ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="c"),
            ProviderAnswer(kind=PrimitiveKind.CHOICE, choice=None),
            ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="a", probabilities={"c": 0.5}),
            ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="a", probabilities={"a": 1.5}),
            ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="a", confidence=1.5),
            ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="a", confidence=-0.1),
            ProviderAnswer(kind=PrimitiveKind.SCORE, score=1.0),
        ],
    )
    def test_invalid_choice_answers(self, answer: ProviderAnswer) -> None:
        with pytest.raises(InvalidDecisionError):
            validate_answer(_choice_question(), answer)

    def test_score_answer_normalization_and_clamp(self) -> None:
        question = _score_question(["low", "medium", "high"])
        validated = validate_answer(
            question,
            ProviderAnswer(kind=PrimitiveKind.SCORE, score=2.0, probabilities={"2": 1.0}),
        )
        assert validated.value == 2.0
        assert validated.normalized == 1.0
        assert validated.confidence == 1.0

        clamped = validate_answer(
            question,
            ProviderAnswer(kind=PrimitiveKind.SCORE, score=-1e-7, confidence=0.5),
        )
        assert clamped.value == 0.0
        assert clamped.normalized == 0.0

        upper = validate_answer(
            question,
            ProviderAnswer(kind=PrimitiveKind.SCORE, score=2.0000001, confidence=0.5),
        )
        assert upper.value == 2.0

        middle = validate_answer(
            question,
            ProviderAnswer(kind=PrimitiveKind.SCORE, score=1.0, confidence=0.5),
        )
        assert middle.normalized == 0.5

    @pytest.mark.parametrize(
        "answer",
        [
            ProviderAnswer(kind=PrimitiveKind.SCORE, score=None),
            ProviderAnswer(kind=PrimitiveKind.SCORE, score=float("nan")),
            ProviderAnswer(kind=PrimitiveKind.SCORE, score=3.0),
            ProviderAnswer(kind=PrimitiveKind.SCORE, score=-0.01),
            ProviderAnswer(kind=PrimitiveKind.SCORE, score=1.0, probabilities={"9": 1.0}),
            ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="a"),
        ],
    )
    def test_invalid_score_answers(self, answer: ProviderAnswer) -> None:
        with pytest.raises(InvalidDecisionError):
            validate_answer(_score_question(), answer)

    def test_noul_answer_validation(self) -> None:
        validated = validate_answer(
            _noul_question(), ProviderAnswer(kind=PrimitiveKind.NOUL, noul=0.73, confidence=0.2)
        )
        assert validated.value == 0.73
        assert validated.normalized == 0.73
        assert validated.confidence == 0.2
        for bad in (
            ProviderAnswer(kind=PrimitiveKind.NOUL, noul=1.1),
            ProviderAnswer(kind=PrimitiveKind.NOUL, noul=-0.01),
            ProviderAnswer(kind=PrimitiveKind.NOUL, noul=None),
            ProviderAnswer(kind=PrimitiveKind.NOUL, noul=float("inf")),
            ProviderAnswer(kind=PrimitiveKind.NOUL, noul=0.5, confidence=2.0),
        ):
            with pytest.raises(InvalidDecisionError):
                validate_answer(_noul_question(), bad)


# ---------------------------------------------------------------------------
# Deterministic provider
# ---------------------------------------------------------------------------


class TestDeterministicProvider:
    async def test_model_routing_prefers_default_then_cheapest(self) -> None:
        provider = DeterministicDecisionProvider()
        models = _models()
        question = model_routing_question("Do a routine thing", models, "a")
        answer = await provider.ask(question)
        assert answer.choice == "a"
        assert answer.confidence == 0.9

        # Default ineligible for tool calling, so the cheapest eligible model wins.
        routed_models = {
            "d": ModelSettings(
                provider=ModelProvider.OPENAI,
                model="no-tools",
                capabilities={"tool_calling": False},  # type: ignore[arg-type]
                input_usd_per_mtok=0.01,
            ),
            "a": models["a"],
            "b": models["b"],
        }
        question = model_routing_question(
            "Use tools", routed_models, "d", requires_tool_calling=True
        )
        answer = await provider.ask(question)
        assert answer.choice == "b"
        assert answer.confidence == 0.65
        assert "d" not in (question.options or {})

    async def test_tool_selection_keyword_overlap_and_no_overlap(self) -> None:
        provider = DeterministicDecisionProvider()
        tools = [
            ToolBrief(name="search_web", description="Search the web for pages", server="exa"),
            ToolBrief(
                name="scrape_url",
                description="Scrape one webpage into markdown pricing details",
                server="firecrawl",
            ),
        ]
        answer = await provider.ask(
            tool_selection_question("scrape pricing details from webpage", tools)
        )
        assert answer.choice == "scrape_url"
        assert answer.confidence is not None and answer.confidence > 0.55

        vague = await provider.ask(
            tool_selection_question(
                "zzz qqq",
                [
                    ToolBrief(name="alpha_tool", description="handles lorem", server="s"),
                    ToolBrief(name="beta_tool", description="handles ipsum", server="s"),
                ],
            )
        )
        assert vague.choice == "alpha_tool"
        assert vague.confidence == 0.35

    @pytest.mark.parametrize(
        ("read_only", "destructive", "trusted", "expected_score", "expected_conf"),
        [
            (False, True, True, 3.0, 0.9),
            (True, False, False, 0.0, 0.9),
            (False, False, False, 2.0, 0.8),
            (False, False, True, 1.0, 0.75),
        ],
    )
    async def test_risk_assessment_rules(
        self,
        read_only: bool,
        destructive: bool,
        trusted: bool,
        expected_score: float,
        expected_conf: float,
    ) -> None:
        question = risk_assessment_question(
            tool_id="srv.tool",
            tool_name="tool",
            description="desc",
            arguments={"k": "v"},
            server_trusted=trusted,
            read_only=read_only,
            destructive=destructive,
        )
        answer = await DeterministicDecisionProvider().ask(question)
        assert answer.score == expected_score
        assert answer.confidence == expected_conf
        assert answer.legend == {str(i): level for i, level in enumerate(question.scale or [])}

    @pytest.mark.parametrize(
        ("answer_text", "error", "expected_score", "expected_conf"),
        [
            ("anything", "boom", 0.0, 0.9),
            ("", None, 0.0, 0.9),
            ("short", None, 1.0, 0.55),
            (
                "This is a detailed and substantive answer that covers the requested topic well.",
                None,
                2.0,
                0.8,
            ),
        ],
    )
    async def test_result_evaluation_rules(
        self,
        answer_text: str,
        error: str | None,
        expected_score: float,
        expected_conf: float,
    ) -> None:
        question = result_evaluation_question("the goal", answer_text, error=error)
        answer = await DeterministicDecisionProvider().ask(question)
        assert answer.score == expected_score
        assert answer.confidence == expected_conf

    async def test_recovery_and_loop_control(self) -> None:
        provider = DeterministicDecisionProvider()
        retry = await provider.ask(
            recovery_question(
                tool_id="srv.t",
                error_kind="MCPConnectionError",
                error_message="down",
                attempt=1,
                max_attempts=3,
                retryable=True,
            )
        )
        assert retry.choice == "retry" and retry.confidence == 0.85

        exhausted = await provider.ask(
            recovery_question(
                tool_id="srv.t",
                error_kind="MCPConnectionError",
                error_message="down",
                attempt=3,
                max_attempts=3,
                retryable=True,
            )
        )
        assert exhausted.choice == "stop" and exhausted.confidence == 0.9

        not_retryable = await provider.ask(
            recovery_question(
                tool_id="srv.t",
                error_kind="MCPToolError",
                error_message="bad",
                attempt=1,
                max_attempts=3,
                retryable=False,
            )
        )
        assert not_retryable.choice == "stop"

        proceeding = await provider.ask(
            loop_control_question(tool_id="srv.t", arguments={"x": 1}, repeat_count=1, limit=2)
        )
        assert proceeding.choice == "continue" and proceeding.confidence == 0.9
        stopping = await provider.ask(
            loop_control_question(tool_id="srv.t", arguments={"x": 1}, repeat_count=2, limit=2)
        )
        assert stopping.choice == "stop"

    async def test_noul_and_result_confidence(self) -> None:
        provider = DeterministicDecisionProvider()
        answer = await provider.ask(
            DecisionQuestion(
                id="decision",
                task=DecisionTask.RESULT_EVALUATION,
                kind=PrimitiveKind.NOUL,
                instructions="Estimate",
                state="s",
                metadata={"probability": 0.73},
            )
        )
        assert answer.noul == 0.73
        assert answer.confidence is None
        defaulted = await provider.ask(_noul_question())
        assert defaulted.noul == 0.5
        clamped = await provider.ask(
            DecisionQuestion(
                id="decision",
                task=DecisionTask.RESULT_EVALUATION,
                kind=PrimitiveKind.NOUL,
                instructions="Estimate",
                state="s",
                metadata={"probability": "invalid"},
            )
        )
        assert clamped.noul == 0.5

        from reactmcp.decisions.models import DecisionResult

        no_confidence = DecisionResult(
            decision_id="dec",
            task=DecisionTask.RISK_ASSESSMENT,
            kind=PrimitiveKind.SCORE,
            provider="deterministic",
        )
        assert result_confidence(no_confidence) == 0.0
        with_confidence = no_confidence.model_copy(update={"confidence": 0.8})
        assert result_confidence(with_confidence) == 0.8


# ---------------------------------------------------------------------------
# Engine policies
# ---------------------------------------------------------------------------


class TestDecisionEngine:
    async def test_disabled_engine_and_disabled_task(self) -> None:
        disabled = DecisionEngine(DecisionsConfig(enabled=False))
        result = await disabled.route_model("goal", models=_models(), default_model="a")
        assert result.skipped is True
        assert result.value == "a"
        assert result.provider == "disabled"
        assert await disabled.evaluate_result("goal", "answer") is None
        assert (
            await disabled.decide_recovery(
                tool_id="t",
                error_kind="e",
                error_message="m",
                attempt=1,
                max_attempts=2,
                retryable=True,
            )
            is None
        )
        assert (
            await disabled.control_loop(tool_id="t", arguments={}, repeat_count=1, limit=2) is None
        )

        tasks = DecisionTaskFlags(model_routing=True, result_evaluation=False)
        partial = DecisionEngine(DecisionsConfig(enabled=True, tasks=tasks))
        assert await partial.evaluate_result("goal", "answer") is None
        routed = await partial.route_model("goal", models=_models(), default_model="b")
        assert routed.value in {"a", "b"}
        assert routed.skipped is False

    async def test_route_model_without_tool_capable_model_errors(self) -> None:
        models = {
            "a": ModelSettings(
                provider=ModelProvider.OPENAI,
                model="no-tools",
                capabilities={"tool_calling": False},  # type: ignore[arg-type]
            )
        }
        engine = DecisionEngine(DecisionsConfig(provider="deterministic"))
        with pytest.raises(ConfigurationError, match="tool calling"):
            await engine.route_model("goal", models=models, default_model="a")

    async def test_deterministic_routing_and_tool_selection_inactive(self) -> None:
        engine = DecisionEngine(DecisionsConfig(provider="deterministic"))
        result = await engine.route_model("simple goal", models=_models(), default_model="a")
        assert result.provider == "deterministic"
        assert result.value == "a"
        assert result.skipped is False
        # tool_selection defaults to disabled
        assert await engine.select_tool("goal", [ToolBrief(name="t", description="d")]) is None

    async def test_single_eligible_model_short_circuits_without_provider_call(self) -> None:
        # No TYPESAFE_API_KEY is provided: a single eligible model must not call Jev.
        engine = DecisionEngine(DecisionsConfig(provider="jev", fallback_provider=None), env={})
        models = {
            "only": ModelSettings(provider=ModelProvider.OPENAI, model="m"),
            "no-tools": ModelSettings(
                provider=ModelProvider.OPENAI,
                model="x",
                capabilities={"tool_calling": False},  # type: ignore[arg-type]
            ),
        }
        result = await engine.route_model("goal", models=models, default_model="no-tools")
        assert result.provider == "single_option"
        assert result.value == "only"
        assert result.confidence == 1.0
        assert result.skipped is False

    async def test_single_tool_selection_short_circuits_without_provider_call(self) -> None:
        engine = DecisionEngine(
            DecisionsConfig(
                provider="jev",
                fallback_provider=None,
                tasks=DecisionTaskFlags(tool_selection=True),
            ),
            env={},
        )
        brief = ToolBrief(name="only_tool", description="does things", server="srv")
        single = await engine.select_tool("goal", [brief])
        assert single is not None
        assert single.provider == "single_option"
        assert single.value == "only_tool"
        assert single.confidence == 1.0
        duplicate = await engine.select_tool("goal", [brief, brief])
        assert duplicate is not None
        assert duplicate.value == "only_tool"
        assert await engine.select_tool("goal", []) is None

    async def test_provider_error_uses_fallback_provider(self) -> None:
        primary = FailingProvider("jev", DecisionProviderUnavailableError("down"))
        fallback = FakeProvider(
            "deterministic",
            lambda q: _constant(
                ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="a", confidence=0.9)
            ),
        )
        telemetry = DecisionTelemetry(run_id="run_x")
        engine = DecisionEngine(
            DecisionsConfig(provider="jev", fallback_provider="deterministic"),
            telemetry=telemetry,
            providers={"jev": primary, "deterministic": fallback},
        )
        result = await engine.route_model("goal", models=_models(), default_model="a")
        assert result.provider == "deterministic"
        assert result.value == "a"
        assert result.fallback_used is True
        assert (
            result.fallback_reason and "DecisionProviderUnavailableError" in result.fallback_reason
        )
        assert primary.calls == 1
        assert len(fallback.calls) == 1
        records = telemetry.records
        assert len(records) == 1
        assert records[0].provider_used == "deterministic"
        assert records[0].fallback_used is True

    async def test_provider_error_without_fallback_raises_and_records_failure(self) -> None:
        primary = FailingProvider("jev", DecisionProviderUnavailableError("down"))
        telemetry = DecisionTelemetry(run_id="run_x")
        engine = DecisionEngine(
            DecisionsConfig(provider="jev", fallback_provider=None),
            telemetry=telemetry,
            providers={"jev": primary},
        )
        with pytest.raises(DecisionProviderUnavailableError, match="down"):
            await engine.route_model("goal", models=_models(), default_model="a")
        records = telemetry.records
        assert len(records) == 1
        assert records[0].success is False
        assert records[0].provider_used == "none"
        assert records[0].error and "DecisionProviderUnavailableError" in records[0].error

    async def test_all_providers_failing_raises_decision_error(self) -> None:
        engine = DecisionEngine(
            DecisionsConfig(provider="jev", fallback_provider="deterministic"),
            providers={
                "jev": FailingProvider("jev", InvalidDecisionError("bad primary")),
                "deterministic": FailingProvider(
                    "deterministic", DecisionProviderUnavailableError("bad fallback")
                ),
            },
        )
        with pytest.raises(DecisionError, match="All decision providers failed"):
            await engine.route_model("goal", models=_models(), default_model="a")

    async def test_low_confidence_fallback_adopts_fallback_result(self) -> None:
        primary = FakeProvider(
            "jev",
            lambda q: _constant(
                ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="b", confidence=0.2)
            ),
        )
        engine = DecisionEngine(
            DecisionsConfig(
                provider="jev",
                fallback_provider="deterministic",
                min_confidence=0.7,
                on_low_confidence="fallback",
            ),
            providers={"jev": primary},
        )
        result = await engine.route_model("goal", models=_models(), default_model="a")
        assert result.provider == "deterministic"
        assert result.value == "a"
        assert result.fallback_used is True
        assert result.low_confidence is True
        assert result.requires_escalation is False
        assert result.denied is False
        assert result.fallback_reason and "low confidence" in result.fallback_reason

    async def test_low_confidence_without_fallback_escalates_unadopted(self) -> None:
        primary = FakeProvider(
            "jev",
            lambda q: _constant(
                ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="b", confidence=0.2)
            ),
        )
        engine = DecisionEngine(
            DecisionsConfig(
                provider="jev",
                fallback_provider=None,
                min_confidence=0.7,
                on_low_confidence="fallback",
            ),
            providers={"jev": primary},
        )
        result = await engine.route_model("goal", models=_models(), default_model="a")
        assert result.provider == "jev"
        assert result.value is None
        assert result.low_confidence is True
        assert result.requires_escalation is True

    async def test_low_confidence_fallback_failure_escalates_unadopted(self) -> None:
        primary = FakeProvider(
            "jev",
            lambda q: _constant(
                ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="b", confidence=0.2)
            ),
        )
        failing_fallback = FailingProvider(
            "deterministic", DecisionProviderUnavailableError("fallback down")
        )
        engine = DecisionEngine(
            DecisionsConfig(
                provider="jev",
                fallback_provider="deterministic",
                min_confidence=0.7,
                on_low_confidence="fallback",
            ),
            providers={"jev": primary, "deterministic": failing_fallback},
        )
        result = await engine.route_model("goal", models=_models(), default_model="a")
        assert result.provider == "jev"
        assert result.value is None
        assert result.requires_escalation is True
        assert result.fallback_reason and "fallback deterministic failed" in result.fallback_reason

    async def test_low_confidence_escalate_and_deny(self) -> None:
        def make_primary() -> FakeProvider:
            return FakeProvider(
                "jev",
                lambda q: _constant(
                    ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="b", confidence=0.2)
                ),
            )

        escalate_engine = DecisionEngine(
            DecisionsConfig(
                provider="jev",
                fallback_provider=None,
                min_confidence=0.7,
                on_low_confidence="escalate",
            ),
            providers={"jev": make_primary()},
        )
        escalated = await escalate_engine.route_model("goal", models=_models(), default_model="a")
        assert escalated.requires_escalation is True
        assert escalated.denied is False
        assert escalated.value is None

        deny_engine = DecisionEngine(
            DecisionsConfig(
                provider="jev",
                fallback_provider=None,
                min_confidence=0.7,
                on_low_confidence="deny",
            ),
            providers={"jev": make_primary()},
        )
        denied = await deny_engine.route_model("goal", models=_models(), default_model="a")
        assert denied.denied is True
        assert denied.requires_escalation is False
        assert denied.value is None

    async def test_confident_answer_is_adopted_without_fallback(self) -> None:
        primary = FakeProvider(
            "jev",
            lambda q: _constant(
                ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="b", confidence=0.95)
            ),
        )
        fallback = FakeProvider(
            "deterministic",
            lambda q: _constant(
                ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="a", confidence=0.9)
            ),
        )
        engine = DecisionEngine(
            DecisionsConfig(provider="jev", fallback_provider="deterministic"),
            providers={"jev": primary, "deterministic": fallback},
        )
        result = await engine.route_model("goal", models=_models(), default_model="a")
        assert result.provider == "jev"
        assert result.value == "b"
        assert result.fallback_used is False
        assert fallback.calls == []

    async def test_low_confidence_noul_is_not_downgraded(self) -> None:
        # Noul answers carry no confidence; they are adopted as probabilities.
        engine = DecisionEngine(DecisionsConfig(provider="deterministic"))
        result = await engine._decide(
            DecisionQuestion(
                id="decision",
                task=DecisionTask.RESULT_EVALUATION,
                kind=PrimitiveKind.NOUL,
                instructions="Estimate",
                state="state",
                metadata={"probability": 0.42},
            )
        )
        assert result.value == 0.42
        assert result.requires_escalation is False

    async def test_jev_usage_charged_to_cost_guard_output_free(self) -> None:
        primary = FakeProvider(
            "jev",
            lambda q: _constant(
                ProviderAnswer(
                    kind=PrimitiveKind.CHOICE,
                    choice="a",
                    confidence=0.9,
                    model="jev-1.16.0",
                    input_tokens=1_000_000,
                    output_tokens=500_000,
                )
            ),
        )
        guard = CostGuard(1.0)
        engine = DecisionEngine(
            DecisionsConfig(provider="jev", fallback_provider=None),
            cost_guard=guard,
            providers={"jev": primary},
        )
        await engine.route_model("goal", models=_models(), default_model="a")
        assert guard.spent_usd == pytest.approx(0.042)
        entries = guard.entries
        assert len(entries) == 1
        assert entries[0].kind == "decision"
        assert entries[0].name == "jev/jev-1.16.0"
        assert entries[0].priced is True

    async def test_missing_usage_is_not_charged(self) -> None:
        primary = FakeProvider(
            "jev",
            lambda q: _constant(
                ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="a", confidence=0.9)
            ),
        )
        guard = CostGuard(1.0)
        engine = DecisionEngine(
            DecisionsConfig(provider="jev", fallback_provider=None),
            cost_guard=guard,
            providers={"jev": primary},
        )
        await engine.route_model("goal", models=_models(), default_model="a")
        assert guard.spent_usd == 0.0
        assert guard.unpriced_model_calls == 0

    async def test_telemetry_file_trace_events_and_summary(self, tmp_path: Path) -> None:
        trace_path = tmp_path / "run.jsonl"
        tracer = Tracer(sinks=[JsonlTraceSink(trace_path)])
        engine = DecisionEngine(DecisionsConfig(provider="deterministic"), tracer=tracer)
        result = await engine.route_model("goal", models=_models(), default_model="a")
        await engine.evaluate_result("goal", "A sufficiently long answer for review.")
        await engine.aclose()

        decisions_path = tmp_path / "run.decisions.jsonl"
        assert decisions_path.is_file()
        records = read_decision_records(decisions_path)
        assert len(records) == 2
        assert all(record.schema_version == "1.0" for record in records)
        assert records[0].decision_id == result.decision_id
        assert {record.task for record in records} == {
            DecisionTask.MODEL_ROUTING,
            DecisionTask.RESULT_EVALUATION,
        }
        summary = engine.telemetry.summary()
        assert summary["total"] == 2
        assert summary["success_rate"] == 1.0
        assert summary["by_task"]["model_routing"]["count"] == 1

        from reactmcp.core.events import EventStatus

        tracer.finish(status=EventStatus.OK)
        tracer.close()
        events = read_trace(trace_path)
        kinds = {event.kind for event in events}
        assert EventKind.DECISION_REQUESTED in kinds
        assert EventKind.DECISION_COMPLETED in kinds

    async def test_aclose_closes_owned_providers_only(self) -> None:
        owned = JevProvider(JevConfig(api_key_env="MISSING_KEY"), env={})
        engine = DecisionEngine(DecisionsConfig(provider="jev", fallback_provider=None))
        engine._providers["jev"] = owned
        engine._owned.add("jev")
        injected = FakeProvider(
            "deterministic",
            lambda q: _constant(
                ProviderAnswer(kind=PrimitiveKind.CHOICE, choice="a", confidence=0.9)
            ),
        )
        engine._providers["deterministic"] = injected
        await engine.aclose()
        assert injected.closed is False
        assert "jev" not in engine._providers


# ---------------------------------------------------------------------------
# Jev provider (wire contract, mocked transport)
# ---------------------------------------------------------------------------


class TestJevProvider:
    def _client(self, handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    def _provider(
        self,
        client: httpx.AsyncClient,
        *,
        env: dict[str, str] | None = None,
        **overrides: Any,
    ) -> JevProvider:
        settings: dict[str, Any] = {
            "base_url": "https://api.typesafe.test",
            "model": "jev-latest",
            "api_key_env": "TYPESAFE_API_KEY",
            "max_retries": 0,
        }
        settings.update(overrides)
        config = JevConfig(**settings)
        return JevProvider(
            config,
            env={"TYPESAFE_API_KEY": "test-key"} if env is None else env,
            client=client,
        )

    async def test_choice_wire_contract_and_parsing(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            assert request.url == httpx.URL("https://api.typesafe.test/v1/systemone")
            assert request.headers["authorization"] == "Bearer test-key"
            assert request.headers["content-type"] == "application/json"
            body = json.loads(request.content)
            assert body["model"] == "jev-latest"
            assert body["state"] == "state"
            assert body["questions"] == {
                "decision": {
                    "type": "choice",
                    "instructions": "Pick one",
                    "criteria": {"a": "first", "b": "second"},
                }
            }
            return httpx.Response(
                200,
                json={
                    "model": "jev-1.16.0",
                    "answers": {
                        "decision": {
                            "choice": "a",
                            "confidence": 0.91,
                            "probabilities": {"a": 0.91, "b": 0.09},
                        }
                    },
                    "usage": {"input_tokens": 123, "output_tokens": 45},
                },
            )

        async with self._client(handler) as client:
            provider = self._provider(client)
            question = _choice_question()
            assert provider.build_payload(question)["questions"]["decision"]["type"] == "choice"
            answer = await provider.ask(question)
        assert len(captured) == 1
        assert answer.kind is PrimitiveKind.CHOICE
        assert answer.choice == "a"
        assert answer.confidence == 0.91
        assert answer.probabilities == {"a": 0.91, "b": 0.09}
        assert answer.model == "jev-1.16.0"
        assert answer.input_tokens == 123
        assert answer.output_tokens == 45

    async def test_score_and_noul_payloads_and_parsing(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            q = body["questions"]["decision"]
            if q["type"] == "score":
                assert q["criteria"] == ["low", "medium", "high"]
                return httpx.Response(
                    200,
                    json={
                        "answers": {
                            "decision": {
                                "type": "score",
                                "score": 1.5,
                                "legend": {"0": "low", "1": "medium", "2": "high"},
                                "confidence": 0.77,
                                "probabilities": {"1": 0.5, "2": 0.5},
                            }
                        },
                        "usage": None,
                    },
                )
            assert q == {
                "type": "noul",
                "instructions": "Is the claim true?",
                "criteria": {"true": "yes", "false": "no"},
            }
            return httpx.Response(
                200,
                json={"answers": {"decision": {"type": "noul", "noul": 0.63}}},
            )

        async with self._client(handler) as client:
            provider = self._provider(client)
            score = await provider.ask(_score_question())
            noul = await provider.ask(_noul_question(criteria={"true": "yes", "false": "no"}))
        assert score.score == 1.5
        assert score.legend == {"0": "low", "1": "medium", "2": "high"}
        assert score.confidence == 0.77
        assert score.input_tokens is None
        assert score.output_tokens is None
        assert score.model == "jev-latest"
        assert noul.noul == 0.63
        assert noul.input_tokens is None
        assert noul.output_tokens is None

    def test_missing_key_raises_before_request(self) -> None:
        provider = JevProvider(JevConfig(api_key_env="TYPESAFE_API_KEY"), env={})
        with pytest.raises(ConfigurationError, match="TYPESAFE_API_KEY"):
            provider._resolve_api_key()

    async def test_retries_429_then_succeeds_with_retry_after(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr("reactmcp.decisions.providers.jev.asyncio.sleep", fake_sleep)
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "2"})
            return httpx.Response(
                200,
                json={
                    "answers": {"decision": {"choice": "b", "confidence": 0.8}},
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
            )

        async with self._client(handler) as client:
            provider = self._provider(client, max_retries=1)
            answer = await provider.ask(_choice_question())
        assert calls["n"] == 2
        assert sleeps == [2.0]
        assert answer.choice == "b"

    async def test_retry_exhaustion_and_http_error_categories(self) -> None:
        async def run(status: int, *, max_retries: int = 0) -> int:
            calls = {"n": 0}

            def handler(request: httpx.Request) -> httpx.Response:
                calls["n"] += 1
                return httpx.Response(status, json={"error": "nope"})

            async with self._client(handler) as client:
                provider = self._provider(client, max_retries=max_retries)
                with pytest.raises(DecisionError):
                    await provider.ask(_choice_question())
            return calls["n"]

        assert await run(500) == 1
        assert await run(429) == 1
        assert await run(401, max_retries=2) == 1
        assert await run(403, max_retries=2) == 1
        assert await run(400, max_retries=2) == 1

        def handler_400(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, text="bad request")

        async with self._client(handler_400) as client:
            with pytest.raises(InvalidDecisionError):
                await self._provider(client).ask(_choice_question())

        def handler_503(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        async with self._client(handler_503) as client:
            with pytest.raises(DecisionProviderUnavailableError):
                await self._provider(client).ask(_choice_question())

        def handler_403(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403)

        async with self._client(handler_403) as client:
            with pytest.raises(DecisionProviderUnavailableError, match="rejected the API key"):
                await self._provider(client).ask(_choice_question())

    async def test_timeout_raises_decision_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def fake_sleep(delay: float) -> None:
            return None

        monkeypatch.setattr("reactmcp.decisions.providers.jev.asyncio.sleep", fake_sleep)

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        async with self._client(handler) as client:
            provider = self._provider(client, max_retries=1, timeout_seconds=0.01)
            with pytest.raises(DecisionTimeoutError):
                await provider.ask(_choice_question())

    async def test_malformed_responses_raise_invalid_decision(self) -> None:
        provider = JevProvider(JevConfig(), api_key="k", env={})
        choice = _choice_question()
        score = _score_question()
        noul = _noul_question()
        bad_cases: list[tuple[DecisionQuestion, object]] = [
            (choice, []),
            (choice, {}),
            (choice, {"answers": {}}),
            (choice, {"answers": {"decision": "nope"}}),
            (choice, {"answers": {"decision": {"choice": 1}}}),
            (choice, {"answers": {"decision": {"type": "score", "choice": "a"}}}),
            (score, {"answers": {"decision": {"score": True}}}),
            (score, {"answers": {"decision": {}}}),
            (noul, {"answers": {"decision": {"noul": None}}}),
        ]
        for question, data in bad_cases:
            with pytest.raises(InvalidDecisionError):
                provider.parse_response(question, data)

        answer = provider.parse_response(
            choice,
            {
                "answers": {"decision": {"choice": "a", "confidence": True}},
                "usage": {"input_tokens": True, "output_tokens": "7"},
            },
        )
        assert answer.confidence is None
        assert answer.input_tokens is None
        assert answer.output_tokens == 7

    async def test_bad_json_response_raises_invalid(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"not json", headers={"Content-Type": "text/plain"})

        async with self._client(handler) as client:
            with pytest.raises(InvalidDecisionError):
                await self._provider(client).ask(_choice_question())


# ---------------------------------------------------------------------------
# LLM / local decision providers
# ---------------------------------------------------------------------------


class TestLLMDecisionProviders:
    def _provider(
        self,
        client: httpx.AsyncClient,
        *,
        env: dict[str, str] | None = None,
        local: bool = False,
        **overrides: Any,
    ) -> LLMDecisionProvider:
        base: dict[str, Any] = {
            "base_url": "http://127.0.0.1:8000/v1" if local else "https://llm.test/v1",
            "model": "small-model",
            "api_key_env": None if local else "DECISION_KEY",
            "max_retries": 0,
        }
        base.update(overrides)
        config = LLMDecisionConfig(**base)
        if local:
            return LocalDecisionProvider(config, env=env or {}, client=client)
        return LLMDecisionProvider(
            config,
            env={"DECISION_KEY": "secret"} if env is None else env,
            client=client,
        )

    async def test_choice_request_and_fenced_json_parsing(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            assert request.url == httpx.URL("https://llm.test/v1/chat/completions")
            assert request.headers["authorization"] == "Bearer secret"
            body = json.loads(request.content)
            assert body["model"] == "small-model"
            assert body["temperature"] == 0
            assert body["response_format"] == {"type": "json_object"}
            assert body["messages"][0]["role"] == "system"
            assert "a: first" in body["messages"][1]["content"]
            return httpx.Response(
                200,
                json={
                    "model": "small-model-actual",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": (
                                    "```json\n"
                                    '{"choice": "a", "confidence": 0.8, '
                                    '"rationale": "first matches"}\n'
                                    "```"
                                ),
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = self._provider(client)
            answer = await provider.ask(_choice_question())
        assert len(captured) == 1
        assert answer.choice == "a"
        assert answer.confidence == 0.8
        assert answer.rationale == "first matches"
        assert answer.input_tokens == 10
        assert answer.output_tokens == 5
        assert answer.model == "small-model-actual"

    async def test_score_and_noul_and_embedded_json(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            question_kind = "score" if "Rubric" in request.content.decode() else "noul"
            if question_kind == "score":
                content = 'Here you go: {"score": 2, "confidence": 0.9} thanks'
            else:
                content = '{"noul": 0.25, "rationale": "unlikely"}'
            return httpx.Response(
                200,
                json={"choices": [{"message": {"role": "assistant", "content": content}}]},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = self._provider(client)
            score = await provider.ask(_score_question())
            noul = await provider.ask(_noul_question())
        assert score.score == 2.0
        assert score.legend == {"0": "low", "1": "medium", "2": "high"}
        assert score.confidence == 0.9
        assert score.input_tokens is None
        assert score.output_tokens is None
        assert noul.noul == 0.25
        assert noul.rationale == "unlikely"

    async def test_structured_outputs_can_be_disabled(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            assert "response_format" not in body
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"choice": "b"}'}}]},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = self._provider(client, structured_outputs=False)
            answer = await provider.ask(_choice_question())
        assert answer.choice == "b"

    async def test_local_provider_requires_no_key_or_auth_header(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert "authorization" not in request.headers
            assert request.url == httpx.URL("http://127.0.0.1:8000/v1/chat/completions")
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"choice": "a"}'}}]},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = self._provider(client, local=True)
            assert provider.name == "local"
            answer = await provider.ask(_choice_question())
        assert answer.choice == "a"

        no_base = LocalDecisionProvider(LLMDecisionConfig(model="m"), env={})
        with pytest.raises(ConfigurationError, match="base_url"):
            await no_base.ask(_choice_question())

    async def test_llm_missing_key_and_defaults(self) -> None:
        config = LLMDecisionConfig(model="small-model")
        provider = LLMDecisionProvider(config, env={})
        assert provider._resolve_base_url() == "https://api.openai.com/v1"
        with pytest.raises(ConfigurationError, match="OPENAI_API_KEY"):
            await provider.ask(_choice_question())

        custom = LLMDecisionProvider(LLMDecisionConfig(model="m", api_key_env="OTHER_KEY"), env={})
        with pytest.raises(ConfigurationError, match="OTHER_KEY"):
            await custom.ask(_choice_question())

    async def test_llm_retries_and_error_categories(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr("reactmcp.decisions.providers.llm.asyncio.sleep", fake_sleep)

        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(500)
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"choice": "a"}'}}]},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = self._provider(client, max_retries=1)
            answer = await provider.ask(_choice_question())
        assert calls["n"] == 2
        assert sleeps == [0.25]
        assert answer.choice == "a"

        for status in (401, 403):

            def handler_auth(request: httpx.Request, status: int = status) -> httpx.Response:
                return httpx.Response(status)

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler_auth)) as client:
                with pytest.raises(DecisionProviderUnavailableError):
                    await self._provider(client).ask(_choice_question())

        def handler_400(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, text="bad")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_400)) as client:
            with pytest.raises(InvalidDecisionError):
                await self._provider(client).ask(_choice_question())

        def handler_timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timeout", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_timeout)) as client:
            provider = self._provider(client, max_retries=1)
            with pytest.raises(DecisionTimeoutError):
                await provider.ask(_choice_question())

    async def test_llm_malformed_responses(self) -> None:
        provider = LLMDecisionProvider(
            LLMDecisionConfig(model="m", api_key_env="K"), env={"K": "v"}
        )
        choice = _choice_question()
        score = _score_question()
        noul = _noul_question()
        bad = [
            {},
            {"choices": []},
            {"choices": [{"message": {"content": 5}}]},
            {"choices": [{"message": {"content": "no json here"}}]},
            {"choices": [{"message": {"content": "[1, 2]"}}]},
            {"choices": [{"message": {"content": '{"confidence": 0.5}'}}]},
        ]
        for data in bad:
            with pytest.raises(InvalidDecisionError):
                provider.parse_response(choice, data)
        with pytest.raises(InvalidDecisionError):
            provider.parse_response(score, {"choices": [{"message": {"content": '{"x": 1}'}}]})
        with pytest.raises(InvalidDecisionError):
            provider.parse_response(
                score, {"choices": [{"message": {"content": '{"score": true}'}}]}
            )
        with pytest.raises(InvalidDecisionError):
            provider.parse_response(noul, {"choices": [{"message": {"content": '{"x": 1}'}}]})


# ---------------------------------------------------------------------------
# Telemetry summaries and agreement
# ---------------------------------------------------------------------------


def test_summarize_decisions_counts_and_rates() -> None:
    records = [
        _record(DecisionTask.MODEL_ROUTING, PrimitiveKind.CHOICE, "a"),
        _record(
            DecisionTask.MODEL_ROUTING,
            PrimitiveKind.CHOICE,
            "b",
            decision_id="dec_2",
            provider_used="jev",
            fallback_used=True,
            confidence=0.5,
            latency_ms=3.0,
            input_tokens=100,
            output_tokens=20,
        ),
        _record(
            DecisionTask.RISK_ASSESSMENT,
            PrimitiveKind.SCORE,
            2.0,
            decision_id="dec_3",
            requires_escalation=True,
            success=False,
            confidence=None,
            latency_ms=0.0,
        ),
        _record(
            DecisionTask.TOOL_SELECTION,
            PrimitiveKind.CHOICE,
            None,
            decision_id="dec_4",
            skipped=True,
            confidence=None,
        ),
    ]
    summary = summarize_decisions(records)
    assert summary["total"] == 3
    assert summary["skipped"] == 1
    assert summary["success_rate"] == 0.6667
    assert summary["fallback_rate"] == 0.3333
    assert summary["escalation_rate"] == 0.3333
    assert summary["denial_rate"] == 0.0
    assert summary["avg_confidence"] == 0.7
    assert summary["avg_latency_ms"] == 2.0
    assert summary["input_tokens"] == 100
    assert summary["output_tokens"] == 20
    assert summary["token_reported_decisions"] == 1
    assert summary["by_provider"] == {"deterministic": 2, "jev": 1}
    assert summary["by_task"]["model_routing"]["count"] == 2
    assert summary["by_task"]["model_routing"]["fallbacks"] == 1
    assert summary["by_task"]["model_routing"]["avg_confidence"] == 0.7
    assert summary["by_task"]["risk_assessment"]["errors"] == 1
    assert "tool_selection" not in summary["by_task"]

    empty = summarize_decisions([])
    assert empty["total"] == 0
    assert empty["success_rate"] is None
    assert empty["input_tokens"] is None


def test_agreement_rate_pairs_by_task_and_ignores_skipped() -> None:
    baseline = [
        _record(DecisionTask.MODEL_ROUTING, PrimitiveKind.CHOICE, "a", decision_id="b1"),
        _record(DecisionTask.MODEL_ROUTING, PrimitiveKind.CHOICE, "b", decision_id="b2"),
        _record(DecisionTask.RISK_ASSESSMENT, PrimitiveKind.SCORE, 2.0, decision_id="b3"),
        _record(
            DecisionTask.TOOL_SELECTION,
            PrimitiveKind.CHOICE,
            None,
            decision_id="b4",
            skipped=True,
        ),
    ]
    candidate = [
        _record(DecisionTask.MODEL_ROUTING, PrimitiveKind.CHOICE, "a", decision_id="c1"),
        _record(DecisionTask.MODEL_ROUTING, PrimitiveKind.CHOICE, "c", decision_id="c2"),
        _record(DecisionTask.RISK_ASSESSMENT, PrimitiveKind.SCORE, 2.00000001, decision_id="c3"),
        _record(DecisionTask.TOOL_SELECTION, PrimitiveKind.CHOICE, "x", decision_id="c4"),
        _record(DecisionTask.TOOL_SELECTION, PrimitiveKind.CHOICE, "y", decision_id="c5"),
    ]
    result = agreement_rate(candidate, baseline)
    assert result["compared"] == 3
    assert result["matched"] == 2
    assert result["agreement"] == 0.6667
    assert result["unpaired"] == 2
    assert result["by_task"]["model_routing"] == {
        "compared": 2,
        "matched": 1,
        "agreement": 0.5,
    }
    assert result["by_task"]["risk_assessment"]["matched"] == 1

    empty = agreement_rate([], [])
    assert empty["agreement"] is None
    assert empty["compared"] == 0


def test_decision_telemetry_appends_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    telemetry = DecisionTelemetry(run_id="run_1", path=path)
    telemetry.record(_record(DecisionTask.MODEL_ROUTING, PrimitiveKind.CHOICE, "a"))
    telemetry.record(
        _record(DecisionTask.RISK_ASSESSMENT, PrimitiveKind.SCORE, 1.0, decision_id="d2")
    )
    loaded = read_decision_records(path)
    assert [item.decision_id for item in loaded] == ["dec_1", "d2"]
    assert all(item.schema_version == "1.0" for item in loaded)
    assert telemetry.summary()["total"] == 2
    assert path.read_text(encoding="utf-8").count("\n") == 2


def test_tracer_memory_sink_captures_decision_events() -> None:
    sink = MemorySink()
    tracer = Tracer(sinks=[sink])
    tracer.emit(EventKind.DECISION_REQUESTED, data={"task": "model_routing"})
    assert sink.events[-1].kind is EventKind.DECISION_REQUESTED
