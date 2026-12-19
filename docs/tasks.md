# Persistent tasks and scheduling

ReActor can persist scheduled and autonomous tasks in the same local SQLite
database as conversations and memories. No queue server, container or cloud
service is required.

```python
import asyncio
from datetime import datetime, timezone
from reactmcp.personal import TaskStore, TaskEngine


async def main():
    store = TaskStore()  # default local data directory
    task_id = store.create_task(
        prompt="Summarize overnight changes",
        schedule={
            "kind": "interval",
            "anchor": datetime.now(timezone.utc).isoformat(),
            "interval_seconds": 3600,
        },
        runner="agent",
    )

    async def run_agent(task, token):
        # Replace with the real agent/connector invocation.
        return "summary"

    engine = TaskEngine(store, {"agent": run_agent})
    await engine.start()
    try:
        await asyncio.sleep(3600)
    finally:
        await engine.stop()


asyncio.run(main())
```

## Schedules

- `once`: `{"kind": "once", "at": "<ISO timestamp>"}`.
- `interval`: `{"kind": "interval", "anchor": "<ISO timestamp>",
  "interval_seconds": 3600, "until": "<optional ISO timestamp>"}`.
- `daily`: `{"kind": "daily", "at": "08:30", "timezone": "Europe/Berlin"}`.
- `weekly`: `{"kind": "weekly", "at": "09:00", "weekday": 0, "timezone": "..."}`
  (Monday = 0).

Times are stored in UTC; `timezone` is an IANA name (`UTC` is built in without
requiring system tzdata). DST behavior uses the IANA rules for local wall times.
There is no cron syntax yet; use interval/daily/weekly or compose schedules in
application code.

## Lifecycle

`pending → running → completed | failed | interrupted`
`pending → paused → pending`, `waiting_approval → pending | cancelled`,
`failed → pending` (explicit retry logic) or terminal `cancelled`.

- **pending** — waiting for its next run.
- **running** — claimed by an engine; only one claim per task at a time.
- **waiting_approval** — blocked until `approve_task()`; `reject_task()` cancels.
- **paused** — not scheduled; resume makes it pending immediately.
- **completed** — terminal; recurring tasks move back to pending with a new
  `next_run_at`.
- **failed** — terminal unless the retry path schedules a new pending run.
- **cancelled** — terminal.
- **interrupted** — the run stopped ambiguously (timeout/crash/engine shutdown).
  It is **not** automatically retried.

Claims use one atomic `UPDATE ... RETURNING` so two workers cannot execute the
same due task. Retries use exponential backoff (`2^attempt`, capped at 300s)
and stop at `max_attempts`. Set `retry_on_failure=False` for non-retryable work.

## Approval and cancellation

- `requires_approval=True` creates a task in `waiting_approval`; approval is an
  explicit local decision, never inferred by the model.
- `cancel_task()` cancels pending/waiting/paused tasks. For a running task it
  sets a cancellation request and the engine's watchdog signals the runner's
  `CancelToken`; cooperative runners should check `token.is_cancelled()` and
  avoid irreversible side effects once cancellation is observed.
- `pause_task()` applies to pending/waiting tasks immediately. A running task
  is not forcibly stopped; the engine finishes the current execution (or uses
  cancellation), then the task can be paused/resumed from its next state.
  Forcibly stopping a run mid-side-effect is intentionally avoided.

## Crash recovery and ambiguous outcomes

`recover_stale_running(lease_seconds=...)` marks `running` rows whose lease
expired as `interrupted`. This is recovery, not automatic retry. Resume is
explicit:

```python
store.resume_task(task_id)  # allowed only if idempotent
store.resume_task(task_id, allow_side_effects=True)  # explicit review
```

Non-idempotent interrupted tasks refuse a bare resume because the previous run
may have sent an email, moved a file, or made a purchase. This is intentional:
ReActor will not silently duplicate external side effects.

## Engine

`TaskEngine` claims due tasks, runs them through registered named runners with a
bounded concurrency (default 2), enforces a per-run `max_runtime_seconds`, and
records results/events. Runners receive the task dictionary and a
`CancelToken`. Use `engine.start()`/`stop()` for a background loop or call
`await engine.run_once()` for controlled, test-friendly execution.

## Limitations

- No cron expressions, webhooks/calendar triggers, or distributed locking across
  machines; scheduling is local and requires the application/engine running.
- A sleeping/off computer cannot execute scheduled work. Missed runs are not
  automatically replayed; the next schedule wins.
- Running-task pause is not a hard stop (see above).
- No per-task user-visible notification channel yet; `task_events` provides an
  audit history for the UI to consume.
- Runners are responsible for their own timeouts/cleanup beyond the engine's
  runtime cap and for honoring cancellation cooperatively.