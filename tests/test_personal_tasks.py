"""Persistent task scheduling, retries, approvals and safe recovery."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from reactmcp.personal import TaskEngine, TaskStore, compute_next_run

UTC = UTC
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def make_store(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path / "tasks.db")


def once_at(at: datetime) -> dict:
    return {"kind": "once", "at": at.isoformat()}


async def test_once_task_runs_and_completes(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    calls: list[str] = []

    async def runner(task: dict, token: object) -> str:
        calls.append(task["prompt"])
        return "done"

    task_id = store.create_task(
        prompt="write the report",
        schedule=once_at(NOW),
        runner="echo",
        now=NOW,
    )
    engine = TaskEngine(store, {"echo": runner}, now_func=clock_single(NOW))

    assert await engine.run_once() == [task_id]
    task = store.get_task(task_id)
    assert task is not None
    assert task["state"] == "completed"
    assert task["last_result"] == "done"
    assert task["attempt"] == 1
    assert calls == ["write the report"]
    events = store.list_task_events(task_id)
    assert [e["to_state"] for e in events][-1] == "completed"
    store.close()


def clock_single(now: datetime) -> Callable[[], datetime]:
    return lambda: now


async def test_recurring_interval_schedules_next_run_and_respects_until(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    clock = Clock(NOW)

    async def runner(task: dict, token: object) -> str:
        return "ok"

    schedule = {
        "kind": "interval",
        "anchor": NOW.isoformat(),
        "interval_seconds": 60,
        "until": (NOW + timedelta(seconds=150)).isoformat(),
    }
    task_id = store.create_task(prompt="poll", schedule=schedule, runner="echo", now=NOW)
    engine = TaskEngine(store, {"echo": runner}, now_func=clock, max_concurrency=1)

    clock.advance(60)
    assert await engine.run_once() == [task_id]
    task = store.get_task(task_id)
    assert task is not None
    assert task["state"] == "pending"
    assert datetime.fromisoformat(task["next_run_at"]) == NOW + timedelta(seconds=120)

    clock.advance(60)
    assert await engine.run_once() == [task_id]
    task = store.get_task(task_id)
    assert task is not None
    assert task["state"] == "completed"
    assert task["next_run_at"] is None
    store.close()


async def test_failures_retry_with_backoff_then_stop_at_max_attempts(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    clock = Clock(NOW)
    attempts: list[int] = []

    async def runner(task: dict, token: object) -> str:
        attempts.append(task["attempt"])
        raise RuntimeError("provider down")

    task_id = store.create_task(
        prompt="flaky",
        schedule=once_at(NOW),
        runner="echo",
        max_attempts=2,
        now=NOW,
    )
    engine = TaskEngine(store, {"echo": runner}, now_func=clock)

    assert await engine.run_once() == [task_id]
    task = store.get_task(task_id)
    assert task is not None
    assert task["state"] == "pending"
    assert task["attempt"] == 1
    assert datetime.fromisoformat(task["next_run_at"]) == NOW + timedelta(seconds=2)

    # Too early: the retry must not run.
    clock.advance(1)
    assert await engine.run_once() == []

    clock.advance(2)  # now at the retry due time
    assert await engine.run_once() == [task_id]
    task = store.get_task(task_id)
    assert task is not None
    assert task["state"] == "failed"
    assert task["attempt"] == 2
    assert "provider down" in (task["last_error"] or "")
    assert attempts == [1, 2]
    store.close()


async def test_timeout_interrupted_and_resume_requires_explicit_decision(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    clock = Clock(NOW)

    async def slow_runner(task: dict, token: object) -> str:
        await asyncio.sleep(5)
        return "late"

    task_id = store.create_task(
        prompt="slow",
        schedule=once_at(NOW),
        runner="echo",
        max_runtime_seconds=0.05,
        now=NOW,
    )
    engine = TaskEngine(store, {"echo": slow_runner}, now_func=clock)
    assert await engine.run_once() == [task_id]

    task = store.get_task(task_id)
    assert task is not None
    assert task["state"] == "interrupted"
    assert task["next_run_at"] is None

    # Not idempotent: implicit resume must be refused.
    with pytest.raises(ValueError, match="side effects"):
        store.resume_task(task_id, now=clock())

    assert store.resume_task(task_id, allow_side_effects=True, now=clock()) is True
    task = store.get_task(task_id)
    assert task is not None and task["state"] == "pending"

    async def fast_runner(task: dict, token: asyncio.Task) -> str:
        return "resumed"

    engine._runners["echo"] = fast_runner
    assert await engine.run_once() == [task_id]
    task = store.get_task(task_id)
    assert task is not None and task["state"] == "completed"
    store.close()


async def test_approval_gate_blocks_until_approved(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    clock = Clock(NOW)
    calls: list[str] = []

    async def runner(task: dict, token: object) -> str:
        calls.append(task["prompt"])
        return "ok"

    task_id = store.create_task(
        prompt="send email",
        schedule=once_at(NOW),
        runner="echo",
        requires_approval=True,
        now=NOW,
    )
    engine = TaskEngine(store, {"echo": runner}, now_func=clock)

    assert store.get_task(task_id)["state"] == "waiting_approval"
    assert await engine.run_once() == []
    assert calls == []

    assert store.approve_task(task_id, now=clock()) is True
    assert await engine.run_once() == [task_id]
    assert calls == ["send email"]
    assert store.get_task(task_id)["state"] == "completed"
    store.close()


async def test_pause_and_cancel_pending_tasks(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    clock = Clock(NOW)
    calls: list[str] = []

    async def runner(task: dict, token: object) -> str:
        calls.append(task["prompt"])
        return "ok"

    paused_id = store.create_task(prompt="pause me", schedule=once_at(NOW), runner="echo", now=NOW)
    cancelled_id = store.create_task(
        prompt="cancel me", schedule=once_at(NOW), runner="echo", now=NOW
    )
    engine = TaskEngine(store, {"echo": runner}, now_func=clock)

    assert store.pause_task(paused_id, "maintenance", now=clock()) is True
    assert store.get_task(paused_id)["state"] == "paused"
    assert store.cancel_task(cancelled_id, "no longer needed", now=clock()) is True
    assert store.get_task(cancelled_id)["state"] == "cancelled"
    assert await engine.run_once() == []
    assert calls == []

    assert store.resume_task(paused_id, now=clock()) is True
    assert await engine.run_once() == [paused_id]
    assert calls == ["pause me"]
    store.close()


async def test_claim_is_atomic_and_does_not_double_execute(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    for index in range(3):
        store.create_task(
            prompt=f"task {index}",
            schedule=once_at(NOW),
            runner="echo",
            now=NOW,
        )

    first = store.claim_due(NOW, limit=2)
    second = store.claim_due(NOW, limit=2)
    assert len(first) == 2
    assert len(second) == 1
    assert {task["id"] for task in first}.isdisjoint({task["id"] for task in second})
    assert len({task["id"] for task in first + second}) == 3
    store.close()


async def test_recover_stale_running_marks_interrupted_without_auto_resume(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    clock = Clock(NOW)
    calls: list[str] = []

    async def runner(task: dict, token: object) -> str:
        calls.append(task["prompt"])
        return "ok"

    task_id = store.create_task(prompt="orphan", schedule=once_at(NOW), runner="echo", now=NOW)
    assert len(store.claim_due(NOW, limit=1)) == 1

    # Simulate a crash: leave the row running with an old lease timestamp.
    with store._transaction() as conn:
        conn.execute(
            "UPDATE tasks SET updated_at = ? WHERE id = ?",
            ((NOW - timedelta(hours=2)).isoformat(), task_id),
        )

    assert store.recover_stale_running(lease_seconds=300, now=clock()) == [task_id]
    task = store.get_task(task_id)
    assert task is not None
    assert task["state"] == "interrupted"

    engine = TaskEngine(store, {"echo": runner}, now_func=clock)
    assert await engine.run_once() == []
    assert calls == []

    with pytest.raises(ValueError, match="side effects"):
        store.resume_task(task_id, now=clock())
    assert store.resume_task(task_id, allow_side_effects=True, now=clock()) is True
    assert await engine.run_once() == [task_id]
    assert calls == ["orphan"]
    store.close()


def test_compute_next_run_daily_and_weekly() -> None:
    daily = compute_next_run(
        {"kind": "daily", "at": "08:30", "timezone": "UTC"},
        datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
    )
    assert daily == datetime(2026, 1, 2, 8, 30, tzinfo=UTC)

    weekly = compute_next_run(
        {"kind": "weekly", "at": "09:00", "weekday": 0, "timezone": "UTC"},
        datetime(2026, 1, 2, 12, 0, tzinfo=UTC),  # Friday
    )
    assert weekly == datetime(2026, 1, 5, 9, 0, tzinfo=UTC)  # Monday

    once = compute_next_run(
        {"kind": "once", "at": NOW.isoformat()},
        NOW + timedelta(seconds=1),
    )
    assert once is None
