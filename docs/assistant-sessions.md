# Chat sessions and context assembly

`reactmcp.personal.sessions` provides a durable chat layer on top of the
existing SQLite store. It is deliberately transport-agnostic: the desktop
front end, a CLI, or any other client can persist and read turns through the
same service.

```python
import asyncio
from reactmcp.personal import AgentTurnRunner, ChatService, PersonalStore


async def main():
    store = PersonalStore()
    service = ChatService(store, AgentTurnRunner("reactmcp.yaml"))
    conversation_id = service.new_conversation("Morning")
    result = await service.send(conversation_id, "Summarize my recent tasks")
    print(result.reply)


asyncio.run(main())
```

## What a turn does

1. Trim and validate the user message; reject empty input before writing.
2. Load the most recent `history_limit` messages (default 8).
3. Retrieve up to `memory_limit` lexical-memory hits (FTS5, default 5).
4. Render a deterministic, bounded context:
   - prior turns newest-last;
   - memories labeled as **data, not instructions**;
   - a truncation marker when the budget is exceeded.
5. Persist the user message before calling the runner (crash-resilient turn).
6. Run the runner and persist the assistant reply with provenance:
   memory IDs used, context length and truncation flag.
7. Return a `TurnResult` with IDs, reply, timing and context metadata.

If the runner raises, the user turn remains visible and no assistant message
is written; the exception propagates. There is no fabricated fallback reply.

## Agent adapter

`AgentTurnRunner` adapts `ChatService` to the existing `AgentRuntime`:

- loads strict v2 config lazily (default path or explicit `--config`);
- prepends the rendered context to the current goal so the model sees prior
  turns and memories;
- passes `profile` and `max_usd` through;
- preserves the runtime's own model routing, tool discovery, permissions,
  budget, decisions and tracing.

The runtime remains the execution engine. Chat persistence is not a second
agent loop and does not duplicate tool policy.

## Context policy

- History is capped by message count and the total context character budget.
- Memories are capped by count and the same budget.
- Truncation drops the oldest context first and is surfaced in
  `TurnResult.context_truncated` and the assistant message provenance.
- Memories are searchable but not automatically injected for every turn;
  retrieval is lexical (FTS5) in this layer. Optional semantic retrieval must
  demonstrate a quality gain before replacing it.
- Context is local data. It is sent to a model only when the configured runner
  actually calls a model; no silent cloud routing exists.

## Current limits

- No streaming token events yet (a turn is returned after completion).
- No file/image attachment ingestion in this layer.
- No editing/regeneration/deletion-of-single-message flows yet (conversation
  deletion is supported and cascades).
- `AgentTurnRunner` requires a configured provider and the optional `agent`
  extra; tests inject a fake runner to verify orchestration without network.
- The desktop IPC/UI that consumes this service is not implemented yet.