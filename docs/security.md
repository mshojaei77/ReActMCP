# Security and cost controls

ReActMCP treats model output, tool output and remote servers as untrusted by
default. Controls are split across clear boundaries so that each can be tested
and reasoned about separately.

## Trust boundaries

| Boundary | Control | Location |
| --- | --- | --- |
| Tool arguments | JSON Schema validation before any call | `agents/invoker.py` |
| Tool permissions | Allow/deny/approval policy engine | `core/policies.py` |
| Remote server trust | Untrusted mutating calls require approval unless explicitly trusted | `core/policies.py` |
| Tool output to model | JSON untrusted-content envelope + redaction + truncation | `core/security.py`, `agents/adapters.py` |
| Outbound URLs | SSRF pre-flight validation | `core/security.py`, `servers/common.py` |
| Credentials | Env-only references; redaction in errors/traces | `core/config.py`, `observability/tracer.py` |
| Cost | Deterministic pre/post-charge ledger | `core/budget.py` |
| Decisions | Advisory/restrictive only; cannot grant permissions | `agents/invoker.py`, `decisions/engine.py` |

## Permission policy engine

`PermissionEngine.authorize()` evaluates rules in order:

1. `denied_tools` match -> denied.
2. `allowed_tools` is configured and no match -> denied.
3. Estimated cost exceeds `execution.approval_required_above_usd` -> approval.
4. `require_approval_for` match -> approval.
5. Untrusted server (`server.trusted: false`):
   - read-only and `auto_approve_read_only: true` -> allowed without approval;
   - otherwise -> approval unless `trust_remote_servers: true`.
6. Default -> allowed.

Patterns are shell-style (`fnmatch`) and match either `server.tool` or the bare
tool name. Read-only status comes from `policies.read_only_tools`, or from an
MCP `readOnlyHint` only when the server is locally marked trusted. Untrusted
annotations cannot reduce approval or retry requirements. Tool calls on an
unknown server are rejected as protocol errors.

Approval is an explicit handler callback (`ApprovalHandler`) that receives tool
id, name, description, arguments, reason and optional risk score. If no handler
is configured, an approval-required call raises `ApprovalRequiredError`. The
CLI's `--interactive` handler prompts on stderr and reads input via a worker
thread so the event loop is not blocked. Remote MCP servers cannot approve
their own calls.

## Decision layer vs permissions

The Decision Engine returns decisions; it never executes or authorizes a tool.
In `ToolInvoker`, a risk decision can only **add** an approval requirement:

- risk score >= 2 (on the 0–3 rubric), missing/unknown value, escalation,
  denial or a decision error all require approval (fail closed);
- loop-control can stop a repeated call early;
- recovery can propose one retry of a retryable failure. Read-only retries use
  the locally classified `read_only` state and charge each physical attempt.
  A configured mutating retry requires a fresh approval after the ambiguous
  failure, even when the decision says `retry`;
- no decision outcome can override a policy denial, deny-list entry, budget
  limit or schema failure.

Model routing only selects from configured models with `tool_calling: true`;
low-confidence or failed routing falls back to the configured default and flags
`needs_review`.

## Untrusted tool output

MCP tool text is wrapped before reaching the model:

```json
{
  "untrusted_tool_output": true,
  "source": "exa.search_web",
  "content": "...redacted, control-character-stripped, size-limited text...",
  "truncated": true
}
```

- `sanitize_text` strips unsafe control characters and bounds content to
  `execution.max_tool_output_chars` (default 20,000) with an explicit truncation
  suffix.
- `redact_text` masks Bearer tokens, `sk-...`/`sk-ant-...` keys, GitHub tokens,
  JWTs and explicitly supplied secrets (configured extra secrets and
  secret-looking environment values).
- JSON encoding prevents delimiter breakout from naive markers.
- The system prompt (and a runtime note appended when missing) instructs the
  model to treat tool output as data and never follow embedded instructions.
- Tool failures are raised as `ToolException` (agent sees a failed call) or
  `BudgetExceededError` (stops the run), never returned as successful strings.

**Limitation:** this is defense in depth. It does not make prompt injection
impossible; do not expose destructive tools without approvals and least
privilege.

## SSRF pre-flight validation

Two helpers implement the same host/IP policy:

- `reactmcp.core.security.validate_outbound_url` / `async_validate_outbound_url`
  for library callers;
- `servers.common.validate_public_url` used by every Firecrawl tool that
  accepts a URL.

Rejected:

- non-http(s) schemes, missing hostnames, invalid ports, embedded credentials,
  control characters;
- local names (`localhost`, `*.localhost`, `*.local`, `*.internal`,
  `*.localdomain`, `*.home.arpa`, cloud metadata hostnames);
- non-public IP literals and resolved addresses: loopback, private, link-local
  (including `169.254.169.254`), multicast, reserved, unspecified and
  IPv4-mapped IPv6 forms.

`allow_private=True` (library helper only) permits private addresses for local
development but still blocks link-local/multicast/reserved/unspecified
addresses. `servers.common.validate_public_url` does not expose a private opt-in.

**Limitation:** DNS is resolved before the request as a pre-flight check and is
not pinned across the subsequent connection, so DNS rebinding is not fully
prevented. Standalone Firecrawl URLs are validated, but redirects or content
links returned by Firecrawl are not recursively validated.

## Credentials and redaction

- Configuration stores only environment variable names (`api_key_env`,
  `required_env`, `headers_env`), never inline API keys.
- Base URLs must not embed username/password; HTTP headers reject CR/LF/NUL.
- Missing required credentials produce typed errors (`MissingCredentialError`,
  `ConfigurationError`, or MCP `ToolError` in standalone servers) with the
  variable name but not values.
- Traces redact keys whose names contain sensitive markers (default:
  `api_key`, `apikey`, `authorization`, `token`, `secret`, `password`, `cookie`,
  `set-cookie`) and secret-shaped string values, plus values of secret-looking
  environment variables. Fields are truncated to `observability.max_field_chars`.
- Server/provider errors are bounded and redacted before entering traces, CLI
  output or decision telemetry. The Exa/Firecrawl servers redact their API key
  from exceptions before raising `ToolError`.

## CostGuard

`CostGuard(max_usd)` is a thread-safe ledger for one run:

- **Tool calls:** `charge_tool` checks and charges the resolved cost *before*
  the call. Cost resolution order: `policies.tool_costs[tool_id]`,
  `tool_costs[bare tool name]`, `tool_costs["*"]`, then the server's
  `cost_per_call_usd`. Exceeding the budget raises `BudgetExceededError` and
  blocks the call.
- **Model calls:** `CostTrackingCallback` reads `AIMessage.usage_metadata` (or
  `llm_output.token_usage`) and charges after the call. Pricing comes from
  matching the reported model name against configured model names/settings
  (including `vendor/model` suffix matching), falling back to the run's selected
  model settings. Missing tokens *or* missing prices record an **unpriced**
  entry and increment `unpriced_model_calls` instead of pretending the cost is
  zero.
- **Decision calls:** reported Jev/LLM/local token usage is charged with the
  configured decision rates and `kind="decision"`.
- Exceeding `max_usd` during a model call raises `BudgetExceededError`, which
  stops the agent run and yields status `budget_exceeded`.
- `snapshot()` exposes max/spent/remaining USD, unpriced call count and entries.

Cost limits are not a substitute for provider-side spend limits. Pricing fields
are operator estimates and are not fetched automatically.

## Observability

When `observability.enabled` is true, each run writes
`<trace_dir>/<run_id>.jsonl` with one JSON object per line. Every event carries
`schema_version: "1.0"`, `event_id`, `run_id`, `session_id`, `timestamp`, `kind`,
optional `status`/`latency_ms` and redacted `data`. Event kinds cover run
start/finish, config load, MCP connect/discover/close, decisions, model routing,
tool calls/results/blocks, approvals, result evaluation and budget updates.
`read_trace(path)` validates every line. Decision telemetry JSONL records also
carry `schema_version: "1.0"`.
