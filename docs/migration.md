# Migration from v1

ReActMCP v2 is a breaking change. The standalone Exa and Firecrawl MCP servers
keep their tool names and environment variables, and the v1 `mcp_config.json`
format has a migration adapter.

## Quick migration

```bash
reactmcp migrate-config --input mcp_config.json --output reactmcp.yaml
reactmcp doctor --config reactmcp.yaml
```

`migrate-config` writes absolute script paths (resolved relative to the input
file), validates the result with the v2 Pydantic model, and refuses to overwrite
an existing output unless `--force` is given. If `load_config` encounters a
legacy-shaped file directly (for example `--config mcp_config.json` or the
deprecated `python main.py` shim), it migrates the data in memory.

The repository root `mcp_config.json` is kept as a legacy example/fixture; the
primary example is [`reactmcp.yaml`](../reactmcp.yaml).

## What the adapter maps

| Legacy v1 | v2 |
| --- | --- |
| `settings.model` (defaulted to `gpt-4o` in v1) | `models.default` (`provider: openai`, `api_key_env: OPENAI_API_KEY`). Missing `settings.model` is an error; no model is invented. |
| `settings.system_prompt_path` | `agent.system_prompt_path` |
| Top-level `<name>` entries with `script` | `servers.<name>` with `transport: stdio`, `command: sys.executable`, `args: [script]` |
| `active` | `enabled` (missing -> `false`, matching v1's opt-in behavior) |
| `required_env_vars` | `required_env` |
| `description` | `description` |
| `encoding_error_handler` | `encoding_error_handler` (defaults to `strict`; legacy often used `ignore`) |
| *(none)* | `execution.profile: hybrid` (all tools, preserving v1 behavior of exposing every active server's tools) |

The adapter does not migrate API keys (none were stored in the schema), does
not invent credentials, and does not preserve unknown legacy keys. Legacy
`load_dotenv(override=True)` behavior is intentionally not preserved.

## Breaking changes and fixed v1 defects

- **Configuration schema:** strict v2 `reactmcp.yaml` replaces ad-hoc JSON
  reading. Unknown keys fail with a clear validation error. Legacy JSON is
  auto-migrated but new fields (provider, decisions, policies, profiles, traces,
  budgets) require v2 YAML.
- **Python and dependencies:** Python 3.11+; declared in `pyproject.toml` with
  `uv.lock`. The UTF-16 `requirements.txt` was removed.
- **CLI entry point:** `reactmcp run`, `tools`, `doctor`, `migrate-config`.
  `main.py` is a deprecated shim that forwards to `reactmcp run`; it no longer
  contains a hardcoded query (`"latest news about Gemma 3..."`), hardcoded
  `gpt-4o` default, or `create_react_agent` import.
- **Agent runtime:** LangChain 1.x `create_agent` + LangGraph, replacing
  `create_react_agent` and `langchain-mcp-adapters`. Older `langchain-mcp-adapters`
  and pydantic v1-era packages are removed.
- **Provider choice:** model provider/base URL/model/credentials are configured;
  OpenAI, OpenRouter, vLLM, Ollama and custom OpenAI-compatible endpoints are
  supported via `ChatOpenAI(use_responses_api=False)`.
- **Environment loading:** `.env` never overrides variables already set in the
  process environment (`override=False`) in the CLI, library and servers.
- **Servers:** both standalone servers use async SDK clients, the official MCP
  SDK v2 `MCPServer`, typed `ToolError` failures (not error strings), explicit
  input validation (`num_results=0` is now rejected instead of defaulted),
  SSRF validation for Firecrawl URLs, and support Streamable HTTP in addition to
  stdio. Existing tool names and env vars (`EXA_API_KEY`, `FIRECRAWL_API_KEY`)
  are unchanged. New optional env vars: `EXA_TIMEOUT_SECONDS`,
  `FIRECRAWL_API_URL`, `FIRECRAWL_TIMEOUT_SECONDS`, `MCP_TRANSPORT`, `MCP_HOST`,
  `MCP_PORT`, `MCP_PATH`.
- **System prompt and docs:** the prompt no longer asks for emojis and explains
  the untrusted tool-output envelope. README examples and paths were rewritten
  to match the real layout (`servers/exa_web_search.py`, `reactmcp.yaml`).
- **Docker:** builds from `pyproject.toml` with the `exa` extra, includes the
  `servers/` directory, runs as a non-root user and still launches
  `servers/exa_web_search.py` over stdio.

## Checking a migrated setup

```bash
reactmcp doctor --config reactmcp.yaml --json
reactmcp tools --config reactmcp.yaml --profile hybrid --json
reactmcp run "..." --config reactmcp.yaml --model default --max-usd 0.25
```

If a legacy config loads automatically but you want to keep using it, convert
it once so validation errors, new features and relative paths are explicit.
