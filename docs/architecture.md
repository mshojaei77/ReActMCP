# Architecture

ReActMCP v2 separates infrastructure concerns from the agent loop. One
`AgentRuntime.run()` call owns the complete lifecycle, and every boundary has a
typed contract.

## Layered view

```text
CLI / API caller
      |
      v
AgentRuntime (agents/runtime.py)          one run = tracing + MCP + policy + budget + agent
      |
      +--> Tracer (observability/tracer.py)            versioned JSONL events, redaction
      +--> MCPManager (mcp/manager.py)                 stdio | streamable_http connections
      |        +--> MCPServerConnection                initialize, paginated list_tools, call_tool
      +--> ToolRegistry (mcp/registry.py)              profiles, server profiles/allowlists, max_tools
      +--> DecisionEngine (decisions/engine.py)        choice/score/noul, confidence policy, telemetry
      +--> PermissionEngine (core/policies.py)         allow/deny/approval rules
      +--> CostGuard (core/budget.py)                  max_usd, tool pre-charge, usage post-charge
      +--> ToolInvoker (agents/invoker.py)             per-call boundary + approval + recovery
      +--> LangChain adapters (agents/adapters.py)     StructuredTool wrappers, untrusted envelope
      +--> ChatOpenAI (providers/models/base.py)       OpenAI-compatible provider + fallbacks
      +--> create_agent (LangChain / LangGraph)        bounded model/tool loop
```

## Run lifecycle

1. **Validate goal and resolve options.** Empty goals raise `ConfigurationError`.
   The profile defaults to `execution.profile`; `max_usd` defaults to
   `execution.max_usd` (`0.25`).
2. **Start tracing.** `tracer_from_config` creates `traces/<run_id>.jsonl` when
   observability is enabled, collecting secret-looking environment values for
   redaction.
3. **Create the decision engine and `CostGuard`.**
4. **Discover MCP tools.** `MCPManager.discover_all()` connects enabled servers
   sequentially, records failures per server without aborting others, and lists
   tools with pagination. Connections are opened and closed in the caller's
   asyncio task because MCP transports use task-affine AnyIO task groups.
5. **Filter tools.** `ToolRegistry.filter()` applies the selected profile,
   server-declared profiles, server tool allowlists and `max_tools`.
6. **Route the model.** Unless `--model` was passed, the model-routing decision
   runs. Only a configured model with tool calling is eligible. Low-confidence,
   escalated, denied or failed outcomes fall back to the configured default and
   flag `needs_review`; no unconfigured model is ever invented.
7. **Build the chat model and policy boundary.** Provider capabilities and
   credentials are validated; `PermissionEngine` and `ToolInvoker` are created.
8. **Build LangChain tools.** `StructuredTool` wrappers validate/convert MCP
   schemas, route every call through `ToolInvoker`, wrap failures as
   `ToolException` and wrap successful output in the untrusted-content JSON
   envelope.
9. **Optional tool-selection hint.** When enabled and tools exist, a decision
   selects a first-step tool; it is appended to the system prompt as an
   *advisory* hint only. All selected tools remain available.
10. **Run the bounded agent loop.** `create_agent` receives `system_prompt`,
    `ModelCallLimitMiddleware`, `ToolCallLimitMiddleware`, optional
    `ModelFallbackMiddleware`, and a `CostTrackingCallback` that charges reported
    model usage to `CostGuard`. The invoke is bounded by
    `execution.timeout_seconds`.
11. **Evaluate the result.** When enabled, the result-evaluation score flags
    weak answers (`normalized < 0.5`, escalation or denial) and sets
    `needs_review`. A failed evaluation decision is advisory-only: it flags
    `needs_review` rather than discarding the answer.
12. **Tear down and finish.** Close decision providers and MCP connections
    best-effort (teardown errors are emitted as trace events), record the final
    budget snapshot and finish the trace as completed/failed/pending/blocked based
    on the run status.

`RunResult.status` is one of `ok`, `needs_review`, `max_steps`,
`budget_exceeded` or `error`. The result includes the answer, selected model,
trace path, decision summary, evaluation payload, budget snapshot and server
failures.

## Tool invocation boundary

`ToolInvoker.invoke()` enforces, in order:

1. JSON Schema validation of arguments (`Draft202012Validator`).
2. Permission authorization (`denied_tools`, optional `allowed_tools`, cost
   threshold, `require_approval_for`, untrusted-server rules).
3. Repeated-call detection using a SHA-256 fingerprint of tool id + arguments;
   optional loop-control decision when enabled.
4. Optional risk-assessment decision. Risk >= 2, escalation, denial, unknown
   values or a failed decision require approval (fail closed).
5. Approval gate. With no handler, approval-required calls are denied.
6. Cost pre-flight via `CostGuard.charge_tool`.
7. MCP call through `MCPManager`. Bounded transport retries require the
   invoker's local read-only classification and reserve the cost for every
   physical attempt. A mutating recovery decision may propose one retry only
   when explicitly enabled, and the invoker requires fresh approval because
   the original call may have taken effect.
8. Output envelope rendered by the adapter (`wrap_untrusted_tool_output`).

Decisions can only add approval requirements here; they can never bypass a
permission denial or a budget limit.

## MCP naming and adapters

- Tool ids are `<server>.<tool>`.
- Model-facing names are `<server>__<tool>` with non-identifier characters
  replaced by `_`. Names longer than 64 characters are truncated with a stable
  8-hex SHA-256 suffix. Collisions in the registry get an extra hash suffix.
- `ToolSpec` carries the input schema and normalized annotations
  (`read_only`, `destructive`, `idempotent`, `open_world`, `title`).

## Storage and dependencies

- Configuration: YAML/JSON files loaded with PyYAML and validated with Pydantic.
- Traces and decision telemetry: append-only JSONL (`schema_version: "1.0"`).
- No SQLite, PostgreSQL, Redis, vector database or web framework is used.
- Base install avoids LangChain; optional `agent` extra supplies the runtime.

## Module map

| Path | Responsibility |
| --- | --- |
| `src/reactmcp/core/errors.py` | Typed error hierarchy with retryability/context |
| `src/reactmcp/core/config.py` | Strict config, env expansion, legacy migration, loader |
| `src/reactmcp/core/events.py` | Event kinds/statuses and `TraceEvent` schema |
| `src/reactmcp/core/budget.py` | `CostGuard` budget ledger |
| `src/reactmcp/core/security.py` | Redaction, untrusted envelope, SSRF validation |
| `src/reactmcp/core/policies.py` | Permission policy engine |
| `src/reactmcp/mcp/` | Connections, discovery, tool models, registry/profiles |
| `src/reactmcp/providers/models/` | Model resolution/construction, cost callback |
| `src/reactmcp/decisions/` | Primitives, tasks, engine, providers, telemetry |
| `src/reactmcp/agents/` | Runtime, tool invoker, LangChain adapters |
| `src/reactmcp/evaluation/` | Decision summaries and baseline agreement |
| `src/reactmcp/observability/` | Tracers and JSONL sinks/readers |
| `src/reactmcp/cli.py` | `run`, `tools`, `doctor`, `migrate-config` |
| `servers/` | Standalone Exa and Firecrawl MCP servers + shared helpers |
| `main.py` | Deprecated v1 compatibility shim |
