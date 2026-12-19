"""Decision provider contract."""

from __future__ import annotations

from abc import ABC, abstractmethod

from reactmcp.decisions.models import DecisionQuestion, ProviderAnswer


class DecisionProvider(ABC):
    """A source of answers to typed decision questions.

    Implementations must raise a ``DecisionError`` (or subclass) on failure and
    must not make permission decisions; the engine and policy layer do that.
    """

    name: str = "provider"

    @abstractmethod
    async def ask(self, question: DecisionQuestion) -> ProviderAnswer:
        """Answer one question."""

    async def aclose(self) -> None:
        """Release resources. Safe to call more than once."""
        return None
