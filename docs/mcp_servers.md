# MCP servers and connectivity

ReActMCP both **consumes** MCP servers (via `MCPManager`) and **ships** two
standalone MCP servers under `servers/`.

## Connectivity in the library

`reactmcp.mcp.manager.MCPManager` supports:

- **stdio:** `transport: stdio`, `command`, `args`, optional `env`, `cwd`,
  `encoding`, `encoding_error_handler`. Configured `env` values are merged over
  the inherited environment. Connections are opened and closed in the same
  asyncio task (MCP transports use task-affine AnyIO task groups).
- **Streamable HTTP:** `transport: streamable_http`, `url`, optional `headers`,
  `headers_env`, `verify_tls` (default true). Uses the MCP SDK's
  `streamable_http_client` with an `httpx2` client, no redirects, and streamed
  reads not bounded by a read timeout (connect/operations use the server
  timeout).

Discovery uses `session.list_tools()` with cursor pagination (guarded against
loops, up to 100 pages) and normalizes tool schemas and annotations
(`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`, `title`).
Server failures are isolated: missing `required_env`, connection errors and
discovery errors become `ServerFailure` records shown in `RunResult` and
`reactmcp tools`, while other servers continue.

Tool calls route through `MCPManager.call_tool`, which retries
`MCPConnectionError` up to `server.max_retries` with exponential backoff, treats
`is_error=True` results as `MCPToolError`, and extracts text content, resource
text and structured content (JSON fallback when no text is present; image/audio
content is represented as an omitted marker).

## Built-in tool profiles

Profiles filter discovered tools deterministically. Patterns are matched
case-insensitively against `server.tool` (tool id), the bare tool name and the
model-facing name; `include_servers` matches server names.

| Profile | Intended tools |
| --- | --- |
| `web` | search, fetch, browse, scrape, crawl, map, extract |
| `research` | search, research, answer, extract, scrape, map, crawl, contents |
| `scraping` | scrape, crawl, map, extract |
| `b2b` | web tools plus company, contact, people |
| `hybrid` | all discovered tools |

Additional filters: a server's `profiles` list restricts which profiles it
participates in; a server's `tool_allowlist` restricts which tools it can expose;
`execution.max_tools` truncates the sorted selection and reports `dropped`.
Custom profiles can be added or built-ins overridden under `tool_profiles`.

## Standalone Exa server (`servers/exa_web_search.py`)

Install and run:

```bash
uv sync --extra exa
export EXA_API_KEY=...
python servers/exa_web_search.py
# Streamable HTTP:
python servers/exa_web_search.py --transport streamable-http --host 127.0.0.1 --port 8000 --path /mcp
```

Environment: `EXA_API_KEY` (required), `EXA_TIMEOUT_SECONDS` (default 60), and
`MCP_TRANSPORT`, `MCP_HOST`, `MCP_PORT`, `MCP_PATH` for transport defaults. CLI
flags override env defaults. Uses `exa_py.AsyncExa` with a cached async client
and `await client.search(...)` (never the sync client in the event loop).

Tools (names preserved from v1):

- `search_web(query, num_results=None)` — 1–100 results, default 5.
- `advanced_search_web(query, num_results=None, include_domains=None,
  include_text=None, max_age_days=None)` — same result bounds plus domain,
  required-text and publication-age filters (`max_age_days >= 1`).

Annotations: `readOnlyHint=True`, `openWorldHint=True`. Inputs are validated
before calling Exa; explicit invalid values such as `num_results=0` raise
`ToolError` (never silently replaced with the default). Output is markdown with
titles, links, publication dates and summaries. Errors are bounded, secret
redacted and raised as `ToolError` (never returned as normal strings). Full
notes: [exa_docs.md](exa_docs.md).

## Standalone Firecrawl server (`servers/fire_crawl.py`)

Install and run:

```bash
uv sync --extra firecrawl
export FIRECRAWL_API_KEY=...
python servers/fire_crawl.py
```

Environment: `FIRECRAWL_API_KEY` (required), `FIRECRAWL_API_URL` (default
`https://api.firecrawl.dev`), `FIRECRAWL_TIMEOUT_SECONDS` (default 120) and the
`MCP_*` transport variables. Uses
`firecrawl.v2.client_async.AsyncFirecrawlClient`.

Tools (names preserved from v1):

- `scrape_url(url, formats=None)` — `formats` defaults to `["markdown"]`.
- `crawl_website(url, limit=10, max_depth=2, formats=None)` — `limit` 1–100,
  `max_depth` 0–10; returns job ID.
- `check_crawl_status(job_id)` — validates job id characters.
- `map_website(url, include_subdomains=True)` — returns links.
- `extract_structured_data(urls, prompt, schema)` — 1–10 public URLs,
  non-empty prompt and schema object; errors if `response.success` is false.

Annotations: `readOnlyHint=True`, `openWorldHint=True`. Every URL is validated
with `validate_public_url` before calling Firecrawl (public http(s) targets only;
see [security.md](security.md)). Failures raise `ToolError` with redacted
messages. Full notes: [fire_crawl_docs.md](fire_crawl_docs.md).

## Shared server helpers (`servers/common.py`)

Both servers are self-contained and depend only on the MCP SDK,
`python-dotenv`, their provider SDK and (optionally for direct script execution)
the fallback `from common import ...` when `servers.common` is unavailable.
Helpers:

- `load_env()` — `load_dotenv(override=False)`.
- `require_env(name, purpose)` — raises a clear `ToolError`.
- `safe_error(exc, limit=300)` / `redact_secret(text, secret)`.
- `validate_public_url(url)` — async SSRF pre-flight.
- `run_server(server, argv=None)` — `--transport stdio|streamable-http`,
  `--host`, `--port`, `--path` or `MCP_*` env vars.
- `format_json(data)`.

See [mcp_server_creation.md](../servers/mcp_server_creation.md) for a template.

## Docker and Glama

The image installs the project with the `exa` extra and runs the Exa server as
an unprivileged user over stdio:

```bash
docker build -t reactmcp-exa:local .
docker run --rm -i -e EXA_API_KEY=your_exa_api_key_here reactmcp-exa:local
```

`glama.json` keeps maintainer metadata for Glama. The Docker entrypoint is
`servers/exa_web_search.py`; `main.py` and `reactmcp run` are not the container
entrypoint.

## Adding a new server

1. Create a script under `servers/` using `mcp.server.mcpserver.MCPServer`.
2. Use `@server.tool(name=..., description=..., annotations=ToolAnnotations(...))`.
3. Validate inputs, use async provider clients, raise `ToolError` on failures,
   and redact secrets from messages.
4. Call `run_server(server)` under `if __name__ == "__main__":`.
5. Add it to `servers:` in `reactmcp.yaml` with `transport: stdio` or
   `streamable_http`.
