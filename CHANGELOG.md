# Changelog

All notable changes to ReActMCP (the engine beneath ReActor) are documented
here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses semantic versioning.

## [2.0.0] - Unreleased

This is a breaking modernization of ReActMCP. The standalone Exa and Firecrawl
MCP servers keep their tool names and environment variables, and legacy
`mcp_config.json` files can be migrated with `reactor migrate-config` (or the
compatible `reactmcp migrate-config`). ReActor is the consumer personal-assistant
product built on this engine; `reactmcp` remains the library/CLI identity.

### Added

- Packaged `reactmcp` library and CLI (`reactmcp run`, `reactmcp tools`,
  `reactmcp doctor`, `reactmcp migrate-config`) built with Pydantic v2, the
  official MCP SDK v2, LangChain 1.x / LangGraph and `pytest`.
- Strict versioned configuration (`reactmcp.yaml`) with provider presets for
  OpenAI-compatible endpoints, OpenRouter, vLLM and Ollama, environment
  expansion (`${VAR}` / `${VAR:-default}`) and a legacy migration adapter.
- Model provider abstraction (`ChatOpenAI` pinned to Chat Completions) with
  capability checks, fallback middleware and cost tracking callbacks.
- MCP connectivity for stdio and Streamable HTTP servers, tool discovery with
  pagination, model-safe tool naming, tool registry and built-in profiles
  (`web`, `research`, `scraping`, `b2b`, `hybrid`) plus custom profiles,
  server profiles/allowlists and `max_tools`.
- Provider-independent Decision Intelligence Layer with `choice` / `score` /
  `noul` primitives, task builders (`model_routing`, `tool_selection`,
  `risk_assessment`, `result_evaluation`, `recovery`, `loop_control`),
  confidence policies (fallback, escalate, deny), deterministic baseline,
  OpenAI-compatible LLM/local providers and an optional Jev (TypeSafe System One)
  provider using plain HTTP.
- Decision telemetry (JSONL) and evaluation helpers for summaries and provider
  agreement.
- `CostGuard` budget ledger (`max_usd` default `0.25`), pre-flight tool cost
  checks, model/decision usage charging and explicit tracking of unpriced calls.
- Security boundaries: permission policy engine, approval gates, untrusted
  tool-output JSON envelope, secret redaction in traces/errors, SSRF pre-flight
  validation for standalone Firecrawl URLs and application outbound URLs.
- Versioned JSONL execution traces, in-memory/null sinks and trace readers.
- Rewritten standalone Exa and Firecrawl MCP servers using async SDK clients,
  MCP SDK v2 `MCPServer`, typed `ToolError` failures, strict input validation
  and stdio or Streamable HTTP transports.
- Comprehensive test suite (unit, regression and local integration tests), GitHub
  Actions CI, mypy strict configuration, Docker image and documentation.

### Changed

- `load_dotenv(override=False)` everywhere so existing environment variables are
  never overwritten by `.env`.
- `main.py` is now a deprecated compatibility shim forwarding to
  `reactmcp run`. The hardcoded query and model default are gone.
- `requirements.txt` was removed; dependencies live in `pyproject.toml` and are
  locked in `uv.lock`.
- The system prompt no longer asks for emojis and accurately explains the tool
  set and untrusted tool-output envelope.
- The Exa `num_results` parameter no longer uses `or` defaulting: an explicit
  `0` is rejected as invalid instead of silently becoming the default.
- ReActor product identity: README/quickstart use `reactor`; `reactmcp` and the
  `reactmcp` Python package remain fully compatible.
- `CostGuard.charge_tool` is now atomic: the budget check and charge append
  happen under one lock, so concurrent calls cannot collectively overshoot
  `max_usd`.
- MCP transport retries require the invoker's locally established read-only
  classification. Mutating recovery can be proposed only with
  `execution.retry_mutating_tools: true` and always needs fresh user approval
  after an ambiguous failure. Each physical retry reserves tool cost before
  dispatch; server annotations alone cannot authorize a replay.

### Removed

- Legacy `create_react_agent` orchestration from `langgraph.prebuilt`,
  `langchain-mcp-adapters` and sync Exa/Firecrawl clients.

### Migration notes

See [docs/migration.md](docs/migration.md). Run
`reactmcp migrate-config --input mcp_config.json` to generate a v2
`reactmcp.yaml`, then review provider, model and server paths before running.
