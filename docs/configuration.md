# Configuration

ReActMCP v2 reads strict YAML (JSON is valid YAML). Unknown keys are rejected,
credentials are referenced by environment variable *name* rather than stored
inline, and placeholders are expanded before validation:

- `${VAR}` — required; missing or empty raises `ConfigurationError`.
- `${VAR:-default}` — uses `default` when `VAR` is unset or empty.

`.env` files are loaded with `load_dotenv(override=False)`: variables already
present in the process environment are never overwritten. Default search order
for the config file is `reactmcp.yaml`, `reactmcp.yml`, then legacy
`mcp_config.json` in the current directory. Pass `--config PATH` to be explicit.

Load configuration programmatically:

```python
from reactmcp.core.config import load_config

config = load_config("reactmcp.yaml")
```

## Top-level schema

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `version` | `2` | required | Schema version |
| `models` | mapping name -> model settings | required (>=1) | Configured chat models |
| `default_model` | string | `"default"` | Must exist in `models` |
| `agent` | object | see below | Runtime prompt settings |
| `servers` | mapping name -> server | `{}` | MCP servers |
| `tool_profiles` | mapping name -> profile | `{}` | Custom/overridden profiles |
| `execution` | `ExecutionConfig` | see below | Limits and defaults |
| `policies` | `PolicyConfig` | see below | Permission/approval rules |
| `decisions` | `DecisionsConfig` | see below | Decision layer settings |
| `observability` | `ObservabilityConfig` | see below | Trace settings |

Server names and profile names must match `[A-Za-z0-9][A-Za-z0-9_-]*`.

### `models.<name>`

| Field | Type | Default | Notes |
| --- | --- | --- | --- |
| `provider` | `openai \| openrouter \| vllm \| ollama \| custom` | `openai` | Selects preset base URL/key env |
| `model` | string | required | Model identifier sent to the endpoint |
| `base_url` | http(s) URL | preset | No embedded credentials; trailing `/` stripped |
| `api_key_env` | env var name | preset | `null` means no key |
| `timeout_seconds` | float > 0 | `60` | Request timeout |
| `max_retries` | int 0–10 | `2` | Client retries |
| `temperature` | 0–2 or null | `null` | Omit to use provider default |
| `capabilities.tool_calling` | bool | `true` | Must be true for the agent runtime |
| `capabilities.structured_output` / `vision` / `streaming` | bool | false/false/true | Explicit capability declarations |
| `capabilities.context_window` | int >=1 or null | `null` | Informational |
| `fallbacks` | list of model names | `[]` | Max 3 on the direct chain; no self/cycles |
| `input_usd_per_mtok` / `output_usd_per_mtok` | float >=0 or null | `null` | Optional estimates for CostGuard |

Provider presets (`base_url`, `api_key_env`):

| Provider | Base URL | API key env |
| --- | --- | --- |
| `openai` | SDK default | `OPENAI_API_KEY` |
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| `vllm` | `http://localhost:8000/v1` | none |
| `ollama` | `http://localhost:11434/v1` | none |
| `custom` | required `base_url` | none unless configured |

For `vllm` and `ollama`, a placeholder client key (`not-needed`) is supplied to
`ChatOpenAI` when no API key is configured. `custom` requires `base_url`.

### `agent`

- `runtime`: only `langgraph` is supported (`create_agent`).
- `system_prompt_path`: path relative to the config file directory, or
  absolute. If missing or empty, the built-in prompt is used. If the prompt does
  not mention `untrusted_tool_output`, a warning note about untrusted tool
  output is appended.

### `servers.<name>`

Common fields:

| Field | Type | Default | Notes |
| --- | --- | --- | --- |
| `transport` | `stdio \| streamable_http` | required | Discriminator |
| `enabled` | bool | `true` | Disabled servers are skipped |
| `required_env` | list of env var names | `[]` | Missing values produce a server failure |
| `profiles` | list of tool profile names/patterns | `[]` | If non-empty, server participates only in these profiles |
| `description` | string or null | `null` | Informational |
| `trusted` | bool | `false` | Untrusted servers need approval for mutating calls |
| `timeout_seconds` | float > 0 | `60` | Per-operation timeout |
| `max_retries` | int 0–5 | `1` | Connection call retries |
| `cost_per_call_usd` | float >= 0 | `0` | Default pre-charge per tool call |
| `cost_field` | dotted path or null | `null` | Reserved for provider-confirmed cost extraction (not charged automatically) |
| `tool_allowlist` | list of tool patterns | `[]` | If non-empty, only matching tools are exposed |

Stdio transport:

| Field | Type | Default |
| --- | --- | --- |
| `command` | string | required |
| `args` | list of strings | `[]` |
| `env` | mapping env var name -> value | `{}` (child inherits parent env; configured keys are merged) |
| `cwd` | path or null | `null` |
| `encoding` | string | `"utf-8"` |
| `encoding_error_handler` | `strict \| ignore \| replace` | `"strict"` |

Streamable HTTP transport:

| Field | Type | Default |
| --- | --- | --- |
| `url` | http(s) URL | required; no userinfo or control chars |
| `headers` | mapping header -> literal value | `{}` |
| `headers_env` | mapping header -> env var name | `{}` (read from process env at connect time) |
| `verify_tls` | bool | `true` |

`headers` and `headers_env` may not define the same header. Redirects are not
followed by the HTTP client. Header names must be RFC token characters and
values may not contain CR/LF/NUL.

Example:

```yaml
servers:
  exa:
    transport: stdio
    command: python
    args: ["servers/exa_web_search.py"]
    required_env: ["EXA_API_KEY"]
    profiles: ["web", "research", "b2b", "hybrid"]
    trusted: true
    cost_per_call_usd: 0.005
  remote:
    transport: streamable_http
    url: "https://tools.example.com/mcp"
    headers_env:
      Authorization: "TOOLS_AUTH_HEADER"
    profiles: ["research"]
    trusted: false
```

### `execution`

| Field | Type | Default | Constraints |
| --- | --- | --- | --- |
| `max_steps` | int | `8` | 1–64; passed to model/tool call limit middleware |
| `max_repeated_tool_calls` | int | `2` | 1–10; identical call fingerprint limit |
| `max_usd` | float | `0.25` | > 0; CostGuard budget |
| `timeout_seconds` | float | `300` | > 0; overall agent invocation timeout |
| `profile` | string | `"web"` | Default profile (`web`, `research`, `scraping`, `b2b`, `hybrid` or custom) |
| `max_tools` | int | `16` | 1–128; excess selected tools are dropped and counted |
| `max_tool_output_chars` | int | `20000` | 500–500000; envelope content bound |
| `max_synthesis_retries` | int | `0` | 0–2; reserved |
| `approval_required_above_usd` | float or null | `null` | Per-call estimated cost requiring approval |
| `retry_mutating_tools` | bool | `false` | Allow recovery to propose a mutating retry; each retry still requires a fresh approval because the first call may have taken effect |

### `tool_profiles.<name>`

Override or add a profile. Patterns use `fnmatch` case-insensitively and are
matched against the tool id (`server.tool`), bare tool name and model-facing
name for `include_tools`/`exclude_tools`, and against the server name for
`include_servers`.

| Field | Default | Description |
| --- | --- | --- |
| `include_servers` | `["*"]` | Server patterns |
| `include_tools` | `["*"]` | Tool patterns |
| `exclude_tools` | `[]` | Excluded tool patterns |
| `description` | `null` | Informational |

Built-in profiles: `web` (search/fetch/browse/scrape/crawl/map/extract),
`research` (search/research/answer/extract/scrape/map/crawl/contents), `scraping`
(scrape/crawl/map/extract), `b2b` (search/scrape/extract/map/crawl/company/
contact/people), `hybrid` (all tools).

### `policies`

| Field | Default | Description |
| --- | --- | --- |
| `allowed_tools` | `null` | If set, only matching tools are allowed |
| `denied_tools` | `[]` | Denied patterns (checked first) |
| `read_only_tools` | `[]` | Patterns treated as read-only in addition to MCP annotations |
| `require_approval_for` | `[]` | Patterns always requiring approval |
| `auto_approve_read_only` | `true` | Read-only calls on untrusted servers need no approval |
| `trust_remote_servers` | `false` | When false, mutating untrusted-server calls need approval |
| `allow_private_network` | `false` | Opt-in for private addresses in `validate_outbound_url` helper |
| `tool_costs` | `{}` | Cost overrides by tool id, bare tool name or `"*"` |

### `decisions`

| Field | Default | Description |
| --- | --- | --- |
| `enabled` | `true` | Master switch; disabled tasks return `skipped=True` |
| `provider` | `deterministic` | `deterministic \| jev \| llm \| local` |
| `fallback_provider` | `deterministic` | `deterministic \| llm \| local` or `null` |
| `min_confidence` | `0.7` | 0–1 threshold for low-confidence handling |
| `on_low_confidence` | `escalate` | `fallback \| escalate \| deny` |
| `tasks.<task>` | see below | Per-task enable flags |

Task defaults: `model_routing: true`, `tool_selection: false`,
`risk_assessment: true`, `result_evaluation: true`, `recovery: false`,
`loop_control: false`.

`jev` section:

| Field | Default | Description |
| --- | --- | --- |
| `base_url` | `https://api.typesafe.ai` | Absolute http(s) URL |
| `model` | `jev-latest` | Also accepts explicit IDs such as `jev-1.16.0` |
| `api_key_env` | `TYPESAFE_API_KEY` | Env var name read at request time |
| `timeout_seconds` | `10` | Per-request timeout |
| `max_retries` | `2` | Retries for 429/5xx/timeouts/transport errors |
| `input_usd_per_mtok` | `0.042` | `$42` per billion input tokens; output is free |

`llm` section:

| Field | Default | Description |
| --- | --- | --- |
| `base_url` | `null` | Required for `local`; defaults to OpenAI for `llm` |
| `model` | `""` | Required for `llm` and `local` |
| `api_key_env` | `null` | Defaults to `OPENAI_API_KEY` for `llm`; optional for `local` |
| `timeout_seconds` | `20` | Request timeout |
| `max_retries` | `1` | Retries for 429/5xx/timeouts/transport errors |
| `structured_outputs` | `true` | Sends `response_format: {"type": "json_object"}` |
| `input_usd_per_mtok` / `output_usd_per_mtok` | `null` | Optional decision cost estimates |

### `observability`

| Field | Default | Description |
| --- | --- | --- |
| `enabled` | `true` | When false, `NullSink` is used and no files are written |
| `trace_dir` | `traces` | Relative to config directory or absolute |
| `max_field_chars` | `2000` | 100–100000; truncation bound per string |
| `redact_keys` | api_key, authorization, token, secret, password, cookie, etc. | Key-name substrings redacted in trace data |

## CLI reference

```text
reactmcp run GOAL [--config PATH] [--profile NAME] [--model NAME]
                  [--max-usd N] [--interactive] [--json]
reactmcp tools [--config PATH] [--profile NAME] [--json]
reactmcp doctor [--config PATH] [--json]
reactmcp migrate-config [--input PATH] [--output PATH] [--force]
```

`doctor` reports Python/version, config path, model provider/key presence,
server env readiness, decision provider expectations, installed extras and
warnings. It never prints credential values.
