# Personal storage and memory

ReActor keeps personal state on the local filesystem by default in a single
SQLite database using WAL mode. There is no database server, container or cloud
dependency.

- Linux: `~/.local/share/ReActor/reactor.db`
- macOS: `~/Library/Application Support/ReActor/reactor.db`
- Windows: `%LOCALAPPDATA%\ReActor\reactor.db`
- Override with `REACTOR_DATA_DIR`.

The database file is created with mode `0600` where the operating system
supports it. Exports are also written `0600`.

## Data model

### Conversations and messages

- `conversations`: id, optional title, created/updated timestamps.
- `messages`: id, conversation (cascade delete), role (`system`, `user`,
  `assistant`, `tool`), content, provenance JSON, timestamp.
- `messages_fts`: FTS5 index (unicode61) kept current by triggers, including
  updates and deletes. Search returns BM25-ranked snippets.

### Memory

Memory records support five kinds: `fact`, `preference`, `episode`,
`procedure` and `prospective`.

- Provenance: `source`, optional `context`, optional `metadata` JSON.
- Importance and confidence are stored explicitly (0–1).
- `retention_until` can mark a record for expiry; application code is
  responsible for honoring it (scheduler work is a later milestone).
- `deleted_at` supports soft-delete inspection; `delete_memory` performs a hard
  delete and removes the FTS entry.
- Records include created/updated timestamps and `last_retrieved_at` can be
  maintained by future retrieval flows.

## API (Python)

```python
from reactmcp.personal import PersonalStore

with PersonalStore() as store:
    conversation_id = store.create_conversation("Morning plan")
    store.add_message(conversation_id, "user", "Remind me about the invoice")

    memory_id = store.add_memory(
        "fact",
        "The user is behind on the invoice",
        importance=0.8,
        metadata={"source": "conversation"},
    )

    hits = store.search_memories("invoice")
    messages = store.search_conversations("remind")
    export = store.export("backup.json")  # also writes a 0600 JSON file
    store.delete_memory(memory_id)
```

Methods: `create_conversation`, `add_message`, `get_conversation`,
`list_conversations`, `list_messages`, `delete_conversation`,
`search_conversations`, `add_memory`, `list_memories`, `search_memories`,
`update_memory`, `delete_memory`, `export`, `close`.

## Privacy, deletion and retention

- Conversations and memories are local by default. Nothing is transmitted by
  this storage layer.
- `export` is a plain JSON backup and includes non-deleted conversations and
  all memory rows (including deleted rows' current state, if present). Treat
  export files as sensitive.
- Deletion is explicit. There is no automatic retention job yet; when the
  scheduler is added, `retention_until` should be enforced before inference or
  display.
- The model/agent layer must not persist tool results or secrets into memory
  without user-visible provenance and a reason. Storage itself does not inspect
  content for secrets.

## Current limitations

- Retrieval is lexical (FTS5). Semantic retrieval via `sqlite-vec`/FastEmbed is
  intentionally not enabled until it demonstrates retrieval-quality and
  performance benefits.
- Prospective memories are stored, but scheduling/delivery is not implemented.
- No encryption at rest beyond OS permissions. Full-disk or OS-native encrypted
  storage is the user's responsibility unless a future version adds a vault.
- Concurrent access is supported for a single user via WAL and a locking write
  path; the store is not designed as a shared multi-user server.