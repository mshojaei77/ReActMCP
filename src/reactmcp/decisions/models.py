"""Provider-independent decision primitives.

The three primitives mirror the well-defined ``choice`` / ``score`` / ``noul``
question shapes (choose one option, rate on an ordered rubric, estimate the
probability that a statement is true). Providers translate these questions;
the rest of ReActMCP only sees validated results.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PrimitiveKind(StrEnum):
    CHOICE = "choice"
    SCORE = "score"
    NOUL = "noul"


class DecisionTask(StrEnum):
    MODEL_ROUTING = "model_routing"
    TOOL_SELECTION = "tool_selection"
    RISK_ASSESSMENT = "risk_assessment"
    RESULT_EVALUATION = "result_evaluation"
    RECOVERY = "recovery"
    LOOP_CONTROL = "loop_control"


class DecisionQuestion(BaseModel):
    """A typed question about a shared state.

    ``metadata`` carries structured hints for the deterministic provider only;
    remote providers receive ``state``, ``instructions`` and the criteria.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default="decision", min_length=1, max_length=64)
    task: DecisionTask
    kind: PrimitiveKind
    instructions: str = Field(min_length=1)
    state: str | dict[str, Any] | list[Any]
    options: dict[str, str | None] | None = None
    scale: list[str] | None = None
    noul_criteria: dict[str, str] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_criteria(self) -> DecisionQuestion:
        if self.kind is PrimitiveKind.CHOICE:
            if not self.options or len(self.options) < 2:
                raise ValueError("choice questions need at least two options")
            if len(self.options) > 255:
                raise ValueError("choice questions allow at most 255 options")
        elif self.kind is PrimitiveKind.SCORE:
            if not self.scale or not (2 <= len(self.scale) <= 10):
                raise ValueError("score questions need between 2 and 10 ordered levels")
            if any(not level.strip() for level in self.scale):
                raise ValueError("score levels must be non-empty")
        if self.kind is not PrimitiveKind.CHOICE and self.options is not None:
            raise ValueError("options are only valid for choice questions")
        if self.kind is not PrimitiveKind.SCORE and self.scale is not None:
            raise ValueError("scale is only valid for score questions")
        if self.kind is not PrimitiveKind.NOUL and self.noul_criteria is not None:
            raise ValueError("noul_criteria is only valid for noul questions")
        return self


class ProviderAnswer(BaseModel):
    """Raw, provider-specific answer before engine validation."""

    model_config = ConfigDict(extra="forbid")

    kind: PrimitiveKind
    choice: str | None = None
    score: float | None = None
    legend: dict[str, str] | None = None
    noul: float | None = None
    probabilities: dict[str, float] = Field(default_factory=dict)
    confidence: float | None = None
    rationale: str | None = None
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


class DecisionResult(BaseModel):
    """Validated, provider-independent result of a decision task."""

    decision_id: str
    task: DecisionTask
    kind: PrimitiveKind
    value: str | float | None = None
    normalized: float | None = None
    confidence: float | None = None
    probabilities: dict[str, float] = Field(default_factory=dict)
    provider: str
    model: str | None = None
    fallback_used: bool = False
    fallback_reason: str | None = None
    low_confidence: bool = False
    requires_escalation: bool = False
    denied: bool = False
    skipped: bool = False
    rationale: str | None = None
    latency_ms: float = 0.0
    input_tokens: int | None = None
    output_tokens: int | None = None


class ToolBrief(BaseModel):
    """Compact tool description used for tool selection."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    server: str = ""
