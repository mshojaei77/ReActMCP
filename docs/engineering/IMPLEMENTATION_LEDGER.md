# ReActor Implementation Ledger

**Product:** ReActor — Think. Act. Done.
**Engine foundation:** `mshojaei77/ReActMCP` v2.0.0 (this repository)
**Delivery branch:** `feat/reactor-desktop-m1`
**Last updated:** 2026-12-26

Current build: validate providers, enforce trusted retries and budgets, connect
personal services to a native WebView2 window, exercise real workflows, package
Windows and record evidence. Sections below are historical checkpoints.

This is the single implementation ledger. `Implemented` means code exists; `Verified`
means tests/acceptance evidence exists. Never treat one as the other.

## 1. Repository audit (baseline)

### State observed

- Working tree clean; current branch `feat/reactmcp-v2-modernization`, tracking
  `origin/feat/reactmcp-v2-modernization`. Local `main` also exists.
- No tags. No open/closed PRs could be listed: `gh` is installed but its bundled
  git launcher fails with `Access is denied` on Windows. Remote refs were read
  with `git ls-remote` (no tags).
- Recent history: v2 modernization stack (MCP v2 manager, providers, decisions,
  LangGraph runtime, CLI, rebuilt Exa/Firecrawl servers, docs rewrite,
  regression tests). No uncommitted work found.
- No `AGENTS.md` in this repository (none in nearby project folders either).
- 276 offline tests pass in 25.65s (`uv run pytest -m "not network"`).
- Ruff/mypy/format were not re-run in this baseline pass; CI configuration runs
  them on Python 3.11–3.13 plus a Docker build.

### Baseline measurements (Windows, 2026-12-19)

| Metric | Baseline | Method |
| --- | ---: | --- |
| Offline test suite | 276 passed / 25.65s | `uv run pytest -m "not network" -q` |
| `reactmcp --help` cold | 0.699s | subprocess wall time (uv + venv startup included) |
| Core imports | 0.517s | `import reactmcp.core.config, mcp.manager, core.budget` |
| Agent imports | 0.565s | `import reactmcp.agents.runtime` |
| Idle engine RSS | ~5.2 MB | same interpreter, after imports |
| First useful task | not measured | needs a configured provider and MCP servers |

These are engineering baselines, not product performance claims. Hardware: Windows
host, Python 3.12 venv, Node 24 / Rust 1.78 toolchain present.

### Capability inventory (existing v2)

- Strict Pydantic v2 config (version 2), `${VAR}` expansion, legacy v1 migration.
- MCP client: stdio + Streamable HTTP, paginated discovery, per-server failure
  isolation, bounded retries, JSON tool-result extraction.
- Tool registry with built-in profiles (`web`, `research`, `scraping`, `b2b`,
  `hybrid`), custom profiles, server profiles/allowlists, `max_tools`.
- Model providers: OpenAI-compatible presets (OpenAI, OpenRouter, vLLM, Ollama,
  custom), capability checks, fallbacks, cost-tracking callback.
- Decision Intelligence Layer: `choice`/`score`/`noul`, six tasks, deterministic
  / LLM / local / Jev providers, confidence policy, JSONL telemetry.
- `CostGuard` ledger with tool pre-charges and usage post-charges.
- Permission engine, approval requests, untrusted-output envelope, redaction,
  SSRF pre-flight validation, versioned JSONL traces.
- Standalone Exa and Firecrawl MCP servers with URL validation (Firecrawl) and
  parameter validation; Docker/Glama packaging.
- CLI: `run`, `tools`, `doctor`, `migrate-config`; deprecated `main.py` shim.

### Known defects / hardening gaps identified

1. **CostGuard TOCTOU:** `charge_tool` calls `check_available()` (lock released)
   and then appends/increments under a separate lock. Concurrent charges can
   collectively exceed `max_usd`. `charge_model` is atomic.
2. **Retry duplicate side effects:** `MCPManager.call_tool` retries every
   `MCPConnectionError` for every tool, including potentially mutating tools,
   even when the failure may have occurred after execution.
3. Memory baseline not yet captured with a clean process measurement (tooling
   attempts were confounded by other Python processes); startup/import figures
   are valid.
4. SSRF is a pre-flight DNS check; DNS rebinding and redirects are not pinned or
   re-validated on every hop (documented limitation). MCP HTTP uses
   `follow_redirects=False`; Firecrawl SDK redirect handling is not configurable.
5. Live Jev calls are untested (mocked wire contract only), as documented.

## 2. Milestone status

| Milestone | Outcome | Status | Evidence / next |
| --- | --- | --- | --- |
| M0 | Stabilized and rebranded v2 foundation | **In progress** | This batch: ledger, CLI alias, atomic budget, retry safety, rebrand. Remaining: full quality-gate rerun, remaining hardening, desktop app. |
| M1 | Installable desktop application (Tauri 2 + SolidJS) | Pending | Not started. No `desktop/` directory yet; Node 24 / Rust 1.78 toolchain present. |
| M2 | Functional personalized assistant (chat, memory) | In progress | Durable chat/context/memory service verified (310 tests); desktop UI/IPC, streaming, attachments and end-to-end model run not started. |
| M3 | Persistent autonomous/proactive tasks | In progress | Durable task engine core (claims, retries, approvals, recovery) verified; scheduler integration/UI not started. |
| M4 | Consumer MCP integrations/catalog | In progress | Catalog + non-secret connection registry verified; live OAuth/connectors and app UI not started. |
| M5 | Browser and native computer use | Pending | Not started; OAuth/credentials may block live connectors. |
| M6 | ReActor Spaces (declarative widgets) | Pending | Not started. |
| M7 | Voice and multimodal | Pending | Optional deps not validated. |
| M8 | Skills and sandboxed generated tools | Pending | Wasmtime not validated. |
| M9 | Secure companion/messaging access | Pending | Requires external accounts/OAuth. |
| M10 | Performance optimization and release readiness | Pending | Baseline only. |

## 3. Implementation batches

### Batch A — M0 stabilization/rebrand (in progress)

- Requirement: atomic budget reservations; no duplicate side effects from retries;
  ReActor product identity while preserving `reactmcp`; authoritative ledger.
- Implementation:
  - `docs/engineering/IMPLEMENTATION_LEDGER.md` (this file).
  - `pyproject.toml`: add `reactor` console-script alias (package stays `reactmcp`).
  - `src/reactmcp/cli.py`: product name derived from executable (`reactor` vs
    `reactmcp`) for help/version only.
  - `src/reactmcp/core/budget.py`: make `charge_tool` check-and-charge under one
    lock (atomic reservation); keep `charge_model` atomic; document semantics.
  - `src/reactmcp/core/config.py`: add `execution.retry_mutating_tools` (default
    false).
  - `src/reactmcp/mcp/manager.py`: retry only idempotent/read-only tools by
    default; retries for mutating tools require the explicit flag.
  - `src/reactmcp/agents/runtime.py`: pass the retry policy to `MCPManager`.
  - Tests: concurrent budget charges; mutating-tool retry default/flag.
  - README/CHANGELOG: ReActor positioning, `reactor` alias, compatibility note.
- Acceptance: concurrent charges never exceed budget; mutating tools not retried
  by default and are retried only with explicit opt-in; `reactor --help` works;
  full offline suite passes.
- Test evidence: **279 passed in 20.72s** (`uv run pytest -m "not network"`),
  mypy strict clean (37 source files), ruff format/check clean. `reactor
  --version` → `reactor 2.0.0`; `reactmcp --version` remains `reactmcp 2.0.0`.
  Baseline CLI help 0.699s / ~5.2 MB RSS; import baseline 0.517s (core) and
  0.565s (agent).
- Commit: `c139d0c` (`feat(reactor): add product alias, atomic budget charges
  and safe retry policy`).

### Batch B — M2 persistence/memory foundation (verified)

- Requirement: local-first persistence for conversations, messages and personal
  memory with WAL SQLite, FTS5 search, provenance, importance/confidence,
  retention fields, export and deletion; file permissions restricted to owner.
- Implementation:
  - `src/reactmcp/personal/storage.py` — `PersonalStore`, schema migration
    (`user_version = 1`), cascades, FTS5 triggers (insert/update/delete),
    BM25 search, memory CRUD/update, export, `0600` file modes.
  - `src/reactmcp/personal/__init__.py` — public exports.
  - `tests/test_personal_storage.py` — persistence/restart, FTS search and
    snippets, memory CRUD/update/delete, restart durability, cascade delete,
    export JSON, invalid inputs, update validation.
  - `docs/personal-storage.md` — data model, API, privacy/retention limits.
- Acceptance: CRUD survives restart; FTS stays correct across updates/deletes;
  export is valid JSON; invalid roles/kinds/values are rejected; full suite,
  mypy strict and ruff pass.
- Test evidence: **287 passed in 17.11s**; mypy strict clean (39 source files);
  ruff format/check clean.
- Commit: `cbbc765` (`feat(personal): add durable task scheduling with safe
  recovery`; includes storage/memory and task-engine batches).

### Batch C — M3 persistent task engine (verified)

- Requirement: durable scheduled/recurring tasks, transactional state
  transitions, atomic claiming, bounded retries, approval gating, cooperative
  cancellation, and safe crash recovery that never auto-repeats ambiguous side
  effects.
- Implementation:
  - `src/reactmcp/personal/tasks.py` — `TaskStore` (schema v1 tasks/events,
    atomic `UPDATE ... RETURNING` claims, retry/backoff, approval, pause,
    cancel, explicit resume with side-effect guard, stale-lease recovery) and
    `TaskEngine` (registered runners, bounded concurrency, runtime cap,
    cancellation watchdog, recurring next-run computation).
  - `src/reactmcp/personal/storage.py` — added canonical `iso_utc()`.
  - `src/reactmcp/personal/__init__.py` — export task APIs.
  - `tests/test_personal_tasks.py` — once, recurring interval + until, retry
    backoff/max attempts, timeout → interrupted → explicit resume, approval
    gate, pause/cancel, atomic claim/no double execution, stale-lease recovery
    without auto-resume, daily/weekly scheduling.
  - `docs/tasks.md` — schedules, states, recovery semantics, limitations.
- Acceptance: recurring tasks chain correctly; failures retry then stop at
  max attempts; timeouts are interrupted, not retried; approval blocks execution;
  claims never duplicate; stale runs require explicit side-effect-aware resume.
  Full suite, mypy strict and ruff pass.
- Test evidence: **296 passed in 19.95s**; mypy strict clean (40 source files);
  ruff format/check clean.
- Commit: `cbbc765` (same batch as the storage/memory foundation).

### Batch D — M4 integration catalog/registry (verified)

- Requirement: a curated integration catalog (provenance, capabilities,
  permissions, auth, install method, platform/status) plus persisted connection
  configuration that stores environment-variable names only, never secrets;
  explicit trust for executable MCP servers; clear blockers for registrations
  that require external OAuth client credentials.
- Implementation:
  - `src/reactmcp/personal/integrations.py` — `Integration`/`CATALOG` (Exa,
    Firecrawl, filesystem, browser, Gmail, Google Calendar/Drive, Outlook,
    OneDrive, Telegram), `IntegrationStore` with CRUD/enable/health/disconnect
    and trust/registration guards.
  - `src/reactmcp/personal/__init__.py` — export `IntegrationStore`.
  - `tests/test_personal_integrations.py` — catalog completeness, no-secret
    storage, duplicate handling, disable/disable persistence, executable-trust
    enforcement, registration gating, health persistence and restart survival.
  - `docs/integrations.md` — catalog, trust model, secret handling and blockers.
- Acceptance: catalog entries are complete; connect rejects registration-gated
  and untrusted executable integrations; secrets are never stored; health and
  disable state survive restart; full suite/mypy/ruff pass.
- Test evidence: **302 passed in 20.16s**; mypy strict clean (41 source files);
  ruff format/check clean.
- Commit: `f03a8fe` (`feat(personal): add integration catalog and non-secret
  connection registry`).

### Batch E — M2 chat/context/memory service (verified)

- Requirement: durable multi-turn conversations, bounded deterministic context
  assembly, optional memory retrieval, persisted turns with provenance, and a
  real adapter to the existing ReAct runtime; runner failures must not fabricate
  replies and must leave a visible user turn.
- Implementation:
  - `src/reactmcp/personal/sessions.py` — `ChatService` (conversation creation,
    history, `send`), `render_context` (bounded, truncation marker, memories
    labeled as data), `TurnResult`.
  - `src/reactmcp/personal/assistant.py` — `AgentTurnRunner` lazy config/runtime
    loading, context-prepended goal, profile/budget passthrough, empty-answer
    failure.
  - `src/reactmcp/personal/__init__.py` — exports.
  - `tests/test_personal_chat.py` — multi-turn history/memory provenance,
    context truncation/limit, runner failure leaves no assistant reply, empty
    input, conversation delete cascade, runtime prompt composition, empty-answer
    failure.
  - `docs/assistant-sessions.md` — turn flow, context policy, adapter and limits.
- Acceptance: turns persist across calls; prior turns/memory influence context;
  bounded context never silently exceeds budget; failures are visible; the
  runtime adapter composes context correctly. Full suite/mypy/ruff pass.
- Test evidence: **310 passed in 19.31s**; mypy strict clean (43 source files);
  ruff format/check clean.
- Commit: `3103ed4` (`feat(personal): add durable chat sessions with bounded
  memory context`).

## 4. External blockers / notes

- `gh` PR/issue listing is broken by a bundled-git permission error; use
  `git ls-remote`/direct API alternatives if needed.
- Tauri packaging, OAuth credentials, model downloads and live third-party
  services are external prerequisites and are not claimed as working.
- No installer, release artifact or deployment has been produced.

## 5. Definition of done reminders

- Existing ReActMCP functionality must remain operational.
- No fake integrations, fabricated benchmarks or simulated production success.
- Every milestone needs code + tests + docs + measurable acceptance evidence.
- When context is compacted, continue from this ledger, not from a plan.
