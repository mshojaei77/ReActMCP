"""Deterministic, local decision baseline.

This provider is deliberately simple and explainable: it applies fixed rules
to structured ``metadata`` supplied by the task builders. It is a baseline and
a fallback, not a semantic model. Its confidence values reflect how strongly
the rule applies; low-confidence results can still trigger escalation under
the engine's confidence policy.
"""

from __future__ import annotations

import math
import re
from typing import Any

from reactmcp.decisions.models import (
    DecisionQuestion,
    DecisionResult,
    PrimitiveKind,
    ProviderAnswer,
)
from reactmcp.decisions.providers.base import DecisionProvider

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "into",
        "about",
        "using",
        "use",
        "find",
        "get",
        "web",
        "tool",
        "page",
        "pages",
        "data",
        "information",
        "results",
        "search",
        "content",
        "website",
        "url",
    }
)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _tokens(text: str) -> set[str]:
    words = _TOKEN_RE.findall(text.lower())
    return {word for word in words if len(word) >= 3 and word not in _STOPWORDS}


class DeterministicDecisionProvider(DecisionProvider):
    name = "deterministic"

    async def ask(self, question: DecisionQuestion) -> ProviderAnswer:
        if question.kind is PrimitiveKind.CHOICE:
            return self._choice(question)
        if question.kind is PrimitiveKind.SCORE:
            return self._score(question)
        return self._noul(question)

    # -- primitives -----------------------------------------------------------------

    def _choice(self, question: DecisionQuestion) -> ProviderAnswer:
        if question.task.value == "model_routing":
            return self._route_model(question)
        if question.task.value == "tool_selection":
            return self._select_tool(question)
        if question.task.value == "recovery":
            return self._recovery(question)
        if question.task.value == "loop_control":
            return self._loop_control(question)
        options = list(question.options or {})
        return ProviderAnswer(
            kind=PrimitiveKind.CHOICE,
            choice=options[0] if options else None,
            probabilities={options[0]: 1.0} if options else {},
            confidence=0.4,
            rationale="No deterministic rule matched; selected the first option.",
        )

    def _score(self, question: DecisionQuestion) -> ProviderAnswer:
        if question.task.value == "risk_assessment":
            return self._risk(question)
        if question.task.value == "result_evaluation":
            return self._evaluate_result(question)
        scale = question.scale or []
        level = 0
        legend = {str(index): text for index, text in enumerate(scale)}
        return ProviderAnswer(
            kind=PrimitiveKind.SCORE,
            score=float(level),
            legend=legend,
            probabilities={str(level): 1.0} if scale else {},
            confidence=0.4,
            rationale="No deterministic rule matched; selected the lowest level.",
        )

    def _noul(self, question: DecisionQuestion) -> ProviderAnswer:
        raw = question.metadata.get("probability", 0.5)
        try:
            probability = _clamp(float(raw), 0.0, 1.0)
        except (TypeError, ValueError):
            probability = 0.5
        return ProviderAnswer(
            kind=PrimitiveKind.NOUL,
            noul=probability,
            confidence=None,
            rationale="Deterministic probability from metadata.",
        )

    # -- task rules -----------------------------------------------------------------

    def _route_model(self, question: DecisionQuestion) -> ProviderAnswer:
        meta = question.metadata
        options = question.options or {}
        requires_tools = bool(meta.get("requires_tool_calling", True))
        models: list[dict[str, Any]] = [
            entry
            for entry in meta.get("models", [])
            if isinstance(entry, dict) and entry.get("name") in options
        ]
        eligible = [
            entry for entry in models if not requires_tools or entry.get("tool_calling", True)
        ]
        if not eligible:
            first = next(iter(options))
            return ProviderAnswer(
                kind=PrimitiveKind.CHOICE,
                choice=first,
                probabilities={first: 1.0},
                confidence=0.5,
                rationale="No model metadata matched; selected the first available option.",
            )

        default_name = meta.get("default_model")
        chosen = next((entry for entry in eligible if entry.get("name") == default_name), None)
        rationale = "Selected the configured default model."
        confidence = 0.9
        if chosen is None:
            chosen = min(
                eligible,
                key=lambda entry: (
                    entry.get("input_usd_per_mtok") is None,
                    float(entry.get("input_usd_per_mtok") or 0.0),
                    str(entry.get("name")),
                ),
            )
            confidence = 0.65
            rationale = "Default model was ineligible; selected the lowest-priced eligible model."

        choice = str(chosen["name"])
        probabilities = {name: (1.0 if name == choice else 0.0) for name in options}
        return ProviderAnswer(
            kind=PrimitiveKind.CHOICE,
            choice=choice,
            probabilities=probabilities,
            confidence=confidence,
            rationale=rationale,
        )

    def _select_tool(self, question: DecisionQuestion) -> ProviderAnswer:
        options = question.options or {}
        meta = question.metadata
        goal = str(meta.get("goal", ""))
        goal_tokens = _tokens(goal)
        goal_lower = goal.lower()
        tools_meta: list[dict[str, Any]] = [
            entry
            for entry in meta.get("tools", [])
            if isinstance(entry, dict) and entry.get("name") in options
        ]
        if not tools_meta:
            tools_meta = [
                {"name": name, "description": description or ""}
                for name, description in options.items()
            ]

        scored: list[tuple[float, str]] = []
        for entry in tools_meta:
            name = str(entry["name"])
            description = str(entry.get("description") or options.get(name) or "")
            haystack = _tokens(f"{name} {description}")
            overlap = len(goal_tokens & haystack)
            name_words = [word for word in re.split(r"[^a-z0-9]+", name.lower()) if len(word) >= 3]
            mention_bonus = 2.0 if any(word in goal_lower for word in name_words) else 0.0
            scored.append((overlap + mention_bonus, name))

        # Stable ordering: highest score, then declaration order in options.
        order = {name: index for index, name in enumerate(options)}
        scored.sort(key=lambda item: (-item[0], order.get(item[1], 10_000)))
        top_score, choice = scored[0]
        second_score = scored[1][0] if len(scored) > 1 else 0.0
        if top_score <= 0:
            confidence = 0.35
            rationale = (
                "No keyword overlap between the goal and tool descriptions; "
                "selected the first tool."
            )
            probabilities = {name: 0.0 for name in options}
        else:
            margin = (top_score - second_score) / max(top_score, 1e-9)
            confidence = _clamp(0.55 + 0.35 * margin, 0.0, 0.9)
            rationale = (
                "Selected the tool whose name and description share the most terms with the goal."
            )
            total = sum(score for score, _ in scored if score > 0)
            probabilities = {
                name: round(score / total, 6) if total > 0 else 0.0 for score, name in scored
            }
        return ProviderAnswer(
            kind=PrimitiveKind.CHOICE,
            choice=choice,
            probabilities=probabilities,
            confidence=confidence,
            rationale=rationale,
        )

    def _risk(self, question: DecisionQuestion) -> ProviderAnswer:
        meta = question.metadata
        scale = question.scale or ["low", "medium", "high"]
        max_level = len(scale) - 1
        destructive = bool(meta.get("destructive", False))
        read_only = bool(meta.get("read_only", False))
        trusted = bool(meta.get("server_trusted", False))

        if destructive:
            level = min(3, max_level)
            confidence = 0.9
            rationale = "Tool is annotated as destructive."
        elif read_only:
            level = 0
            confidence = 0.9
            rationale = "Tool is read-only."
        elif not trusted:
            level = min(2, max_level)
            confidence = 0.8
            rationale = "Mutating tool on an untrusted server."
        else:
            level = min(1, max_level)
            confidence = 0.75
            rationale = "Mutating tool on a trusted server."

        legend = {str(index): text for index, text in enumerate(scale)}
        return ProviderAnswer(
            kind=PrimitiveKind.SCORE,
            score=float(level),
            legend=legend,
            probabilities={str(level): 1.0},
            confidence=confidence,
            rationale=rationale,
        )

    def _evaluate_result(self, question: DecisionQuestion) -> ProviderAnswer:
        meta = question.metadata
        scale = question.scale or ["poor", "partial", "good"]
        max_level = len(scale) - 1
        error = meta.get("error")
        answer = str(meta.get("answer") or "").strip()

        if error:
            level = 0
            confidence = 0.9
            rationale = "The run ended with an error."
        elif not answer:
            level = 0
            confidence = 0.9
            rationale = "The final answer is empty."
        elif len(answer) < 40:
            level = min(1, max_level)
            confidence = 0.55
            rationale = "The final answer is very short and needs review."
        else:
            level = max_level
            confidence = 0.8
            rationale = "The final answer is non-empty and substantive."
        legend = {str(index): text for index, text in enumerate(scale)}
        return ProviderAnswer(
            kind=PrimitiveKind.SCORE,
            score=float(level),
            legend=legend,
            probabilities={str(level): 1.0},
            confidence=confidence,
            rationale=rationale,
        )

    def _recovery(self, question: DecisionQuestion) -> ProviderAnswer:
        options = list(question.options or {})
        meta = question.metadata
        retryable = bool(meta.get("retryable", False))
        attempt = int(meta.get("attempt", 1))
        max_attempts = int(meta.get("max_attempts", 1))
        if retryable and attempt < max_attempts and "retry" in options:
            choice, confidence, rationale = (
                "retry",
                0.85,
                "Failure is retryable and attempts remain.",
            )
        elif "stop" in options:
            choice, confidence, rationale = "stop", 0.9, "Do not retry this failure."
        else:
            choice = options[0] if options else "stop"
            confidence = 0.5
            rationale = "No recovery option matched; selected the first option."
        return ProviderAnswer(
            kind=PrimitiveKind.CHOICE,
            choice=choice,
            probabilities={name: (1.0 if name == choice else 0.0) for name in options},
            confidence=confidence,
            rationale=rationale,
        )

    def _loop_control(self, question: DecisionQuestion) -> ProviderAnswer:
        options = list(question.options or [])
        meta = question.metadata
        repeat_count = int(meta.get("repeat_count", 0))
        limit = int(meta.get("limit", 1))
        choice = "stop" if repeat_count >= limit else "continue"
        if choice not in options:
            choice = options[0] if options else "stop"
        return ProviderAnswer(
            kind=PrimitiveKind.CHOICE,
            choice=choice,
            probabilities={name: (1.0 if name == choice else 0.0) for name in options},
            confidence=0.9,
            rationale="Repeated-call count compared with the configured limit.",
        )


def result_confidence(result: DecisionResult) -> float:
    """Convenience for callers that need a numeric confidence (0 when unknown)."""
    return 0.0 if result.confidence is None or math.isnan(result.confidence) else result.confidence
