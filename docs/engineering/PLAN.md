# ReActor production development plan

**ReActor · Think. Act. Done.** A local-first, open-source personal AI assistant built on ReActMCP. Less chatting. More doing.

This document defines the target behavior and acceptance criteria. [AGENTS.md](../../AGENTS.md) governs execution. [IMPLEMENTATION_LEDGER.md](IMPLEMENTATION_LEDGER.md) is the authoritative record of implementation, verification and blockers. Use the M1–M12 numbering below for new work. Earlier roadmap numbers belong to their dated batches. Requirements here do not imply that a feature ships today.

The release journey starts with a Windows installation. A user connects a model, researches a topic, inspects primary sources, approves a Markdown note, schedules a follow-up and reopens the app to find the conversation, memory, artifact and task history. Build each journey through its real consumer. Start the chat UI in M2–M3, add controls with each service and use M10 for integrated refinement. Apply M11 safeguards from the first change.

## Architecture and ownership

| Boundary | Owns | Contract |
|---|---|---|
| SolidJS, TypeScript, Vite, Tailwind and Kobalte in `desktop/src` | Six workspaces, accessible controls, rendering and pending UI state | Call typed Tauri commands, subscribe before sending, reconcile persisted state after reconnect. No provider credentials or arbitrary native access. |
| Tauri 2 and Rust in `desktop/src-tauri` | Native window, WebView2, dialogs, tray, OS notifications, sidecar supervision | One managed child per user data directory. Route bounded messages and reject untrusted origins. |
| Python in `src/reactmcp/desktop` | Protocol validation, dispatcher, execution registry, settings, service startup and shutdown | Expose named operations over private pipes. Resolve opaque resource IDs and credentials in the backend. |
| `personal/` | `ChatService`, `AgentTurnRunner`, `PersonalStore`, `TaskStore`, `TaskEngine`, `IntegrationStore` | Own durable state, context selection, schedules and connections. Chat and tasks invoke the same engine. |
| `agents/`, `core/`, `mcp/` | `AgentRuntime.run`, LangGraph loop, discovery, registry, `ToolInvoker`, `PermissionEngine`, `CostGuard` | One run owns resources, approvals, budget, cancellation, limits and terminal outcome. Both CLIs and desktop share enforcement. |
| `providers/models/`, `decisions/`, `observability/`, `servers/` | Provider adapters, validated decisions, redacted traces and standalone MCP tools | Normalize capabilities, usage, errors and source evidence. Decisions can restrict an action, never authorize one. |

Keep v2 YAML/JSON and `reactor` / `reactmcp` compatible. Keep optional desktop dependencies out of the base CLI. The [engine architecture](../architecture.md) describes the run loop. SQLite belongs to personal services. The [configuration guide](../configuration.md), [task guide](../tasks.md) and [security guide](../security.md) describe existing interfaces. Resolve stale guidance against current source and this target when changing a contract.

## M1 — ReAct engine hardening

**Depends on** the existing typed configuration, runtime, MCP manager and CLI regression fixtures.

- Validate goal, model, profile, finite nonnegative rates and positive limits before starting. Maintain a run-wide deadline across discovery, decisions, model calls, tools, approvals and cleanup. Bound steps, tokens, tool calls, output bytes and repeated canonical tool/argument fingerprints, including parallel calls.
- Retain one [LangChain agent](https://docs.langchain.com/oss/python/langchain/agents) backed by LangGraph. Enforce schema, local policy, risk escalation, approval and atomic cost reservation before dispatch. Align transport and decision recovery under one shared retry allowance. Count physical attempts separately from logical operations.
- Deny unsafe automatic retries after disconnect or timeout. Retry only transient, locally verified safe operations within budget. Honor bounded Retry-After or jittered backoff and cancellation. An explicit legacy retry option must never silently enable desktop mutation replay.
- Preserve `ok`, `needs_review`, `max_steps`, `budget_exceeded` and `error` in the public run result. Preserve cancellation separately at the caller boundary. Surface failed discovery, failed tools, blocked actions and insufficient evidence in the final summary. Do not persist a blank or failed turn as successful work.
- Close MCP transports in reverse acquisition order on the owning async task. Flush the final usage snapshot and close traces even on failure.

**Accept when** both CLIs and Python callers work, concurrent reservations cannot overspend known tool costs, a connection drop after a write causes one dispatch, repeated calls stop and failed tools leave a visible incomplete result. Cover timeout, malformed schema, cancellation, unpriced usage and partial discovery.

## M2 — Tauri 2 / Rust desktop host

**Depends on** the checked-in host sources, compatible Rust/MSVC, Node/pnpm, WebView2 and a resolvable Python entrypoint. Validate the existing scaffold before changing the stack.

- Build the native shell and an initial conversation view. Wire `rpc` and `shutdown_backend` to the registered Rust commands. Load only bundled assets in release builds. Limit [Tauri capabilities](https://v2.tauri.app/security/capabilities/) to the intended window and commands.
- Use the selected development interpreter in source builds and a verified [bundled sidecar](https://v2.tauri.app/develop/sidecar/) relative to installation resources in production. Never rely on the current working directory, a system Python or a shell command string.
- Give one supervisor ownership of the child. Drain stdout and restricted stderr concurrently, serialize writes, bound the pending map, check the handshake before publishing readiness and fail pending requests on EOF. Drop events from outdated child generations.
- On unexpected exit, show disconnected state and retry startup at most three times with increasing delay. Re-handshake and reload durable state. Never resubmit pending work. On quit, reject new work, send shutdown while the control channel is open, close stdin, await exit and reap only the owned child if grace expires.

**Accept when** debug and release builds launch a real window and backend, reject a mismatched protocol, recover from a controlled crash and quit without orphan processes. Verify missing resources, stderr pressure, concurrent launch and repeated startup failure.

## M3 — Versioned JSON-RPC IPC and streaming chat

**Depends on** M1–M2, the existing desktop protocol, `ChatService`, `AgentTurnRunner` and one configured model. Implement the contract below incrementally as M4–M9 add methods.

### Wire contract

The existing v1 newline-delimited protocol uses `protocol_version: 1`, `type`, string IDs, `method` and `params`, response `result` or structured `error`, and event `event` / `payload` / `timestamp`. Its envelope differs from [JSON-RPC 2.0](https://www.jsonrpc.org/specification). Preserve v1 for existing callers. Introduce strict JSON-RPC 2.0 as negotiated ReActor protocol v2, using one dispatcher and shared payload schemas. Do not silently reinterpret v1 frames.

- Use UTF-8, one JSON object per line, maximum 1,000,000 bytes including delimiter. Enforce bounds before decoding on both ends. Reject batches, unknown fields, wrong types, duplicates in flight and invalid versions. Reserve stdout for frames. Page large reads and use attachment IDs instead of raw files.
- Start in v1 with `system.hello`. New peers advertise supported versions in params. The response includes selected protocol, backend version, message limit and actual capabilities. Switch only after mutual selection. A v1-only peer stays on v1 with unsupported controls disabled. Reject incompatible major versions before exposing services.
- Each v2 request has `jsonrpc: "2.0"`, a unique nonempty string `id`, allowlisted method and object params. Exactly one reply echoes that ID with either result or error. Server events are notifications without request IDs. Use `params.request_id` for their originating request. Global health events may omit it.
- Generate an `execution_id` before sending chat so cancellation works immediately. Keep it separate from request ID, durable `conversation_id`, `task_id`, per-attempt `run_id`, `tool_call_id` and single-use `approval_id`. Each execution event carries execution ID, monotonic `seq`, UTC timestamp and relevant resource IDs. Map v1 event correlation to its existing optional `id`. Ignore duplicates and reload state on gaps.
- `chat.send` remains pending while deltas arrive. Emit one terminal chat event before the final reply. Success returns conversation and message IDs, reply, execution ID, elapsed time, context truncation, provenance and run summary. On loss of transport, classify the outcome as unknown until reconciled by ID. Store a durable turn key to prevent duplicate work after reconnect.

Example v2 exchange, abbreviated to show correlation across a separate cancellation request.

```jsonl
{"jsonrpc":"2.0","id":"r1","method":"chat.send","params":{"execution_id":"e1","text":"Plan my day","include_memory":false}}
{"jsonrpc":"2.0","method":"chat.started","params":{"request_id":"r1","execution_id":"e1","conversation_id":"c1","seq":1,"timestamp":"2026-12-26T08:00:00Z"}}
{"jsonrpc":"2.0","method":"chat.delta","params":{"request_id":"r1","execution_id":"e1","seq":2,"timestamp":"2026-12-26T08:00:01Z","text":"Start with"}}
{"jsonrpc":"2.0","id":"r2","method":"chat.cancel","params":{"execution_id":"e1"}}
{"jsonrpc":"2.0","id":"r2","result":{"execution_id":"e1","cancelled":true}}
{"jsonrpc":"2.0","method":"chat.cancelled","params":{"request_id":"r1","execution_id":"e1","seq":3,"timestamp":"2026-12-26T08:00:02Z"}}
{"jsonrpc":"2.0","id":"r1","error":{"code":-32001,"message":"Generation stopped","data":{"code":"CANCELLED","retryable":false,"execution_id":"e1"}}}
```

### Methods and events

The following is the target registry. Each handler validates its own parameters. Mutations return resulting IDs and state, lists return bounded records and pagination information, tests return observed status, latency and safe diagnostics.

| Methods | Inputs and behavior |
|---|---|
| `system.hello`, `system.health`, `system.shutdown` | Negotiate features, report actual readiness, drain and stop. |
| `chat.send`, `chat.cancel`, `chat.history`, `chat.regenerate` | Text, optional conversation, profile, attachment IDs and memory flag. Cancel by execution ID. Page by conversation. Regenerate from a message with a fresh execution and no automatic replay of writes. |
| `chat.conversations.list`, `chat.conversations.search`, `chat.conversations.rename`, `chat.conversations.archive`, `chat.conversations.delete` | Filter by query/archive flag. Mutate by ID with title, archive flag or confirmed deletion. |
| `settings.get`, `settings.update`, `provider.list`, `provider.status`, `provider.save`, `provider.discover`, `provider.test` | Validated preferences and profile IDs, endpoint, model, capability and budget fields. Return credential presence only. Use a protected native credential prompt. |
| `activity.list`, `activity.get`, `approval.respond` | List or inspect redacted runs. Resolve an active approval by execution ID, approval ID and allow-once or deny decision. |
| `memory.list`, `memory.search`, `memory.add`, `memory.update`, `memory.delete` | Query, kind, bounded content, provenance, retention and record ID as applicable. |
| `task.create`, `task.list`, `task.get`, `task.history`, `task.approve`, `task.reject`, `task.pause`, `task.resume`, `task.retry`, `task.cancel` | Prompt, schedule, profile and limits on create. Subsequent transitions require task ID, current state and review where necessary. |
| `integrations.catalog`, `integrations.connections`, `integrations.connect`, `integrations.test`, `integrations.tools`, `integrations.permissions`, `integrations.set_enabled`, `integrations.disconnect` | Connection ID, validated transport, credential reference, trust and scoped rules. Distinguish enabled state from whether an update succeeded. |
| `files.attach`, `files.inspect`, `files.search`, `artifacts.create`, `artifacts.export`, `data.export`, `data.import`, `backup.create`, `backup.restore` | Native selection grants, document IDs, workspace-relative targets, validated formats and confirmed changes. Return verified references or a review summary. |

Emit `system.ready`, `system.health_changed`, `system.error`, `chat.started`, `chat.activity`, `chat.delta`, then one of `chat.completed`, `chat.failed`, `chat.cancelled`. Within a run emit `model.selected`, `tools.discovered`, `tool.started`, `tool.completed`, `tool.failed`, `approval.requested`, `approval.resolved`, `execution.retrying`, `usage.updated` and `execution.completed` with final status. Use `task.state_changed` and `artifact.created` after durable changes. Coalesce text deltas under backpressure without losing terminal events.

Only the execution owner registers and removes its task. Reject duplicate active execution IDs. Cancel requests look up the owner, signal cancellation and acknowledge whether accepted. A repeated or late cancellation returns false. Cancel pending approvals, close upstream streams, stop new dispatches and preserve partial output separately. A remote write already submitted may require manual reconciliation.

Use JSON-RPC codes -32700, -32600, -32601, -32602 and -32603 for parse, invalid request, method, parameters and internal errors. Use a null ID when uncorrelatable. Reserve -32001 through -32009 respectively for cancellation, timeout, credentials, rate limit, denial, budget, provider, tool and conflict. Include stable string `data.code`, retryability, safe next action and applicable IDs. Map v1 string errors without exposing exception bodies. Close oversized streams safely and fail pending callers.

**Accept when** Python and Rust exchange real frames, the desktop renders genuine deltas before completion, failure leaves a visible user turn, and restart restores the final answer. Test interleaved streams, malformed frames, duplicate IDs, cancellation during approval, EOF and a slow response beyond the original 30-second RPC timeout. Never expose private reasoning or raw model internals.

## M4 — MCP execution, activity events and approvals

**Depends on** M1 and M3. Use the existing [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk), `MCPManager`, registry, invoker and tracer. Keep desktop IPC separate from the MCP wire protocol.

- Connect enabled, approved stdio and Streamable HTTP servers. Initialize, negotiate capabilities, page discovery with cursor and count limits, validate schemas and isolate per-server failures. Apply server profiles, allowlists, profile exclusions and maximum tool count. Preserve canonical server/tool identity through model-name disambiguation.
- Treat descriptions, [tool annotations](https://modelcontextprotocol.io/specification/2026-07-28/server/tools), results, errors and embedded resources as untrusted. Only explicit local classifications or trusted server hints can reduce restrictions. Validate arguments without remote schema fetches. Keep deny rules authoritative. Require approval for sensitive reads, disclosure, writes, executable connections and expensive jobs.
- Bind approval to the current user, run, tool, normalized arguments, target, cost, expiry and policy revision. Show a redacted preview, affected resources, reason, cost uncertainty and Allow once / Deny. Any changed argument requires new approval. Deny missing handlers, stale responses, double use and expired requests. Record decisions before dispatch.
- Emit observable stages, tool IDs, redacted result summaries, source references, durations, attempts and costs. Preserve error status in bounded untrusted envelopes. Never include chain-of-thought, secrets or unrestricted document bodies.

**Accept when** a desktop run discovers and invokes multiple real tools, shows their actual outcomes and continues safely after one server fails. Verify no dispatch before consent, exactly one approved action, denial, forged read-only claims, duplicate responses and malformed tool output.

## M5 — Exa, Firecrawl and Jina research orchestration

**Depends on** M4, independently configured credentials and a tool-capable profile. Extend existing standalone servers. Add Jina as a separately selectable Reader tool.

| Integration | Request and validation | Failure behavior |
|---|---|---|
| [Exa Search](https://docs.exa.ai/reference/search) | Use `EXA_API_KEY` with the SDK or authenticated search endpoint. Bound query count, results and text. Preserve ranking, original URL, title, optional date and excerpts. | Distinguish empty results, missing fields, quota and transport errors. Narrow queries within budget. |
| [Firecrawl](https://docs.firecrawl.dev/api-reference/endpoint/scrape) | Use `FIRECRAWL_API_KEY` and validated public URLs. Request main-content Markdown and metadata. Support schema extraction and separately approved bounded crawl jobs with ID and status. | Validate content and job IDs. Poll within deadline. Never restart an ambiguous job or count a queued job as extracted content. |
| [Jina Reader](https://jina.ai/reader/) | Use `JINA_API_KEY` and the Reader endpoint for an approved URL with JSON output. Validate returned title, source and usable content. | Surface unreadable, blocked, oversized or empty responses. Use another extractor only when permitted and identify the change. |

Plan focused queries, deduplicate canonical URLs, prefer primary sources and compare publication dates with event dates. Keep the original URL, retrieval time, provider, extraction status, excerpts, truncation and source ID. Link claims to retrieved passages. Identify snippet-only evidence, contradictions and missing metadata. Do not treat generated URLs or text from a failed fetch as evidence.

**Accept when** S02–S04 show real search results, original page reads and citations verified against content. Test a failed extractor with permitted and prohibited alternatives, duplicate pages, embedded instructions, empty results and exhausted quotas.

## M6 — Model management and OpenRouter Decisions / Jev integration

**Depends on** M1, M3 and M4. Extend the existing model factory and `DecisionEngine`. Save profile identity, endpoint, model, credential reference, capabilities, generation limits, pricing source and last test outcome. Do not require YAML editing for normal setup.

### Configuration and capability contract

Use one backend resolver for desktop, background workers and CLI configuration. Preserve existing explicit CLI/config selections. Resolve named credentials from the selected profile's secure reference or its designated environment variable. In development load the repository's ignored `.env` without overriding process values. Installed builds use an application-owned configuration location and OS vault, never an arbitrary working-directory file. Pass only needed variables to each subprocess.

- Map `AI_PROVIDER=compatible`, `AI_BASE_URL`, `AI_API_KEY`, `AI_DEFAULT_MODEL` to an explicit compatible profile. The target OpenRouter model is `deepseek/deepseek-v4.1-flash-1214`. Retain legacy provider-specific env names for existing profiles. Never redirect a key to another endpoint after editing a profile without explicit rebinding.
- Resolve `DECISION_PROVIDER=openrouter`, `DECISION_BASE_URL`, `DECISION_API_KEY`, `DECISION_DEFAULT_MODEL` independently. Target `perplexity/pplx-decider-flash-v1.3:free`. Keep Jev's `TYPESAFE_API_KEY` separate. Never infer one account's credentials from another.
- Track unknown, advertised, verified and unsupported per endpoint/model/capability, with timestamp and last error. Invalidate on profile change. Discovery is advisory. Verify with a bounded completion, actual deltas, harmless tool call and schema-validated output where supported. Disable unsupported modes and explain unavailable dependencies.

| Profile | Adapter and capability check |
|---|---|
| OpenRouter | Use the configured base URL, [model metadata](https://openrouter.ai/docs/api/api-reference/models/get-models) and [streaming](https://openrouter.ai/docs/api/reference/streaming). Assemble indexed tool-call fragments before validation. Check final usage, reported cost, finish reason and in-stream errors. |
| OpenAI | Preserve the existing compatible chat path. Verify [function calling](https://platform.openai.com/docs/guides/function-calling), schema support and usage for the selected model. |
| Anthropic | Implement a [Messages adapter](https://platform.claude.com/docs/en/api/messages/create) for system instructions, content blocks, tool-use IDs, results, streaming and usage. |
| Gemini | Map [function declarations, calls and responses](https://ai.google.dev/gemini-api/docs/function-calling), preserve required provider state and normalize usage and safety stops. |
| Ollama | Discover [installed models](https://docs.ollama.com/api/tags), probe the chosen local model and report missing runtime or weights. Never initiate downloads automatically. |
| vLLM and custom | Check the configured [compatible endpoint](https://docs.vllm.ai/en/latest/serving/openai_compatible_server/) and model list where supported. Permit explicit model entry, validate tool parser and streaming support, allow local-only operation. |

### Decision and spending policy

- Keep deterministic handling for ordinary chat, simple choices, permission enforcement and hard limits. For ambiguous classification, selection among permitted candidates or evidence evaluation, opt into [OpenRouter Decisions](https://openrouter.ai/docs/guides/features/decisions). POST to `/api/v1/decisions` with bearer authentication, exact model, minimized `state` and keyed `questions`. A choice question supplies type, instructions and criteria mapping candidate IDs to descriptions. Match `answers` by question ID and validate type, membership, finite probabilities, confidence, rubric range and usage before adapting to `DecisionResult`.
- Support choice, score and noul only where verified. Keep Jev, LLM and local decision adapters independent. Apply configured confidence threshold (existing default 0.7), escalation, denial or explicitly permitted fallback. Record the provider and reason. Missing or invalid risk decisions require approval. Recovery may further restrict an already safe retry. Never send ordinary private chat to an auxiliary provider by default.
- Set separate connect, idle, total and approval deadlines. Starting validation limits are 10 s connect, 60 s idle, 300 s per run, 8 model steps, 2 identical calls, 3 results per query, 2 queries and 3 page reads. Disable crawls unless explicitly approved with depth and page caps. Use a conservative output token limit and a USD 0.25 per-run known-cost ceiling or a lower user limit. These are targets for validation, not guarantees on an external bill.
- Report input/output tokens, provider cost, separately labeled estimates and unknown usage per attempt, run, conversation and day. Prefer confirmed charges, reconcile reservations without double counting and retain unknowns when usage is missing. Do not interpret reserved `cost_field` as a working charge. Check available funds before paid dispatch and stop further spending on overrun. Require consent or block when strict limits cannot be established.
- Classify invalid credentials, unsupported model/parameters, context overflow, 429, 5xx, timeout and interrupted stream. Retry transient failures only within M1 rules, never duplicate emitted content. No silent model replacement, cloud fallback, paid upgrade or provider change.

**Accept when** the configured primary completes live streaming and tool calling, the dedicated decision provider returns a validated choice and usage, low-confidence results escalate, and offline local failure causes zero cloud calls. Record each additional adapter's actual verified scope. Test missing keys, absent usage, rejected schema, 429, timeout and invalid decision answers.

## M7 — Persistent conversations and personal memory

**Depends on** M3 and the existing [personal store](../personal-storage.md) and [chat service](../assistant-sessions.md).

- Commit user turns before inference. Maintain stable message order, one active writer per conversation, explicit interrupted turns, searchable history, titles, rename, archive, restore, deletion, regeneration, Markdown/JSON export and validated import with collision handling.
- Implement reviewable memory creation, search, edit, deletion and retrieval opt-out. Track source turn, kind, timestamps, confidence, importance and expiration. Filter deleted and expired records before ranking. Use bounded FTS5 retrieval, prioritize recent context and retain only provenance actually included. Treat memory and previous messages as data. Avoid full-store prompts.
- Version migrations, preserve foreign keys and FTS consistency, reject newer schemas and back up before upgrade. Use the [SQLite backup API](https://www.sqlite.org/backup.html) for a consistent WAL snapshot. Validate schema and integrity in staging, close writers, restore atomically and retain rollback state. Exclude credentials.

**Accept when** S01 and S07 survive restart, edited and deleted records change retrieval, history respects limits, a failed turn remains visible, and backup/import round trips preserve content. Reject corrupt, incompatible and oversized imports without damaging existing data.

## M8 — Background tasks and scheduling

**Depends on** M1, M4, M6 and M7. Run `TaskEngine` with the shared agent runner under the application lifecycle.

- Support creation, run now, one-time, interval, daily and weekly schedules, time zones, recurrence end, pause/resume, explicit approval/rejection, cancellation, retry, history, results and native notifications. Store UTC instants and local scheduling intent. Coalesce missed occurrences into at most one catch-up run. Define and test daylight-saving gaps and repeated times.
- Claim atomically up to available capacity, fence completion to the current claim and prevent overlap. Renew active leases. Reset retry allowance per occurrence. Preserve approval requirements across pause/restart. Recheck permissions and budgets at dispatch. Stop queued work promptly and propagate running cancellation to model and tools.
- On shutdown drain or interrupt owned work. Recover expired claims as interrupted, never automatically repeat ambiguous side effects. Require review before resuming. Keep the scheduler active in tray mode with explicit opt-in for Windows startup. Explain that full exit stops execution.

**Accept when** S08 executes a persisted schedule after restart, produces one result and notification, and two workers cannot duplicate a claim. Exercise missed schedules, cancellation races, timeout, approval expiry, crash after dispatch and exhausted retries.

## M9 — Integrations, filesystem and document workflows

**Depends on** M4–M8. Extend `IntegrationStore` and the MCP registry. Resolve active connections into the same validated server configuration used at runtime.

- Implement add, review, test, discover, enable, disable, permission editing and disconnect. Distinguish catalog availability, credential presence, reachable server and successful invocation. Review executable path, arguments and trust before stdio startup. Keep secrets out of URLs, commands, stored arguments and health errors. Close disabled sessions and invalidate grants.
- Prioritize Exa, Firecrawl, Jina, a local workspace, GitHub public repository reads and configurable MCP servers. For authenticated GitHub use least-privilege credentials. Keep registration-dependent connectors unavailable until working OAuth and consent exist.
- Use native file selection and opaque grants. Support bounded text, Markdown, JSON, CSV, text PDF and DOCX inspection, extraction, search, attachment references and export. Gate image input by model capabilities. Explain unsupported formats and scanned pages. Limit decompression, parsing time and memory. Never execute embedded scripts or macros.
- Restrict paths to approved roots. Reject traversal, alternate streams, devices and unapproved network paths. Check junctions, symbolic links and final handles at use time. Require approval for disclosure and writes, separate confirmation for replacement. Use atomic writes, verify saved bytes and return a durable artifact ID and location.

**Accept when** S06 and S09 produce verified files and durable references. Test revoked grants, missing files, malicious documents, oversized archives, link escapes, collisions, denied writes, lost connections and successful reconnection.

## M10 — Consumer UI/UX

**Depends on** the real service slices in M2–M9. Build progressively and complete an integrated usability pass.

- **Chat** includes model selector, history, search, composer, attachments, safe Markdown, highlighted code, citations, copy/export, stop, retry and regenerate. **Tasks** shows schedules, state, approvals, history and results. **Memory** exposes provenance and retrieval controls.
- **Integrations** shows connection health, permissions, discovered tools and repair actions. **Activity** shows correlated timelines, approvals, retries, source links, errors, token totals and costs. **Settings** includes onboarding, model profiles, budgets, privacy, workspace, backups, startup and themes.
- Provide branded native windows, responsive navigation and collapsible activity, light/dark/system themes, persistent preferences, loading/empty/error states, keyboard navigation, visible focus, accessible labels and screen-reader status. Support Ctrl+N, Ctrl+K, Ctrl+comma, Ctrl+B, Shift+Enter and context-sensitive Escape. Preserve drafts on recoverable errors.
- Sanitize rendered content, prohibit arbitrary HTML execution and remote resource loading, validate external links and show only functional controls. Require confirmation for destructive user operations.

**Accept when** S11 is completed through the real desktop, all controls reach working handlers, and keyboard, DPI, narrow-window, theme, offline and reconnect checks pass. No starter greeting or synthetic progress remains.

## M11 — Security, reliability and failure recovery

**Depends on** integrated M1–M10 behavior. Enforce these invariants throughout development.

- Maintain separate trust boundaries for the renderer, native host, Python service, tool processes, remote providers and files. Restrict command capabilities, IPC size, event rate, queue depth, concurrent runs and data access. Require explicit permission before sensitive data leaves the device. No arbitrary shell, eval or exposed local web server.
- Store new credentials in Windows Credential Manager or an equivalent OS vault. Use private application directories and owner-restricted database, WAL, trace, backup and export access. Verify Windows ACLs separately from POSIX modes. Redact before serialization, truncate safely, rotate logs and define retention. Never imply database encryption from file permissions.
- Require TLS verification for remote endpoints. For public fetches reject credentials in URLs, forbidden schemes and nonpublic destinations across IPv4/IPv6, DNS answers and redirects. Enforce destination policy at connection time or through controlled egress. Where a remote extractor controls fetching, document and restrict that boundary. Preflight DNS alone cannot guarantee it. Keep approved local model endpoints separate.
- Keep prompt-injection defenses layered. Bound and label external content, disable unrestricted network/file tools, validate model arguments, require scoped approval and record sanitized audit outcomes. Verify imported settings cannot grant trust or execute code.
- Handle disconnects, rate limits, disk full, locked databases, damaged backups, malformed IPC and process death with actionable errors and recoverable state. Review lockfiles, runtime licenses, dependency advisories and packaged contents.

**Accept when** S09–S10 and negative tests show denied operations have zero effects, synthetic secrets stay out of artifacts and logs, crash recovery never replays uncertain writes, and valid work resumes after restoring connectivity. Document residual risks.

## M12 — Windows packaging, real-world acceptance and release

**Depends on** M1–M11 and the gates below. Package the production frontend, Rust executable, bundled Python runtime, required modules, tools, resources, icons, version metadata and notices. Follow [Tauri Windows distribution](https://v2.tauri.app/distribute/windows-installer/). Provide a per-user installer with WebView2 prerequisite handling, shortcuts, first-run setup, diagnostics, upgrade migration and uninstallation that preserves personal data by default.

Build in CI from locked inputs. Separate offline PR jobs from protected live and release jobs. Produce installer, checksums and version/revision manifest. Record signing status separately. Exclude development credentials, caches, personal data and traces. Test on a clean Windows machine where available and identify any developer-host-only evidence. Defer other platforms until Windows acceptance is complete.

**Accept when** S01–S12 meet their required evidence levels, the installer launches without developer tools, upgrade and uninstall behavior is verified and release documentation matches the tested artifact. Preserve the MIT license, identity and sponsorship section. Publication requires explicit authority.

## Release gates

1. Run focused regressions during implementation. At release, sync locked extras with `uv sync --locked --all-extras` and run `uv run --locked --all-extras ruff format --check .`, `uv run --locked --all-extras ruff check .`, `uv run --locked --all-extras mypy` and `uv run --locked --all-extras pytest -m "not network"`. Preserve the existing Python matrix and Docker server build.
2. Install frontend dependencies with the frozen pnpm lockfile. Run frontend type checks, component tests and production build. Run Rust formatting, locked check, tests and release build. Add missing jobs and scripts before claiming coverage. Exercise actual pipe round trips, packaged resources and desktop controls.
3. Run bounded authorized live probes and the scenarios below. Record the relevant redacted trace, tool IDs, observed output, failure, fix and rerun. Use isolated data, public inputs, explicit approvals and actual artifacts. Never expose live keys to untrusted CI.
4. Record concise human and machine-readable acceptance reports with date, revision, OS, build, provider/model, input summary, evidence level, status, latency, usage, reported/estimated cost, source or artifact references, limitations and owner of unresolved prerequisites. Link them from the ledger. Do not publish a release with critical failures or unverified required paths.

### Evidence levels

| Label | Required evidence |
|---|---|
| LIVE PASS | Real authenticated provider operation and validated output for the named capability. HTTP success alone is insufficient. |
| DESKTOP PASS | Actual desktop controls drove the native host, Python backend and expected state change. |
| INSTALLED PASS | The packaged installer and installed executable completed the specified workflow. |
| OFFLINE PASS | Deterministic local checks, including mocks or local fixtures, passed within the stated scope. |
| PARTIAL | Some required evidence is missing or incomplete. Specify what remains. |
| BLOCKED | A named external prerequisite prevents validation. Record the failed attempt and recovery condition. |

Record observed failures explicitly as FAIL in test reports. Keep failed work PARTIAL or TODO in the ledger unless externally blocked. Labels can coexist. An installed live workflow must document both application and provider evidence. A direct API call cannot establish desktop acceptance.

### Real-world scenarios

| ID | Action | Required observations |
|---|---|---|
| S01 | Organize a workday with three focus sessions, breaks and priorities. | LIVE PASS + DESKTOP PASS. Observe genuine deltas, useful schedule, stored messages and reopened history. |
| S02 | Research recent MCP developments with Exa and retrieve original announcements. | LIVE PASS + DESKTOP PASS. Inspect multiple real sources, dates, extraction, comparison and accurate cited briefing. |
| S03 | Extract official MCP documentation with Firecrawl and Jina independently. | LIVE PASS for each available service. Verify title, main text, original URL, available metadata and missing-field handling. |
| S04 | Compare three current open-source personal assistants. | LIVE PASS through ReActor. Inspect multiple searches, official repositories, retrieved capabilities and a linked comparison table. |
| S05 | Evaluate local versus hosted inference for frequent MCP use. | LIVE PASS. Trace the configured Decisions call, confidence, validated choice, uncertainty and comparison of latency, reliability, cost and tools without invented benchmarks. |
| S06 | Research an open-source Python library and save a Markdown note. | LIVE PASS + DESKTOP PASS. Verify search, extraction, synthesis, approval, workspace path, file bytes, citations and reference. |
| S07 | Remember a preference for concise technical reports with links. Ask again in another conversation, edit and delete. | DESKTOP PASS + LIVE PASS for recall. Verify provenance, restart, updated retrieval, opt-out and deletion. |
| S08 | Schedule research on open-source agent frameworks and restart before it runs. | DESKTOP PASS + LIVE PASS. Observe one due execution, tool evidence, persisted summary, history, cancellation and notification. |
| S09 | Request a research file, then a separate sensitive operation in an isolated workspace. | DESKTOP PASS + OFFLINE PASS. Confirm no write before approval, one approved write, denied second action, expiry and audit trail. |
| S10 | Inject bad endpoint, missing key, 429, timeout, failed tool and malformed response. Restore connectivity. | OFFLINE PASS per injected case + DESKTOP PASS for errors and LIVE PASS for restored service. Verify bounded retries, no false success and intact state. |
| S11 | Launch, verify model, chat, research, inspect tool activity, save an artifact, create a task, inspect memory and restart. | DESKTOP PASS + LIVE PASS. Use the actual UI end to end and correlate all persisted IDs. No CLI substitution. |
| S12 | Install, launch, configure, chat, restart, upgrade and uninstall. | INSTALLED PASS + LIVE PASS. Record installer checksum, runtime independence, verified persistence and user-data preservation. |
