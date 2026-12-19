"""Jev decision provider (TypeSafe System One API).

Wire contract used (verified against the public TypeSafe documentation):

``POST {base_url}/v1/systemone`` with ``Authorization: Bearer <key>``::

    {
      "model": "jev-latest",
      "state": "...",                     # string | object | array
      "questions": {
        "<id>": {"type": "choice", "instructions": "...", "criteria": {"opt": "desc"}},
        "<id>": {"type": "score", "instructions": "...", "criteria": ["level 0", "level 1"]},
        "<id>": {"type": "noul", "instructions": "...", "criteria": {"true": "...", "false": "..."}}
      }
    }

Response: ``{"model": "...", "answers": {"<id>": {...}}, "usage": {"input_tokens": n,
"output_tokens": n}}``. Choice answers contain ``choice``, ``confidence`` and
``probabilities``; Score answers contain ``score``, ``legend``, ``confidence``
and ``probabilities``; Noul answers contain ``noul``. Usage and confidence
fields are optional and may be null.

The provider speaks plain HTTP with ``httpx`` so it has no SDK dependency. The
API key is read from the configured environment variable at request time.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from typing import Any

import httpx

from reactmcp.core.config import JevConfig
from reactmcp.core.errors import (
    ConfigurationError,
    DecisionProviderUnavailableError,
    DecisionTimeoutError,
    InvalidDecisionError,
)
from reactmcp.decisions.models import DecisionQuestion, PrimitiveKind, ProviderAnswer
from reactmcp.decisions.providers.base import DecisionProvider

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_probabilities(value: Any) -> dict[str, float]:
    if not isinstance(value, Mapping):
        return {}
    result: dict[str, float] = {}
    for key, raw in value.items():
        parsed = _optional_float(raw)
        if parsed is not None:
            result[str(key)] = parsed
    return result


class JevProvider(DecisionProvider):
    name = "jev"

    def __init__(
        self,
        config: JevConfig,
        *,
        api_key: str | None = None,
        env: Mapping[str, str] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._explicit_key = api_key
        self._env = os.environ if env is None else env
        self._client = client
        self._owns_client = client is None

    def _resolve_api_key(self) -> str:
        if self._explicit_key:
            return self._explicit_key
        key = self._env.get(self._config.api_key_env)
        if not key:
            raise ConfigurationError(
                f"Missing API key: set {self._config.api_key_env} for the Jev decision provider",
                env_var=self._config.api_key_env,
            )
        return key

    def build_payload(self, question: DecisionQuestion) -> dict[str, Any]:
        body: dict[str, Any] = {"type": question.kind.value, "instructions": question.instructions}
        if question.kind is PrimitiveKind.CHOICE:
            body["criteria"] = {
                option: description for option, description in (question.options or {}).items()
            }
        elif question.kind is PrimitiveKind.SCORE:
            body["criteria"] = list(question.scale or [])
        elif question.kind is PrimitiveKind.NOUL and question.noul_criteria:
            body["criteria"] = dict(question.noul_criteria)
        return {
            "model": self._config.model,
            "state": question.state,
            "questions": {question.id: body},
        }

    async def ask(self, question: DecisionQuestion) -> ProviderAnswer:
        api_key = self._resolve_api_key()
        payload = self.build_payload(question)
        url = f"{self._config.base_url}/v1/systemone"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        last_error: str = "unknown error"
        attempts = self._config.max_retries + 1
        response: httpx.Response | None = None
        for attempt in range(attempts):
            try:
                if self._client is not None:
                    response = await self._client.post(
                        url,
                        json=payload,
                        headers=headers,
                        timeout=self._config.timeout_seconds,
                    )
                else:
                    async with httpx.AsyncClient(timeout=self._config.timeout_seconds) as client:
                        response = await client.post(url, json=payload, headers=headers)
            except httpx.TimeoutException as exc:
                last_error = "request timed out"
                if attempt + 1 < attempts:
                    await asyncio.sleep(min(2.0, 0.25 * (2**attempt)))
                    continue
                raise DecisionTimeoutError(
                    "Jev decision request timed out",
                    timeout_seconds=self._config.timeout_seconds,
                ) from exc
            except httpx.HTTPError as exc:
                last_error = type(exc).__name__
                if attempt + 1 < attempts:
                    await asyncio.sleep(min(2.0, 0.25 * (2**attempt)))
                    continue
                raise DecisionProviderUnavailableError(
                    "Could not reach the Jev decision provider",
                    error=last_error,
                ) from exc

            if response.status_code in _RETRYABLE_STATUS:
                last_error = f"HTTP {response.status_code}"
                if attempt + 1 < attempts:
                    delay = min(2.0, 0.25 * (2**attempt))
                    retry_after = response.headers.get("retry-after")
                    if retry_after is not None:
                        parsed = _optional_float(retry_after)
                        if parsed is not None and parsed >= 0:
                            delay = min(parsed, 5.0)
                    await asyncio.sleep(delay)
                    continue
                if response.status_code == 429:
                    raise DecisionProviderUnavailableError(
                        "Jev decision provider rate-limited the request", status=429
                    )
                raise DecisionProviderUnavailableError(
                    "Jev decision provider is unavailable", status=response.status_code
                )
            if response.status_code in {401, 403}:
                raise DecisionProviderUnavailableError(
                    "Jev decision provider rejected the API key", status=response.status_code
                )
            if response.status_code >= 400:
                raise InvalidDecisionError(
                    "Jev decision request was rejected",
                    status=response.status_code,
                    detail=response.text[:300],
                )
            break
        if response is None:  # pragma: no cover - loop always either returns or breaks
            raise DecisionProviderUnavailableError(
                "Jev decision provider returned no response", error=last_error
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise InvalidDecisionError("Jev returned a non-JSON response") from exc
        return self.parse_response(question, data)

    def parse_response(self, question: DecisionQuestion, data: Any) -> ProviderAnswer:
        if not isinstance(data, dict):
            raise InvalidDecisionError("Jev response must be a JSON object")
        answers = data.get("answers")
        if not isinstance(answers, dict) or question.id not in answers:
            raise InvalidDecisionError(
                "Jev response did not contain the requested answer", question_id=question.id
            )
        answer = answers[question.id]
        if not isinstance(answer, dict):
            raise InvalidDecisionError("Jev answer must be a JSON object")
        answer_type = answer.get("type")
        if answer_type is not None and answer_type != question.kind.value:
            raise InvalidDecisionError(
                "Jev answer type does not match the question",
                expected=question.kind.value,
                received=str(answer_type),
            )

        raw_usage = data.get("usage")
        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
        raw_model = data.get("model")
        model = raw_model if isinstance(raw_model, str) else self._config.model
        common: dict[str, Any] = {
            "model": model,
            "input_tokens": _optional_int(usage.get("input_tokens")),
            "output_tokens": _optional_int(usage.get("output_tokens")),
        }

        if question.kind is PrimitiveKind.CHOICE:
            choice = answer.get("choice")
            if not isinstance(choice, str):
                raise InvalidDecisionError("Jev choice answer is missing 'choice'")
            return ProviderAnswer(
                kind=PrimitiveKind.CHOICE,
                choice=choice,
                confidence=_optional_float(answer.get("confidence")),
                probabilities=_optional_probabilities(answer.get("probabilities")),
                **common,
            )
        if question.kind is PrimitiveKind.SCORE:
            score = _optional_float(answer.get("score"))
            if score is None:
                raise InvalidDecisionError("Jev score answer is missing 'score'")
            legend_raw = answer.get("legend")
            legend = (
                {str(key): str(value) for key, value in legend_raw.items()}
                if isinstance(legend_raw, dict)
                else None
            )
            return ProviderAnswer(
                kind=PrimitiveKind.SCORE,
                score=score,
                legend=legend,
                confidence=_optional_float(answer.get("confidence")),
                probabilities=_optional_probabilities(answer.get("probabilities")),
                **common,
            )
        noul = _optional_float(answer.get("noul"))
        if noul is None:
            raise InvalidDecisionError("Jev noul answer is missing 'noul'")
        return ProviderAnswer(kind=PrimitiveKind.NOUL, noul=noul, **common)

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
        return None
