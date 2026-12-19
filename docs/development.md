# Development and testing

## Environment

- Python 3.11, 3.12 or 3.13 (CI matrix covers all three).
- [uv](https://docs.astral.sh/uv/) is the recommended tool; `uv.lock` is
  committed.

```bash
uv sync --all-extras --python 3.12
```

This installs the editable package with `agent`, `exa`, `firecrawl` and `dev`
extras. The base install (without `agent`) can still import the CLI, config,
MCP layer, decision layer and tracer; `reactmcp run` reports the missing extra.

## Checks

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest -m "not network"
```

Auto-format and lint fixes:

```bash
uv run ruff format .
uv run ruff check --fix .
```

Coverage:

```bash
uv run pytest -m "not network" --cov=reactmcp --cov-report=term-missing
```

## Test markers and layout

- `tests/` — unit and regression tests (no outbound network).
- `integration` — spawns local processes or local HTTP servers, e.g. the stdio
  and Streamable HTTP MCP integration tests; included in `-m "not network"`.
- `network` — reserved for optional live API tests; none are bundled and they
  are never run in CI.

Tests use `pytest-asyncio` in auto mode (`asyncio_mode = "auto"`). External SDK
calls are tested with mocked HTTP transports (`httpx.MockTransport`) or fake
async clients; Jev wire tests use the same mocked transport. No test requires
real credentials.

The regression suite (`tests/test_regressions.py`) contains ten focused tests
for v1 defects: dotenv override, `num_results or default`, exceptions as
strings, blocking sync clients, permissive configuration validation, hardcoded
provider configuration, tool profiles and single-tool selection, dishonest
budget accounting, SSRF gaps and unfenced tool output. Broader tests cover
typed errors/retries, migration, prompts, CLI, standalone servers and local MCP
integration.

## Integration tests

`tests/test_mcp_integration.py` starts a small local MCP server over stdio and
Streamable HTTP using temporary local ports. These tests never leave localhost
and clean up subprocesses. On Windows process termination is handled with
`terminate()`/`kill()` fallback.

## CI

`.github/workflows/ci.yml` runs on pushes to `main` and pull requests:

1. Ruff format check, Ruff lint, mypy and `pytest -m "not network"` on Python
   3.11, 3.12 and 3.13 with `uv sync --all-extras`.
2. `docker build -t reactmcp-exa:ci .` to validate the Docker image.

## Docker validation locally

```bash
docker build -t reactmcp-exa:local .
# Validate tool discovery over stdio with the MCP Inspector if Node.js is available:
npx @modelcontextprotocol/inspector docker run --rm -i -e EXA_API_KEY=dummy reactmcp-exa:local
```

If Docker or Node.js is unavailable in your environment, report that the build
was not exercised rather than assuming it passed.

## Adding a change

- Keep new runtime dependencies minimal; optional capabilities belong in extras.
- Add tests for new behavior and regressions; avoid network-dependent tests.
- Update docs and `CHANGELOG.md` for user-visible changes.
- Run format, lint, mypy and tests before committing.
