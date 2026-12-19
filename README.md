# ReActor

**Think. Act. Done.**

ReActor is a lightweight, local-first personal AI assistant for non-technical
consumers. It independently completes real tasks — research, files, email,
scheduling, browser work and more — with less chatting and more doing. It aims
for Muse-level consumer functionality while targeting lower end-to-end latency,
lower operating cost, lower memory/CPU use, stronger privacy and user control,
greater model-provider independence, and simpler installation.

ReActor is a personal assistant, not an enterprise agent platform, developer
framework or workflow automation tool. Its default execution model is a single
ReAct loop — Reason → Act → Observe → Continue or Finish — with MCP as the
capability boundary.

The engine is **ReActMCP**, open-source infrastructure for building reliable
tool-using AI agents over the [Model Context Protocol (MCP)](https://modelcontextprotocol.io).
ReActMCP owns MCP connectivity, tool discovery and profiles, a
provider-independent Decision Intelligence Layer, execution policies, budget
enforcement, security boundaries, observability and standalone Exa/Firecrawl
MCP servers. It uses LangGraph's `create_agent` as the execution runtime rather
than replacing it. ReActor adds the consumer desktop experience, personal memory,
persistent tasks and integrations on top of that engine.

**Engine version 2.0.0** is a breaking modernization. Legacy `mcp_config.json`
files can be migrated; see [docs/migration.md](docs/migration.md). The Python
package and `reactmcp` CLI remain available for compatibility; the consumer
command is `reactor`.

## What is in this repository

- **Library and CLI (`src/reactmcp`)** — `reactor run`, `tools`, `doctor` and
  `migrate-config` (with the `reactmcp` command kept compatible), built on
  Pydantic v2, the official MCP SDK v2 and LangChain/LangGraph.
- **Standalone MCP servers (`servers/`)** — Exa web search and Firecrawl
  scraping/crawling/extraction servers that preserve their existing tool names
  and environment variables and now speak stdio and Streamable HTTP.
- **Decision Intelligence Layer** — typed `choice` / `score` / `noul`
  decisions with deterministic, LLM/local and optional Jev (TypeSafe System One)
  providers, confidence policies, telemetry and evaluation helpers.
- **Safety and cost controls** — permission policies, approval gates, untrusted
  tool-output envelopes, SSRF pre-flight validation, secret redaction,
  versioned JSONL traces and a `CostGuard` budget ledger (`max_usd` defaults to
  `$0.25`).

## Requirements

- Python 3.11+ (3.11, 3.12 and 3.13 are tested in CI)
- [uv](https://docs.astral.sh/uv/) (recommended) or pip
- Optional API keys: OpenAI-compatible model key, `EXA_API_KEY`,
  `FIRECRAWL_API_KEY`, and optionally `TYPESAFE_API_KEY` for Jev decisions.

## Installation

```bash
git clone https://github.com/mshojaei77/ReActMCP.git
cd ReActMCP
uv sync --all-extras
```

This installs both commands: `reactor` (consumer-facing) and `reactmcp`
(compatibility). Or with pip:

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  POSIX: source .venv/bin/activate
pip install -e ".[agent,exa,firecrawl]"
# Jev uses plain HTTP (httpx); the empty `jev` extra exists for discoverability.
```

Extras are intentionally separate so each standalone MCP server stays small:

| Extra | Installs | Used for |
| --- | --- | --- |
| *(base)* | Pydantic, MCP SDK, httpx, jsonschema, PyYAML, python-dotenv | Config, CLI diagnostics, MCP client, Jev provider, standalone MCP servers |
| `agent` | LangChain 1.x, LangChain OpenAI, LangGraph | `reactor run` and `main.py` shim |
| `exa` | `exa-py` 2.x | Exa web search server |
| `firecrawl` | `firecrawl-py` 4.x | Firecrawl server |
| `jev` | *(empty)* | Marks Jev support; Jev is implemented with `httpx` |
| `dev` | pytest, pytest-asyncio, ruff, mypy, coverage tooling | Development |

## Quickstart

1. Copy the example configuration or migrate the legacy one:

   ```bash
   cp reactmcp.yaml my-reactor.yaml   # or edit reactmcp.yaml
   # or convert the v1 file:
   reactor migrate-config --input mcp_config.json --output reactmcp.yaml
   ```

2. Provide credentials in the environment or a `.env` file. Existing
   environment variables are never overridden by `.env`:

   ```env
   OPENAI_API_KEY=...
   EXA_API_KEY=...
   FIRECRAWL_API_KEY=...
   ```

3. Check configuration, credentials and installed extras:

   ```bash
   reactor doctor --config reactmcp.yaml
   reactor doctor --config reactmcp.yaml --json
   ```

4. Inspect which tools the active profile selects:

   ```bash
   reactor tools --config reactmcp.yaml --profile web
   ```

5. Run a goal:

   ```bash
   reactor run "Summarize the latest changes in the MCP specification" --config reactmcp.yaml
   reactor run "..." --profile research --model default --max-usd 0.10 --json
   reactor run "..." --interactive   # prompt before calls that need approval
   ```

`python -m reactmcp ...` and the `reactmcp` command work the same way for
existing installations. `python main.py "<goal>"` is kept as a deprecated shim
that forwards to `reactmcp run`.

Exit codes: `0` for `ok` or `needs_review`, `1` for runtime failure
(`error`, `max_steps`, `budget_exceeded`), `2` for configuration or usage errors.

## Configuration overview

Configuration is strict YAML (JSON is valid YAML) validated by Pydantic. Unknown
keys fail, credentials are referenced by environment variable name, and
`${VAR}` / `${VAR:-default}` expansion is supported. Full reference:
[docs/configuration.md](docs/configuration.md).

```yaml
version: 2
models:
  default:
    provider: openai        # openai | openrouter | vllm | ollama | custom
    model: gpt-4o-mini
    api_key_env: OPENAI_API_KEY
  local:
    provider: ollama
    model: qwen2.5:7b
default_model: default

servers:
  exa:
    transport: stdio
    command: python
    args: ["servers/exa_web_search.py"]
    required_env: ["EXA_API_KEY"]
    profiles: ["web", "research", "b2b", "hybrid"]
    trusted: true
    cost_per_call_usd: 0.005
  remote_tools:
    transport: streamable_http
    url: "https://tools.example.com/mcp"
    headers_env:
      Authorization: "TOOLS_AUTH_HEADER"
    profiles: ["research"]
    trusted: false

execution:
  profile: web
  max_steps: 8
  max_usd: 0.25
  max_repeated_tool_calls: 2
```

Built-in tool profiles are `web`, `research`, `scraping`, `b2b` and `hybrid`;
custom profiles can be added under `tool_profiles`. Server entries can further
restrict which profiles may use them (`profiles`) and which tools they expose
(`tool_allowlist`).

## Model providers

Every provider uses the OpenAI-compatible Chat Completions API through
`ChatOpenAI(use_responses_api=False)`. Presets only supply a default `base_url`
and API-key environment variable; model names, capabilities and pricing always
come from configuration:

| Provider | Default base URL | API key env | Notes |
| --- | --- | --- | --- |
| `openai` | SDK default | `OPENAI_API_KEY` | |
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` | |
| `vllm` | `http://localhost:8000/v1` | none (placeholder key used) | Optional `api_key_env` |
| `ollama` | `http://localhost:11434/v1` | none (placeholder key used) | Optional `api_key_env` |
| `custom` | required `base_url` | optional `api_key_env` | Any OpenAI-compatible endpoint |

`capabilities.tool_calling` is checked before routing to a model. Optional
fallback models (`fallbacks`, up to three, validated against cycles) are wired
through LangChain's `ModelFallbackMiddleware`.

## Decision Intelligence Layer

The Decision Engine is provider-independent and returns validated decisions; it
never grants permissions. Permissions are enforced separately by the policy
engine, and a decision can only make the boundary stricter (for example,
requiring approval for a higher-risk call).

- **Primitives:** `choice` (one of 2–255 options), `score` (ordered rubric of
  2–10 levels) and `noul` (probability 0–1).
- **Tasks:** `model_routing`, `tool_selection`, `risk_assessment`,
  `result_evaluation`, `recovery`, `loop_control`. Each can be toggled under
  `decisions.tasks`.
- **Providers:** `deterministic` (default; explainable local rules),
  `llm` (OpenAI-compatible chat endpoint), `local` (OpenAI-compatible local
  endpoint without requiring a key) and `jev` (TypeSafe System One API over
  plain HTTP; no SDK dependency).
- **Confidence policy:** results below `min_confidence` use
  `on_low_confidence: fallback | escalate | deny`. Provider errors fall back to
  `fallback_provider` when configured.
- **Jev wire contract:** `POST {base_url}/v1/systemone` with
  `Authorization: Bearer $TYPESAFE_API_KEY` and
  `{model, state, questions: {id: {type, instructions, criteria}}}`. Usage is
  charged at the documented `$42` per billion input tokens (`$0.042` per
  million); output is free. Missing usage fields are treated as unknown
  (`None`), never as zero. Model IDs include `jev-latest` and `jev-1.16.0`.
- **Telemetry and evaluation:** one JSONL record per decision attempt,
  summaries and baseline agreement via `reactmcp.evaluation.decisions`.

Details: [docs/decisions.md](docs/decisions.md).

## Cost, security and observability

- **CostGuard:** deterministic budget ledger with `max_usd` (default `0.25`).
  Tool costs are charged before the call; model and decision usage is charged
  after the response when providers report tokens. Missing prices or tokens are
  recorded as *unpriced* calls rather than hidden as zero cost.
- **Untrusted tool output:** MCP output reaches the model as a JSON envelope
  `{"untrusted_tool_output": true, "source": "<server>.<tool>", "content": "..."}`
  with secrets redacted and length bounded. This is defense in depth, not a
  guarantee against prompt injection.
- **Permissions and approvals:** allow/deny lists, per-tool/per-server costs,
  approval patterns, cost-threshold approvals and untrusted-server approval
  rules. Approvals require an explicit handler (`--interactive` in the CLI);
  remote servers cannot self-approve and are not trusted by default.
- **SSRF guard:** outbound URLs (standalone Firecrawl tools and library helper)
  reject non-http(s) schemes, embedded credentials, control characters, local
  hostnames and private/link-local/loopback/reserved addresses. DNS is resolved
  before the request as a pre-flight check; it does not pin the address across
  the connect.
- **Tracing:** versioned JSONL traces (`schema_version: "1.0"`) in
  `observability.trace_dir` (default `traces/<run_id>.jsonl`), with key-based and
  pattern-based redaction plus size limits. Decision telemetry is written beside
  the trace as `<run_id>.decisions.jsonl`.

Details: [docs/security.md](docs/security.md).

## Standalone MCP servers

Both servers are self-contained under `servers/` and do not require the
`reactmcp` agent extra. Tool names and environment variables from v1 are
preserved.

### Exa web search

```bash
uv sync --extra exa   # or: pip install "exa-py>=2.31,<3" mcp python-dotenv
EXA_API_KEY=... python servers/exa_web_search.py
# Streamable HTTP:
EXA_API_KEY=... python servers/exa_web_search.py --transport streamable-http --port 8000 --path /mcp
```

Tools: `search_web`, `advanced_search_web`. `num_results` is optional
(1–100, default 5); an explicit invalid value such as `0` raises a `ToolError`
rather than silently using the default. Optional `num_results`,
`include_domains`, `include_text` and `max_age_days` filters are validated;
failures raise typed MCP tool errors instead of returning error strings.
Environment: `EXA_API_KEY` (required), `EXA_TIMEOUT_SECONDS` (default 60),
`MCP_TRANSPORT`, `MCP_HOST`, `MCP_PORT`, `MCP_PATH`.

### Firecrawl

```bash
uv sync --extra firecrawl   # or: pip install "firecrawl-py>=4.63,<5" mcp python-dotenv
FIRECRAWL_API_KEY=... python servers/fire_crawl.py
```

Tools: `scrape_url`, `crawl_website`, `check_crawl_status`, `map_website`,
`extract_structured_data`. URLs are validated to be public http(s) targets
before calling Firecrawl. Environment: `FIRECRAWL_API_KEY` (required),
`FIRECRAWL_API_URL` (default `https://api.firecrawl.dev`),
`FIRECRAWL_TIMEOUT_SECONDS` (default 120), plus the `MCP_*` transport variables
above.

### MCP host configuration (stdio)

Claude Desktop and other hosts can launch the servers directly:

```json
{
  "mcpServers": {
    "websearch": {
      "command": "python",
      "args": ["path/to/ReActMCP/servers/exa_web_search.py"],
      "env": { "EXA_API_KEY": "..." }
    },
    "firecrawl": {
      "command": "python",
      "args": ["path/to/ReActMCP/servers/fire_crawl.py"],
      "env": { "FIRECRAWL_API_KEY": "..." }
    }
  }
}
```

### Docker and Glama

The Docker image runs the Exa MCP server over stdio:

```bash
docker build -t reactmcp-exa:local .
docker run --rm -i -e EXA_API_KEY=your_exa_api_key_here reactmcp-exa:local
```

Validate the image with MCP Inspector:

```bash
npx @modelcontextprotocol/inspector docker run --rm -i -e EXA_API_KEY=your_exa_api_key_here reactmcp-exa:local
```

`glama.json` carries the maintainer identity used by Glama's claim flow. More
details: [docs/mcp_servers.md](docs/mcp_servers.md).

## Legacy v1 `mcp_config.json`

The legacy format is detected automatically and migrated in memory when loaded
(`load_config`), and can be converted explicitly:

```bash
reactor migrate-config --input mcp_config.json --output reactmcp.yaml
```

The migration preserves server names, enable flags, required environment
variables and the configured model, and writes absolute script paths independent
of the working directory. It does not invent credentials or models; review the
generated file before running. See [docs/migration.md](docs/migration.md).

## Development

```bash
uv sync --all-extras
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest -m "not network"    # offline unit, integration and regression tests
```

The test suite includes ten explicit regression tests in
`tests/test_regressions.py` — dotenv override, `num_results or default`,
exceptions as strings, blocking sync clients, configuration validation,
provider presets, tool profiles and single-tool selection, budget accounting,
SSRF validation and untrusted tool output — alongside broader unit, CLI, server
and local MCP integration tests. CI runs lint, format, mypy and tests on Python
3.11–3.13 plus a Docker build. See [docs/development.md](docs/development.md).

## Documentation

- [Architecture](docs/architecture.md)
- [Configuration](docs/configuration.md)
- [Decision Intelligence Layer](docs/decisions.md)
- [Security and cost controls](docs/security.md)
- [MCP servers (Exa and Firecrawl)](docs/mcp_servers.md)
- [Migration from v1](docs/migration.md)
- [Development](docs/development.md)
- [Personal storage and memory](docs/personal-storage.md)
- [Persistent tasks and scheduling](docs/tasks.md)
- [Integration catalog and connections](docs/integrations.md)
- [Chat sessions and context assembly](docs/assistant-sessions.md)
- [Exa server reference](docs/exa_docs.md)
- [Firecrawl server reference](docs/fire_crawl_docs.md)

## Known limitations

- Live Jev calls require `TYPESAFE_API_KEY`; without it the engine uses the
  configured fallback provider. The repository tests verify the Jev wire
  contract with mocked HTTP transports, not live TypeSafe calls.
- The deterministic decision provider is a lexical/rule baseline, not a semantic
  model; its confidence values reflect rule strength.
- SSRF validation is a pre-flight DNS check and does not prevent DNS rebinding.
- Untrusted-output envelopes and prompt instructions reduce but do not eliminate
  prompt-injection risk; do not expose destructive tools without approvals.
- Pricing fields are optional estimates configured by the operator; ReActMCP
  does not fetch live provider pricing.

## License

MIT. See [LICENSE](LICENSE).

## Star History

<a href="https://www.star-history.com/#mshojaei77/ReActMCP&Date">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=mshojaei77/ReActMCP&type=Date&theme=dark" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=mshojaei77/ReActMCP&type=Date" />
   <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=mshojaei77/ReActMCP&type=Date" />
 </picture>
</a>
