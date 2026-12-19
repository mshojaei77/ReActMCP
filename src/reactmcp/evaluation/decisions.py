"""Decision telemetry summaries and provider agreement checks.

Agreement compares a candidate provider's adopted values with a deterministic
baseline over the same sequence of questions per task. It measures how often
the candidate matches the baseline, not whether either is correct; accuracy
requires labelled outcomes, which this module intentionally does not invent.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from reactmcp.decisions.telemetry import DecisionTelemetryRecord


def _as_record(item: DecisionTelemetryRecord | dict[str, Any]) -> DecisionTelemetryRecord:
    if isinstance(item, DecisionTelemetryRecord):
        return item
    return DecisionTelemetryRecord.model_validate(item)


def summarize_decisions(
    records: Iterable[DecisionTelemetryRecord | dict[str, Any]],
) -> dict[str, Any]:
    items = [_as_record(item) for item in records]
    active = [item for item in items if not item.skipped]
    by_task: dict[str, dict[str, Any]] = {}
    by_provider: dict[str, int] = defaultdict(int)
    confidences: list[float] = []
    latencies: list[float] = []
    input_tokens = 0
    output_tokens = 0
    token_reports = 0

    for item in active:
        by_provider[item.provider_used] += 1
        bucket = by_task.setdefault(
            item.task.value,
            {
                "count": 0,
                "fallbacks": 0,
                "escalations": 0,
                "denials": 0,
                "errors": 0,
                "avg_confidence": None,
            },
        )
        bucket["count"] += 1
        bucket["fallbacks"] += int(item.fallback_used)
        bucket["escalations"] += int(item.requires_escalation)
        bucket["denials"] += int(item.denied)
        bucket["errors"] += int(not item.success)
        if item.confidence is not None:
            confidences.append(item.confidence)
        if item.latency_ms:
            latencies.append(item.latency_ms)
        if item.input_tokens is not None or item.output_tokens is not None:
            token_reports += 1
            input_tokens += item.input_tokens or 0
            output_tokens += item.output_tokens or 0

    for task_name, bucket in by_task.items():
        task_confidences = [
            item.confidence
            for item in active
            if item.task.value == task_name and item.confidence is not None
        ]
        bucket["avg_confidence"] = (
            round(sum(task_confidences) / len(task_confidences), 4) if task_confidences else None
        )

    total = len(active)
    return {
        "total": total,
        "skipped": len(items) - total,
        "success_rate": round(sum(1 for item in active if item.success) / total, 4)
        if total
        else None,
        "fallback_rate": round(sum(1 for item in active if item.fallback_used) / total, 4)
        if total
        else None,
        "escalation_rate": round(sum(1 for item in active if item.requires_escalation) / total, 4)
        if total
        else None,
        "denial_rate": round(sum(1 for item in active if item.denied) / total, 4)
        if total
        else None,
        "avg_confidence": round(sum(confidences) / len(confidences), 4) if confidences else None,
        "avg_latency_ms": round(sum(latencies) / len(latencies), 3) if latencies else None,
        "input_tokens": input_tokens if token_reports else None,
        "output_tokens": output_tokens if token_reports else None,
        "token_reported_decisions": token_reports,
        "by_task": by_task,
        "by_provider": dict(by_provider),
    }


def agreement_rate(
    candidate: Iterable[DecisionTelemetryRecord | dict[str, Any]],
    baseline: Iterable[DecisionTelemetryRecord | dict[str, Any]],
) -> dict[str, Any]:
    """Fraction of decisions where candidate and baseline adopted the same value per task.

    Questions are paired in order within each task. Only records with an adopted
    value are compared; unpaired records are ignored and reported.
    """
    candidate_groups: dict[str, list[DecisionTelemetryRecord]] = defaultdict(list)
    baseline_groups: dict[str, list[DecisionTelemetryRecord]] = defaultdict(list)
    for item in map(_as_record, candidate):
        if not item.skipped and item.value is not None:
            candidate_groups[item.task.value].append(item)
    for item in map(_as_record, baseline):
        if not item.skipped and item.value is not None:
            baseline_groups[item.task.value].append(item)

    total = 0
    matched = 0
    unpaired = 0
    per_task: dict[str, dict[str, Any]] = {}
    for task_name in sorted(set(candidate_groups) | set(baseline_groups)):
        cand = candidate_groups.get(task_name, [])
        base = baseline_groups.get(task_name, [])
        pairs = min(len(cand), len(base))
        task_matched = 0
        for index in range(pairs):
            left, right = cand[index].value, base[index].value
            if isinstance(left, (int, float)) and isinstance(right, (int, float)):
                if abs(float(left) - float(right)) <= 1e-6:
                    task_matched += 1
            elif left == right:
                task_matched += 1
        task_total = pairs
        total += task_total
        matched += task_matched
        unpaired += abs(len(cand) - len(base))
        per_task[task_name] = {
            "compared": task_total,
            "matched": task_matched,
            "agreement": round(task_matched / task_total, 4) if task_total else None,
        }
    return {
        "compared": total,
        "matched": matched,
        "agreement": round(matched / total, 4) if total else None,
        "unpaired": unpaired,
        "by_task": per_task,
    }
