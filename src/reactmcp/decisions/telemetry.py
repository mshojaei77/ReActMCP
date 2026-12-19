"""Decision telemetry records and JSONL storage."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from reactmcp.decisions.models import DecisionTask, PrimitiveKind


class DecisionTelemetryRecord(BaseModel):
    """One decision attempt. ``schema_version`` is part of the persistence contract."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    decision_id: str
    run_id: str
    timestamp: str
    task: DecisionTask
    kind: PrimitiveKind
    subject: str = ""
    provider_requested: str
    provider_used: str
    model: str | None = None
    value: str | float | None = None
    normalized: float | None = None
    confidence: float | None = None
    low_confidence: bool = False
    fallback_used: bool = False
    fallback_reason: str | None = None
    requires_escalation: bool = False
    denied: bool = False
    skipped: bool = False
    success: bool = True
    error: str | None = None
    latency_ms: float = 0.0
    input_tokens: int | None = None
    output_tokens: int | None = None


class DecisionTelemetry:
    """Collects decision records in memory and optionally appends them to JSONL."""

    def __init__(self, *, run_id: str, path: Path | None = None) -> None:
        self.run_id = run_id
        self.path = path
        self._records: list[DecisionTelemetryRecord] = []
        self._lock = threading.Lock()
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def records(self) -> list[DecisionTelemetryRecord]:
        with self._lock:
            return list(self._records)

    def record(self, record: DecisionTelemetryRecord) -> None:
        line = record.model_dump_json() + "\n"
        with self._lock:
            self._records.append(record)
            if self.path is not None:
                with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(line)

    def summary(self) -> dict[str, Any]:
        from reactmcp.evaluation.decisions import summarize_decisions

        return summarize_decisions(self.records)


def make_record(
    *,
    run_id: str,
    decision_id: str,
    task: DecisionTask,
    kind: PrimitiveKind,
    subject: str,
    provider_requested: str,
    provider_used: str,
    model: str | None = None,
    value: str | float | None = None,
    normalized: float | None = None,
    confidence: float | None = None,
    low_confidence: bool = False,
    fallback_used: bool = False,
    fallback_reason: str | None = None,
    requires_escalation: bool = False,
    denied: bool = False,
    skipped: bool = False,
    success: bool = True,
    error: str | None = None,
    latency_ms: float = 0.0,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
) -> DecisionTelemetryRecord:
    return DecisionTelemetryRecord(
        decision_id=decision_id,
        run_id=run_id,
        timestamp=datetime.now(UTC).isoformat(),
        task=task,
        kind=kind,
        subject=subject,
        provider_requested=provider_requested,
        provider_used=provider_used,
        model=model,
        value=value,
        normalized=normalized,
        confidence=confidence,
        low_confidence=low_confidence,
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
        requires_escalation=requires_escalation,
        denied=denied,
        skipped=skipped,
        success=success,
        error=error,
        latency_ms=latency_ms,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def read_decision_records(path: str | Path) -> list[DecisionTelemetryRecord]:
    records: list[DecisionTelemetryRecord] = []
    text = Path(path).read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.strip():
            records.append(DecisionTelemetryRecord.model_validate(json.loads(line)))
    return records
