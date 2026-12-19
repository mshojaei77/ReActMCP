# Firecrawl MCP server

`servers/fire_crawl.py` exposes Firecrawl scraping, crawling, mapping and
extraction through the official MCP SDK v2 `MCPServer` using
`firecrawl.v2.client_async.AsyncFirecrawlClient`.

## Configuration

| Environment variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `FIRECRAWL_API_KEY` | yes | — | Firecrawl API key |
| `FIRECRAWL_API_URL` | no | `https://api.firecrawl.dev` | API base URL |
| `FIRECRAWL_TIMEOUT_SECONDS` | no | `120` | Request timeout in seconds |
| `MCP_TRANSPORT` | no | `stdio` | `stdio` or `streamable-http` |
| `MCP_HOST` | no | `127.0.0.1` | HTTP bind host |
| `MCP_PORT` | no | `8000` | HTTP bind port |
| `MCP_PATH` | no | `/mcp` | HTTP path |

CLI flags `--transport`, `--host`, `--port`, `--path` override the environment.
`.env` is loaded without overriding existing variables.

```bash
python servers/fire_crawl.py
python servers/fire_crawl.py --transport streamable-http --port 8000
```

Dependencies: MCP SDK (`mcp`), `python-dotenv`, and `firecrawl-py` 4.x
(`reactmcp[firecrawl]` or `pip install "firecrawl-py>=4.63,<5"`). The server does
not import the `reactmcp` library.

## Tools

All URL-accepting tools run `validate_public_url` first: only public `http(s)`
URLs without embedded credentials or control characters are accepted; local
hostnames and non-public IP literals/resolved addresses are rejected with
`ToolError`. This is a pre-flight check and does not pin DNS.

### `scrape_url(url, formats=None)`

- `url`: public http(s) URL.
- `formats`: optional non-empty list of non-empty strings; default
  `["markdown"]`.

Calls `await client.scrape(url, formats=formats)` and formats the returned
document (title, description, source URL and markdown/html/rawHtml/json/summary/
links/metadata fallback) as markdown.

### `crawl_website(url, limit=10, max_depth=2, formats=None)`

- `limit`: 1–100.
- `max_depth`: 0–10.
- `formats`: same as `scrape_url`.

Calls `await client.start_crawl(url, limit=..., max_discovery_depth=...,
scrape_options={"formats": formats})` and returns the job ID with guidance to
use `check_crawl_status`.

### `check_crawl_status(job_id)`

Validates a non-empty job ID without whitespace, slashes or control characters,
then calls `await client.get_crawl_status(job_id)` and formats status, totals,
credits, expiry, warning and any crawled pages.

### `map_website(url, include_subdomains=True)`

Calls `await client.map(url, include_subdomains=...)` and formats the returned
links with optional titles.

### `extract_structured_data(urls, prompt, schema)`

- `urls`: 1–10 public http(s) URLs, each validated.
- `prompt`: non-empty string.
- `schema`: non-empty JSON schema object.

Calls `await client.extract(urls=targets, prompt=..., schema=...)`. If
`response.success` is false, raises `ToolError` with the returned error;
otherwise returns the extracted `data` as a fenced JSON block.

## Implementation notes

- Tools are annotated `readOnlyHint=True`, `openWorldHint=True`.
- Inputs are validated before calling the API (including `formats`, `limit`,
  `max_depth`, query/job IDs).
- Missing API keys, invalid inputs and provider failures raise MCP `ToolError`
  with bounded, control-character-stripped messages; `FIRECRAWL_API_KEY` is
  redacted from exception text. Failures are never returned as normal strings.
- Exact tool names `scrape_url`, `crawl_website`, `check_crawl_status`,
  `map_website` and `extract_structured_data` are preserved from v1.
