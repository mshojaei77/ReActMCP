# Exa web search MCP server

`servers/exa_web_search.py` exposes Exa search through the official MCP SDK v2
`MCPServer` using the async `exa_py.AsyncExa` client.

## Configuration

| Environment variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `EXA_API_KEY` | yes | — | Exa API key |
| `EXA_TIMEOUT_SECONDS` | no | `60` | Request timeout in seconds |
| `MCP_TRANSPORT` | no | `stdio` | `stdio` or `streamable-http` |
| `MCP_HOST` | no | `127.0.0.1` | HTTP bind host |
| `MCP_PORT` | no | `8000` | HTTP bind port |
| `MCP_PATH` | no | `/mcp` | HTTP path |

CLI flags `--transport`, `--host`, `--port`, `--path` override the environment.
`.env` is loaded without overriding existing variables.

```bash
python servers/exa_web_search.py
python servers/exa_web_search.py --transport streamable-http --port 8000
```

Dependencies: MCP SDK (`mcp`), `python-dotenv`, and `exa-py` 2.x
(`reactmcp[exa]` or `pip install "exa-py>=2.31,<3"`). The server does not import
the `reactmcp` library.

## Tools

### `search_web`

```json
{ "query": "MCP specification", "num_results": 5 }
```

- `query` (string, required): non-empty after trimming.
- `num_results` (integer, optional): 1–100, default 5 when omitted. An explicit
  invalid value (including `0`, negatives, non-integers or booleans) raises a
  `ToolError`. It is never replaced by the default when explicitly supplied.

Returns markdown with numbered results, titles, URLs, publication dates (when
present) and summaries.

### `advanced_search_web`

Same as `search_web` plus:

- `include_domains` (list of strings, optional): non-empty domain names
  containing a dot; spaces, slashes and control characters are rejected;
  normalized to lowercase.
- `include_text` (string, optional): non-empty required text, passed as
  `include_text=[text]`.
- `max_age_days` (integer >= 1, optional): converted to an ISO UTC
  `start_published_date` of now minus that many days.

## Implementation notes

- Uses `AsyncExa(api_key=..., timeout=...)` cached per `(api_key, timeout)` and
  awaits `client.search(query, num_results=..., contents={"summary": {"query":
  "Main points and key takeaways"}}, ...)`. No synchronous client calls occur in
  the async event loop.
- Tools are annotated `readOnlyHint=True`, `openWorldHint=True`.
- Missing API keys, invalid inputs and provider failures raise MCP `ToolError`
  with bounded, control-character-stripped messages; the configured API key is
  redacted from exception text. Failures are never returned as normal strings.
- Exact tool names `search_web` and `advanced_search_web` are preserved from v1.
