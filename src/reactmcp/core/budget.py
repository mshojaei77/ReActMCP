"""Deterministic cost accounting and budget enforcement.

``CostGuard`` is deliberately boring: it adds up known costs and refuses to
continue past ``max_usd``. Model costs are only charged when pricing is
configured *and* token usage is reported; otherwise tokens are recorded and
the spend is flagged as unpriced instead of being silently estimated as zero.
"""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from reactmcp.core.errors import BudgetExceededError

_EPSILON = 1e-9


@dataclass(frozen=True)
class SpendEntry:
    """One recorded spend event."""

    kind: str  # "tool" | "model" | "decision"
    name: str
    amount_usd: float
    priced: bool = True
    input_tokens: int = 0
    output_tokens: int = 0
    recorded_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


class CostGuard:
    """Thread-safe budget ledger for a single run."""

    def __init__(self, max_usd: float, *, tool_costs: dict[str, float] | None = None) -> None:
        if max_usd <= 0:
            raise ValueError("max_usd must be greater than 0")
        self._max_usd = float(max_usd)
        self._spent_usd = 0.0
        self._entries: list[SpendEntry] = []
        self._tool_costs = dict(tool_costs or {})
        self._lock = threading.Lock()
        self._unpriced_model_calls = 0

    @property
    def max_usd(self) -> float:
        return self._max_usd

    @property
    def spent_usd(self) -> float:
        with self._lock:
            return round(self._spent_usd, 10)

    @property
    def remaining_usd(self) -> float:
        with self._lock:
            return max(0.0, round(self._max_usd - self._spent_usd, 10))

    @property
    def exceeded(self) -> bool:
        with self._lock:
            return self._spent_usd > self._max_usd + _EPSILON

    @property
    def unpriced_model_calls(self) -> int:
        with self._lock:
            return self._unpriced_model_calls

    @property
    def entries(self) -> list[SpendEntry]:
        with self._lock:
            return list(self._entries)

    def tool_cost(self, tool_id: str) -> float:
        if tool_id in self._tool_costs:
            return float(self._tool_costs[tool_id])
        return float(self._tool_costs.get("*", 0.0))

    def check_available(self, estimated_usd: float = 0.0) -> None:
        """Raise if spending ``estimated_usd`` more would exceed the budget."""
        if estimated_usd < 0:
            raise ValueError("estimated_usd must be >= 0")
        with self._lock:
            projected = self._spent_usd + estimated_usd
            if projected > self._max_usd + _EPSILON:
                raise BudgetExceededError(
                    "Cost budget exceeded",
                    spent_usd=round(self._spent_usd, 6),
                    requested_usd=round(estimated_usd, 6),
                    max_usd=self._max_usd,
                )

    def charge_tool(self, tool_id: str, amount_usd: float | None = None) -> float:
        """Charge a known tool cost *before* the call. Denies if it would exceed the budget.

        The availability check and the entry append happen under the same lock so
        concurrent callers cannot collectively overshoot ``max_usd``. This is the
        reservation for the call: it is committed before execution and is not
        refunded when the tool fails, because remote tool providers may bill a
        request even if the remote call fails after it was received.
        """
        cost = self.tool_cost(tool_id) if amount_usd is None else float(amount_usd)
        if cost < 0:
            raise ValueError("tool cost must be >= 0")
        with self._lock:
            if self._spent_usd + cost > self._max_usd + _EPSILON:
                raise BudgetExceededError(
                    "Cost budget exceeded",
                    spent_usd=round(self._spent_usd, 6),
                    requested_usd=round(cost, 6),
                    max_usd=self._max_usd,
                )
            if cost > 0:
                self._entries.append(
                    SpendEntry(kind="tool", name=tool_id, amount_usd=cost, priced=True)
                )
                self._spent_usd += cost
        return cost

    def charge_model(
        self,
        *,
        provider: str,
        model: str,
        input_tokens: int | None,
        output_tokens: int | None,
        input_usd_per_mtok: float | None,
        output_usd_per_mtok: float | None,
        kind: str = "model",
    ) -> float:
        """Record model usage after a call and raise if the budget is now exceeded.

        ``input_tokens``/``output_tokens`` of ``None`` mean the provider did not
        report usage; the charge is recorded as unpriced and costs nothing.
        """
        in_tokens = max(0, int(input_tokens or 0))
        out_tokens = max(0, int(output_tokens or 0))
        priced = (
            input_tokens is not None
            and output_tokens is not None
            and input_usd_per_mtok is not None
            and output_usd_per_mtok is not None
        )
        cost = 0.0
        if priced:
            cost = (in_tokens / 1_000_000) * float(input_usd_per_mtok or 0.0) + (
                out_tokens / 1_000_000
            ) * float(output_usd_per_mtok or 0.0)
        with self._lock:
            self._entries.append(
                SpendEntry(
                    kind=kind,
                    name=f"{provider}/{model}",
                    amount_usd=cost,
                    priced=priced,
                    input_tokens=in_tokens,
                    output_tokens=out_tokens,
                )
            )
            self._spent_usd += cost
            if not priced:
                self._unpriced_model_calls += 1
            over_budget = self._spent_usd > self._max_usd + _EPSILON
            spent = self._spent_usd
        if over_budget:
            raise BudgetExceededError(
                "Cost budget exceeded",
                spent_usd=round(spent, 6),
                max_usd=self._max_usd,
                provider=provider,
                model=model,
            )
        return cost

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "max_usd": self._max_usd,
                "spent_usd": round(self._spent_usd, 10),
                "remaining_usd": max(0.0, round(self._max_usd - self._spent_usd, 10)),
                "unpriced_model_calls": self._unpriced_model_calls,
                "entries": [asdict(entry) for entry in self._entries],
            }
