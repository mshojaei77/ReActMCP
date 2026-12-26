"""Persistent scheduled and autonomous tasks.

Tasks live in the same local SQLite database as conversations and memories.
The store enforces transactional state transitions and atomic claims so two
workers cannot execute the same due task. The engine executes tasks through
registered runners, applies bounded retries, enforces a per-run runtime limit,
and never silently resumes a task whose external side effects are unknown.

States:
    pending, running, waiting_approval, paused, completed, failed,
    cancelled, interrupted

`interrupted` means a run stopped ambiguously (timeout, crash, engine shutdown).
It is not automatically retried. Resume requires an explicit decision and, for
non-idempotent tasks, an explicit allowance for possible side effects.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta, tzinfo
from datetime import time as dtime
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from reactmcp.personal.storage import PersonalStore, iso_utc, utcnow

TaskState = Literal[
    "pending",
    "running",
    "waiting_approval",
    "paused",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
]

Runner = Callable[[dict[str, Any], "CancelToken"], Awaitable[str]]

_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"running", "paused", "cancelled", "completed"},
    "running": {"completed", "failed", "interrupted", "cancelled"},
    "waiting_approval": {"pending", "paused", "cancelled"},
    "paused": {"pending", "cancelled"},
    "completed": set(),
    "failed": {"pending", "cancelled"},
    "interrupted": {"pending", "cancelled"},
    "cancelled": set(),
}

_TASK_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    prompt TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    runner TEXT NOT NULL,
    schedule TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN (
        'pending', 'running', 'waiting_approval', 'paused',
        'completed', 'failed', 'cancelled', 'interrupted'
    )),
    priority INTEGER NOT NULL DEFAULT 0,
    next_run_at TEXT,
    attempt INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    retry_on_failure INTEGER NOT NULL DEFAULT 1,
    requires_approval INTEGER NOT NULL DEFAULT 0,
    idempotent INTEGER NOT NULL DEFAULT 0,
    max_runtime_seconds REAL NOT NULL DEFAULT 300,
    resume_count INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    pause_requested INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    last_result TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_tasks_due
    ON tasks (state, next_run_at);

CREATE INDEX IF NOT EXISTS idx_tasks_state
    ON tasks (state, updated_at);

CREATE TABLE IF NOT EXISTS task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    from_state TEXT,
    to_state TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_task_events_task
    ON task_events (task_id, id);
"""


class CancelToken:
    """Cooperative cancellation signal shared with a task runner."""

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def request(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def _timezone(name: str) -> tzinfo:
    if name in {"UTC", "Etc/UTC"}:
        return UTC
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"unknown timezone: {name!r}") from exc


def compute_next_run(
    schedule: dict[str, Any],
    after: datetime,
    *,
    until: datetime | None = None,
) -> datetime | None:
    """Return the next UTC run time strictly after ``after``, or None if none."""
    kind = schedule.get("kind")
    after = after.astimezone(UTC)

    if kind == "once":
        value = _parse_iso(str(schedule["at"]))
        return value if value >= after else None

    if kind == "interval":
        anchor = _parse_iso(str(schedule["anchor"]))
        interval = int(schedule["interval_seconds"])
        if interval <= 0:
            raise ValueError("interval_seconds must be positive")
        if after < anchor:
            return anchor
        offset = int((after - anchor).total_seconds() // interval) + 1
        candidate = anchor + timedelta(seconds=offset * interval)
        if until is not None and candidate > until:
            return None
        return candidate.astimezone(UTC)

    tz = _timezone(str(schedule.get("timezone", "UTC")))
    if kind == "daily":
        at = dtime.fromisoformat(str(schedule["at"]))
        local_after = after.astimezone(tz)
        for offset_days in range(0, 4):
            day = (local_after.date() + timedelta(days=offset_days)).isoformat()
            candidate = datetime.combine(datetime.fromisoformat(day).date(), at, tzinfo=tz)
            if candidate.astimezone(UTC) > after:
                if until is not None and candidate.astimezone(UTC) > until:
                    return None
                return candidate.astimezone(UTC)
        return None

    if kind == "weekly":
        at = dtime.fromisoformat(str(schedule["at"]))
        weekday = int(schedule["weekday"])  # Monday = 0
        local_after = after.astimezone(tz)
        days_ahead = (weekday - local_after.weekday()) % 7
        for week in range(0, 4):
            target_day = local_after.date() + timedelta(days=days_ahead + 7 * week)
            candidate = datetime.combine(target_day, at, tzinfo=tz)
            if candidate.astimezone(UTC) > after:
                if until is not None and candidate.astimezone(UTC) > until:
                    return None
                return candidate.astimezone(UTC)
        return None

    raise ValueError(f"unknown schedule kind: {kind!r}")


class TaskStore(PersonalStore):
    """SQLite persistence and transition rules for tasks."""

    def __init__(self, path: str | Path | None = None) -> None:
        super().__init__(path)
        with self._transaction() as conn:
            conn.executescript(_TASK_SCHEMA)

    # ------------------------------------------------------------------
    # Creation and reads
    # ------------------------------------------------------------------
    def create_task(
        self,
        *,
        prompt: str,
        schedule: dict[str, Any],
        runner: str,
        payload: dict[str, Any] | None = None,
        max_attempts: int = 3,
        retry_on_failure: bool = True,
        requires_approval: bool = False,
        idempotent: bool = False,
        max_runtime_seconds: float = 300,
        priority: int = 0,
        now: datetime | None = None,
    ) -> str:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        if not isinstance(runner, str) or not runner:
            raise ValueError("runner must be a non-empty string")
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if max_runtime_seconds <= 0:
            raise ValueError("max_runtime_seconds must be > 0")
        if not isinstance(schedule, dict) or not schedule.get("kind"):
            raise ValueError("schedule must be an object with a kind")

        current = now or datetime.now(UTC)
        next_run = compute_next_run(schedule, current)
        if next_run is None:
            raise ValueError("schedule has no future run")

        task_id = uuid.uuid4().hex
        now_text = iso_utc(current)
        with self._transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO tasks "
                "(id, prompt, payload, runner, schedule, state, priority, next_run_at, "
                " attempt, max_attempts, retry_on_failure, requires_approval, idempotent, "
                " max_runtime_seconds, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task_id,
                    prompt,
                    json.dumps(payload or {}, ensure_ascii=False),
                    runner,
                    json.dumps(schedule, ensure_ascii=False),
                    "waiting_approval" if requires_approval else "pending",
                    priority,
                    iso_utc(next_run),
                    max_attempts,
                    1 if retry_on_failure else 0,
                    1 if requires_approval else 0,
                    1 if idempotent else 0,
                    max_runtime_seconds,
                    now_text,
                    now_text,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("failed to create task")
            self._record_event(
                conn,
                task_id,
                None,
                "waiting_approval" if requires_approval else "pending",
                "created",
            )
        return task_id

    def _row_to_task(self, row: Any) -> dict[str, Any]:
        task = dict(row)
        task["payload"] = json.loads(task.get("payload") or "{}")
        task["schedule"] = json.loads(task.get("schedule") or "{}")
        for key in (
            "retry_on_failure",
            "requires_approval",
            "idempotent",
            "cancel_requested",
            "pause_requested",
        ):
            task[key] = bool(task[key])
        return task

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return None if row is None else self._row_to_task(row)

    def list_tasks(self, state: TaskState | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        sql = "SELECT * FROM tasks"
        params: list[Any] = []
        if state is not None:
            sql += " WHERE state = ?"
            params.append(state)
        sql += " ORDER BY next_run_at ASC, priority DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_task(row) for row in rows]

    def list_task_events(self, task_id: str, limit: int = 50) -> list[dict[str, Any]]:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, task_id, from_state, to_state, reason, created_at "
                "FROM task_events WHERE task_id = ? ORDER BY id LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def _record_event(
        self,
        conn: Any,
        task_id: str,
        from_state: str | None,
        to_state: str,
        reason: str,
    ) -> None:
        conn.execute(
            "INSERT INTO task_events (task_id, from_state, to_state, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (task_id, from_state, to_state, reason, utcnow()),
        )

    # ------------------------------------------------------------------
    # Atomic claims and transitions
    # ------------------------------------------------------------------
    def claim_due(self, now: datetime, limit: int = 50) -> list[dict[str, Any]]:
        """Atomically claim due pending tasks, returning only the claimed rows."""
        if limit < 1:
            raise ValueError("limit must be >= 1")
        now_text = iso_utc(now)
        with self._transaction() as conn:
            rows = conn.execute(
                "UPDATE tasks "
                "SET state = 'running', attempt = attempt + 1, started_at = ?, "
                "updated_at = ?, cancel_requested = 0 "
                "WHERE id IN ("
                "  SELECT id FROM tasks "
                "  WHERE state = 'pending' AND next_run_at <= ? "
                "  ORDER BY next_run_at ASC, priority DESC LIMIT ?"
                ") "
                "RETURNING *",
                (now_text, now_text, now_text, limit),
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def complete_task(
        self,
        task_id: str,
        result: str,
        *,
        next_run_at: datetime | None,
        now: datetime | None = None,
    ) -> bool:
        current = now or datetime.now(UTC)
        with self._transaction() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                return False
            if row["state"] != "running":
                raise ValueError(f"task {task_id} is {row['state']}, cannot complete")
            new_state = "pending" if next_run_at is not None else "completed"
            if row["cancel_requested"]:
                new_state, next_run_at = "cancelled", None
            elif row["pause_requested"] and next_run_at:
                new_state = "paused"
            if next_run_at:
                conn.execute("UPDATE tasks SET attempt=0 WHERE id=?", (task_id,))
            conn.execute(
                "UPDATE tasks SET state = ?, finished_at = ?, updated_at = ?, "
                "last_result = ?, next_run_at = ? WHERE id = ?",
                (
                    new_state,
                    iso_utc(current),
                    iso_utc(current),
                    result,
                    iso_utc(next_run_at) if next_run_at else None,
                    task_id,
                ),
            )
            self._record_event(
                conn,
                task_id,
                "running",
                new_state,
                "recurring next run scheduled" if next_run_at is not None else "completed",
            )
            return True

    def fail_task(
        self,
        task_id: str,
        error: str,
        *,
        now: datetime | None = None,
        retry_delay_seconds: int | None = None,
    ) -> str:
        """Mark a running task failed or schedule a bounded retry.

        Returns the resulting state (`failed` or `pending`).
        """
        current = now or datetime.now(UTC)
        with self._transaction() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(task_id)
            if row["state"] != "running":
                raise ValueError(f"task {task_id} is {row['state']}, cannot fail")
            should_retry = bool(row["retry_on_failure"]) and row["attempt"] < row["max_attempts"]
            if should_retry:
                delay = retry_delay_seconds
                if delay is None:
                    delay = min(300, 2 ** min(int(row["attempt"]), 8))
                next_run = current + timedelta(seconds=max(0, delay))
                conn.execute(
                    "UPDATE tasks SET state = 'pending', next_run_at = ?, updated_at = ?, "
                    "last_error = ?, finished_at = NULL WHERE id = ?",
                    (iso_utc(next_run), iso_utc(current), error[:4000], task_id),
                )
                self._record_event(
                    conn, task_id, "running", "pending", f"retry scheduled: {error[:300]}"
                )
                return "pending"
            conn.execute(
                "UPDATE tasks SET state = 'failed', finished_at = ?, updated_at = ?, "
                "last_error = ?, next_run_at = NULL WHERE id = ?",
                (iso_utc(current), iso_utc(current), error[:4000], task_id),
            )
            self._record_event(conn, task_id, "running", "failed", error[:300])
            return "failed"

    def interrupt_task(self, task_id: str, reason: str, *, now: datetime | None = None) -> bool:
        current = now or datetime.now(UTC)
        with self._transaction() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                return False
            if row["state"] != "running":
                raise ValueError(f"task {task_id} is {row['state']}, cannot interrupt")
            conn.execute(
                "UPDATE tasks SET state = 'interrupted', finished_at = ?, updated_at = ?, "
                "last_error = ?, next_run_at = NULL WHERE id = ?",
                (iso_utc(current), iso_utc(current), reason[:4000], task_id),
            )
            self._record_event(conn, task_id, "running", "interrupted", reason[:300])
            return True

    def cancel_task(self, task_id: str, reason: str, *, now: datetime | None = None) -> bool:
        """Cancel a scheduled task or request cooperative cancellation of a run."""
        current = now or datetime.now(UTC)
        with self._transaction() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                return False
            if row["state"] in {"pending", "waiting_approval", "paused"}:
                conn.execute(
                    "UPDATE tasks SET state = 'cancelled', finished_at = ?, updated_at = ?, "
                    "next_run_at = NULL WHERE id = ?",
                    (iso_utc(current), iso_utc(current), task_id),
                )
                self._record_event(conn, task_id, row["state"], "cancelled", reason[:300])
                return True
            if row["state"] == "running":
                conn.execute(
                    "UPDATE tasks SET cancel_requested = 1, updated_at = ? WHERE id = ?",
                    (iso_utc(current), task_id),
                )
                self._record_event(
                    conn, task_id, "running", "running", f"cancel requested: {reason[:300]}"
                )
                return True
            return False

    def pause_task(self, task_id: str, reason: str, *, now: datetime | None = None) -> bool:
        """Pause a pending/waiting task or request cooperative pause of a run."""
        current = now or datetime.now(UTC)
        with self._transaction() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                return False
            if row["state"] == "pending":
                conn.execute(
                    "UPDATE tasks SET state = 'paused', updated_at = ?, next_run_at = ? "
                    "WHERE id = ?",
                    (iso_utc(current), iso_utc(current), task_id),
                )
                self._record_event(conn, task_id, row["state"], "paused", reason[:300])
                return True
            if row["state"] == "running":
                conn.execute(
                    "UPDATE tasks SET pause_requested = 1, updated_at = ? WHERE id = ?",
                    (iso_utc(current), task_id),
                )
                self._record_event(
                    conn, task_id, "running", "running", f"pause requested: {reason[:300]}"
                )
                return True
            return False

    def approve_task(self, task_id: str, *, now: datetime | None = None) -> bool:
        current = now or datetime.now(UTC)
        with self._transaction() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None or row["state"] != "waiting_approval":
                return False
            conn.execute(
                "UPDATE tasks SET state = 'pending', next_run_at = max(next_run_at, ?), "
                "updated_at = ? WHERE id = ?",
                (iso_utc(current), iso_utc(current), task_id),
            )
            self._record_event(conn, task_id, "waiting_approval", "pending", "approved")
            return True

    def reject_task(self, task_id: str, reason: str, *, now: datetime | None = None) -> bool:
        current = now or datetime.now(UTC)
        with self._transaction() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None or row["state"] != "waiting_approval":
                return False
            conn.execute(
                "UPDATE tasks SET state = 'cancelled', finished_at = ?, updated_at = ?, "
                "next_run_at = NULL WHERE id = ?",
                (iso_utc(current), iso_utc(current), task_id),
            )
            self._record_event(conn, task_id, "waiting_approval", "cancelled", reason[:300])
            return True

    def resume_task(
        self,
        task_id: str,
        *,
        allow_side_effects: bool = False,
        now: datetime | None = None,
    ) -> bool:
        """Resume an interrupted or paused task explicitly.

        Interrupted non-idempotent tasks require ``allow_side_effects=True``
        because the previous run may have applied external changes.
        """
        current = now or datetime.now(UTC)
        with self._transaction() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                return False
            if row["state"] == "interrupted":
                if not (bool(row["idempotent"]) or allow_side_effects):
                    raise ValueError(
                        "task is interrupted and may have side effects; "
                        "pass allow_side_effects=True only after reviewing the outcome"
                    )
                conn.execute(
                    "UPDATE tasks SET state = 'pending', next_run_at = ?, updated_at = ?, "
                    "cancel_requested = 0, pause_requested = 0, "
                    "resume_count = resume_count + 1 WHERE id = ?",
                    (iso_utc(current), iso_utc(current), task_id),
                )
                self._record_event(
                    conn,
                    task_id,
                    "interrupted",
                    "pending",
                    "resumed with side-effect allowance" if allow_side_effects else "resumed",
                )
                return True
            if row["state"] == "paused":
                conn.execute(
                    "UPDATE tasks SET state = 'pending', next_run_at = ?, updated_at = ?, "
                    "pause_requested = 0 WHERE id = ?",
                    (iso_utc(current), iso_utc(current), task_id),
                )
                self._record_event(conn, task_id, "paused", "pending", "resumed")
                return True
            raise ValueError(
                f"task {task_id} is {row['state']}; only interrupted or paused tasks can be resumed"
            )

    def recover_stale_running(
        self, *, lease_seconds: int = 300, now: datetime | None = None
    ) -> list[str]:
        """Mark running tasks whose lease expired as interrupted.

        This is recovery from a crash/engine shutdown, not automatic retry. The
        task must be explicitly resumed (with a side-effect allowance when
        needed) because the previous outcome is unknown.
        """
        current = now or datetime.now(UTC)
        cutoff = iso_utc(current - timedelta(seconds=max(0, lease_seconds)))
        with self._transaction() as conn:
            rows = conn.execute(
                "UPDATE tasks SET state = 'interrupted', finished_at = ?, updated_at = ?, "
                "last_error = 'interrupted: lease expired', next_run_at = NULL "
                "WHERE state = 'running' AND updated_at < ? RETURNING id",
                (iso_utc(current), iso_utc(current), cutoff),
            ).fetchall()
            for row in rows:
                self._record_event(conn, row["id"], "running", "interrupted", "lease expired")
        return [row["id"] for row in rows]


class TaskEngine:
    """Claim due tasks, run them through registered runners, and persist results."""

    def __init__(
        self,
        store: TaskStore,
        runners: dict[str, Runner],
        *,
        poll_interval: float = 1.0,
        max_concurrency: int = 2,
        now_func: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._runners = dict(runners)
        self._poll_interval = max(0.05, poll_interval)
        self._max_concurrency = max(1, max_concurrency)
        self._now = now_func or (lambda: datetime.now(UTC))
        self._loop: asyncio.Task[None] | None = None
        self._stopping: asyncio.Event | None = None
        self.errors: list[str] = []

    async def run_once(self, limit: int = 50) -> list[str]:
        now = self._now()
        due = self._store.claim_due(now, limit=min(limit, self._max_concurrency))
        if not due:
            return []
        semaphore = asyncio.Semaphore(self._max_concurrency)

        async def run_one(task: dict[str, Any]) -> None:
            async with semaphore:
                await self._execute(task)

        await asyncio.gather(*(run_one(task) for task in due))
        return [task["id"] for task in due]

    async def _execute(self, task: dict[str, Any]) -> None:
        task_id = task["id"]
        runner = self._runners.get(str(task["runner"]))
        if runner is None:
            self._store.fail_task(
                task_id,
                f"no runner configured: {task['runner']!r}",
                now=self._now(),
                retry_delay_seconds=0,
            )
            return

        token = CancelToken()
        watchdog = asyncio.create_task(self._watch_cancel(task_id, token))
        try:
            result = await asyncio.wait_for(
                runner(task, token), timeout=float(task["max_runtime_seconds"])
            )
            current = self._store.get_task(task_id)
            if current is None:
                return
            if current["state"] != "running":
                # Another actor cancelled/paused/completed it while we ran.
                return
            if token.is_cancelled() or current["cancel_requested"]:
                self._store.complete_task(task_id, "cancelled", next_run_at=None, now=self._now())
                return
            next_run = None
            if task["schedule"].get("kind") != "once":
                next_run = compute_next_run(
                    task["schedule"], self._now(), until=self._optional_until(task)
                )
            self._store.complete_task(task_id, result, next_run_at=next_run, now=self._now())
        except TimeoutError:
            # Ambiguous outcome: never auto-retry. Mark interrupted and require
            # an explicit, side-effect-aware resume.
            self._store.interrupt_task(task_id, "max runtime exceeded", now=self._now())
        except asyncio.CancelledError:
            self._store.interrupt_task(task_id, "engine stopped during run", now=self._now())
            raise
        except Exception as exc:
            if token.is_cancelled():
                self._store.complete_task(task_id, "cancelled", next_run_at=None, now=self._now())
                return
            delay = (
                min(300, 2 ** min(int(task["attempt"]), 8))
                if bool(task["retry_on_failure"])
                else None
            )
            state = self._store.fail_task(
                task_id,
                f"{type(exc).__name__}: {exc}",
                now=self._now(),
                retry_delay_seconds=delay,
            )
            if state == "pending":
                self.errors.append(f"{task_id}: scheduled retry after failure")
        finally:
            watchdog.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watchdog

    def _optional_until(self, task: dict[str, Any]) -> datetime | None:
        # `repeat_until` is stored in the schedule object so a recurring task can
        # have a hard stop without a separate column.
        raw = task["schedule"].get("until")
        return _parse_iso(str(raw)) if raw else None

    async def _watch_cancel(self, task_id: str, token: CancelToken) -> None:
        while not token.is_cancelled():
            await asyncio.sleep(0.5)
            task = self._store.get_task(task_id)
            if task is None:
                token.request()
                return
            if task["cancel_requested"]:
                token.request()
                return
            if task["state"] == "cancelled":
                token.request()
                return

    async def start(self) -> None:
        if self._loop is not None:
            return
        self._stopping = asyncio.Event()
        self._loop = asyncio.create_task(self._run_forever())

    async def _run_forever(self) -> None:
        assert self._stopping is not None
        while not self._stopping.is_set():
            try:
                await self.run_once()
            except Exception as exc:  # keep the scheduler alive across task errors
                self.errors.append(f"scheduler: {type(exc).__name__}: {exc}")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), timeout=self._poll_interval)

    async def stop(self) -> None:
        if self._stopping is not None:
            self._stopping.set()
        if self._loop is not None:
            self._loop.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._loop
            self._loop = None
