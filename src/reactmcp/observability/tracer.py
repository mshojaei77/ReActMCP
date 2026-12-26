"""Versioned JSONL execution traces.

A trace is one file per run: ``<trace_dir>/<run_id>.jsonl``. Every line is a
``TraceEvent`` with a ``schema_version``. Data is redacted and size-limited
before it reaches a sink, so secrets never land on disk.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol

from reactmcp.core.config import ObservabilityConfig, ReActMCPConfig
from reactmcp.core.errors import TraceError
from reactmcp.core.events import EventKind, EventStatus, TraceEvent, new_run_id, new_session_id
from reactmcp.core.security import redact_data


class TraceSink(Protocol):
    def write(self, event: TraceEvent) -> None: ...

    def close(self) -> None: ...


class JsonlTraceSink:
    """Append-only JSONL file sink. One event per line, flushed on write."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._file = open(  # noqa: SIM115 - owned until sink.close()
            path,
            "a",
            encoding="utf-8",
            newline="\n",
            opener=lambda name, flags: os.open(name, flags | getattr(os, "O_NOFOLLOW", 0), 0o600),
        )
        self._lock = threading.Lock()

    def write(self, event: TraceEvent) -> None:
        line = event.model_dump_json() + "\n"
        with self._lock:
            self._file.write(line)
            self._file.flush()

    def close(self) -> None:
        with self._lock:
            if not self._file.closed:
                self._file.close()


class MemorySink:
    """In-memory sink used by tests and embedding applications."""

    def __init__(self) -> None:
        self.events: list[TraceEvent] = []
        self._lock = threading.Lock()

    def write(self, event: TraceEvent) -> None:
        with self._lock:
            self.events.append(event)

    def close(self) -> None:
        return None


class NullSink:
    def write(self, event: TraceEvent) -> None:
        return None

    def close(self) -> None:
        return None


_SENSITIVE_ENV_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")


def collect_env_secrets(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Collect values of secret-looking environment variables for redaction."""
    source = os.environ if env is None else env
    secrets: list[str] = []
    for name, value in source.items():
        if len(value) >= 8 and any(marker in name.upper() for marker in _SENSITIVE_ENV_MARKERS):
            secrets.append(value)
    return tuple(secrets)


class Tracer:
    """Run-scoped event emitter."""

    def __init__(
        self,
        *,
        run_id: str | None = None,
        session_id: str | None = None,
        sinks: Iterable[TraceSink] = (),
        enabled: bool = True,
        redact_keys: Iterable[str] = (),
        extra_secrets: Iterable[str] = (),
        max_field_chars: int = 2000,
    ) -> None:
        self.run_id = run_id or new_run_id()
        self.session_id = session_id or new_session_id()
        self._sinks = list(sinks)
        self._enabled = enabled
        self._redact_keys = tuple(redact_keys)
        self._extra_secrets = tuple(extra_secrets)
        self._max_field_chars = max_field_chars
        self._closed = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def trace_paths(self) -> list[Path]:
        return [sink.path for sink in self._sinks if isinstance(sink, JsonlTraceSink)]

    def emit(
        self,
        kind: EventKind,
        *,
        status: EventStatus | None = None,
        latency_ms: float | None = None,
        data: dict[str, Any] | None = None,
    ) -> TraceEvent:
        safe_data = redact_data(
            data or {},
            redact_keys=self._redact_keys,
            extra_secrets=self._extra_secrets,
            max_string_chars=self._max_field_chars,
        )
        event = TraceEvent(
            run_id=self.run_id,
            session_id=self.session_id,
            kind=kind,
            timestamp=datetime.now(UTC).isoformat(),
            status=status,
            latency_ms=latency_ms,
            data=safe_data if isinstance(safe_data, dict) else {"value": safe_data},
        )
        if self._enabled:
            for sink in self._sinks:
                try:
                    sink.write(event)
                except OSError as exc:
                    raise TraceError(f"Failed to write trace event: {exc}") from exc
        return event

    def start(self, *, goal: str, metadata: dict[str, Any] | None = None) -> TraceEvent:
        data: dict[str, Any] = {"goal": goal}
        if metadata:
            data["metadata"] = metadata
        return self.emit(EventKind.RUN_STARTED, data=data)

    def finish(
        self,
        *,
        status: EventStatus,
        latency_ms: float | None = None,
        data: dict[str, Any] | None = None,
    ) -> TraceEvent:
        kind = EventKind.RUN_FAILED if status is EventStatus.ERROR else EventKind.RUN_COMPLETED
        return self.emit(kind, status=status, latency_ms=latency_ms, data=data)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for sink in self._sinks:
            sink.close()

    def __enter__(self) -> Tracer:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def tracer_from_config(
    config: ReActMCPConfig,
    *,
    run_id: str | None = None,
    session_id: str | None = None,
    extra_secrets: Iterable[str] = (),
    sinks: Iterable[TraceSink] | None = None,
) -> Tracer:
    """Build a tracer from configuration, writing JSONL when observability is enabled."""
    obs: ObservabilityConfig = config.observability
    all_secrets = tuple(extra_secrets) + collect_env_secrets()
    if sinks is not None:
        return Tracer(
            run_id=run_id,
            session_id=session_id,
            sinks=sinks,
            enabled=obs.enabled,
            redact_keys=obs.redact_keys,
            extra_secrets=all_secrets,
            max_field_chars=obs.max_field_chars,
        )
    if not obs.enabled:
        return Tracer(run_id=run_id, session_id=session_id, sinks=[NullSink()], enabled=False)
    trace_dir = config.resolve_path(obs.trace_dir)
    chosen_run_id = run_id or new_run_id()
    sink = JsonlTraceSink(trace_dir / f"{chosen_run_id}.jsonl")
    return Tracer(
        run_id=chosen_run_id,
        session_id=session_id,
        sinks=[sink],
        enabled=True,
        redact_keys=obs.redact_keys,
        extra_secrets=all_secrets,
        max_field_chars=obs.max_field_chars,
    )


def read_trace(path: str | Path) -> list[TraceEvent]:
    """Read and validate a JSONL trace file."""
    trace_path = Path(path)
    events: list[TraceEvent] = []
    try:
        lines = trace_path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise TraceError(f"Cannot read trace {trace_path}: {exc}") from exc
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            events.append(TraceEvent.model_validate(raw))
        except (ValueError, TypeError) as exc:
            raise TraceError(f"Invalid trace event at {trace_path}:{number}: {exc}") from exc
    return events
