# ReActor Implementation Ledger

**Product:** ReActor — Think. Act. Done.
**Engine foundation:** `mshojaei77/ReActMCP` v2.0.0 (this repository)
**Authoritative branch:** `feat/reactmcp-v2-modernization`
**Last updated:** 2026-12-19

This is the single implementation ledger. `Implemented` means code exists; `Verified`
means tests/acceptance evidence exists. Never treat one as the other.

## 1. Repository audit (baseline)

### State observed

- Working tree clean; current branch `feat/reactmcp-v2-modernization`, tracking
  `origin/feat/reactmcp-v2-modernization`. Local `main` also exists.
- No tags. No open/closed PRs could be listed: `gh` is installed but its bundled
  git launcher fails with `Access is denied` on Windows. Remote refs were read
  with `git ls-remote` (no tags).
- Recent history: v2 modernization stack (MCP v2 manager, providers, decisions,
  LangGraph runtime, CLI, rebuilt Exa/Firecrawl servers, docs rewrite,
  regression tests). No uncommitted work found.
- No `AGENTS.md` in this repository (none in nearby project folders either).
- 276 offline tests pass in 25.65s (`uv run pytest -m "not network"`).
- Ruff/mypy/format were not re-run in this baseline pass; CI configuration runs
  them on Python 3.11–3.13 plus a Docker build.

### Baseline measurements (Windows, 2026-12-19)

| Metric | Baseline | Method |
| --- | ---: | --- |
| Offline test suite | 276 passed / 25.65s | `uv run pytest -m "not network" -q` |
| `reactmcp --help` cold | 0.699s | subprocess wall time (uv + venv startup included) |
| Core imports | 0.517s | `import reactmcp.core.config, mcp.manager, core.budget` |
| Agent imports | 0.565s | `import reactmcp.agents.runtime` |
| Idle engine RSS | ~5.2 MB | same interpreter, after imports |
| First useful task | not measured | needs a configured provider and MCP servers |

These are engineering baselines, not product performance claims. Hardware: Windows
host, Python 3.12 venv, Node 24 / Rust 1.78 toolchain present.

### Capability inventory (existing v2)

- Strict Pydantic v2 config (version 2), `${VAR}` expansion, legacy v1 migration.
- MCP client: stdio + Streamable HTTP, paginated discovery, per-server failure
  isolation, bounded retries, JSON tool-result extraction.
- Tool registry with built-in profiles (`web`, `research`, `scraping`, `b2b`,
  `hybrid`), custom profiles, server profiles/allowlists, `max_tools`.
- Model providers: OpenAI-compatible presets (OpenAI, OpenRouter, vLLM, Ollama,
  custom), capability checks, fallbacks, cost-tracking callback.
- Decision Intelligence Layer: `choice`/`score`/`noul`, six tasks, deterministic
  / LLM / local / Jev providers, confidence policy, JSONL telemetry.
- `CostGuard` ledger with tool pre-charges and usage post-charges.
- Permission engine, approval requests, untrusted-output envelope, redaction,
  SSRF pre-flight validation, versioned JSONL traces.
- Standalone Exa and Firecrawl MCP servers with URL validation (Firecrawl) and
  parameter validation; Docker/Glama packaging.
- CLI: `run`, `tools`, `doctor`, `migrate-config`; deprecated `main.py` shim.

### Known defects / hardening gaps identified

1. **CostGuard TOCTOU:** `charge_tool` calls `check_available()` (lock released)
   and then appends/increments under a separate lock. Concurrent charges can
   collectively exceed `max_usd`. `charge_model` is atomic.
2. **Retry duplicate side effects:** `MCPManager.call_tool` retries every
   `MCPConnectionError` for every tool, including potentially mutating tools,
   even when the failure may have occurred after execution.
3. Memory baseline not yet captured with a clean process measurement (tooling
   attempts were confounded by other Python processes); startup/import figures
   are valid.
4. SSRF is a pre-flight DNS check; DNS rebinding and redirects are not pinned or
   re-validated on every hop (documented limitation). MCP HTTP uses
   `follow_redirects=False`; Firecrawl SDK redirect handling is not configurable.
5. Live Jev calls are untested (mocked wire contract only), as documented.

## 2. Milestone status

| Milestone | Outcome | Status | Evidence / next |
| --- | --- | --- | --- |
| M0 | Stabilized and rebranded v2 foundation | **In progress** | This batch: ledger, CLI alias, atomic budget, retry safety, rebrand. Remaining: full quality-gate rerun, remaining hardening, desktop app. |
| M1 | Installable desktop application (Tauri 2 + SolidJS) | Pending | Not started. Toolchain present (Node 24, Rust 1.78); Tauri build/packaging not yet attempted. |
| M2 | Functional personalized assistant (chat, memory) | Pending | Storage/memory modules not started. |
| M3 | Persistent autonomous/proactive tasks | Pending | Task engine not started. |
| M4 | Consumer MCP integrations/catalog | Pending | Existing Exa/Firecrawl only; catalog/connectors not started. |
| M5 | Browser and native computer use | Pending | Not started; OAuth/credentials may block live connectors. |
| M6 | ReActor Spaces (declarative widgets) | Pending | Not started. |
| M7 | Voice and multimodal | Pending | Optional deps not validated. |
| M8 | Skills and sandboxed generated tools | Pending | Wasmtime not validated. |
| M9 | Secure companion/messaging access | Pending | Requires external accounts/OAuth. |
| M10 | Performance optimization and release readiness | Pending | Baseline only. |

## 3. Implementation batches

### Batch A — M0 stabilization/rebrand (in progress)

- Requirement: atomic budget reservations; no duplicate side effects from retries;
  ReActor product identity while preserving `reactmcp`; authoritative ledger.
- Implementation:
  - `docs/engineering/IMPLEMENTATION_LEDGER.md` (this file).
  - `pyproject.toml`: add `reactor` console-script alias (package stays `reactmcp`).
  - `src/reactmcp/cli.py`: product name derived from executable (`reactor` vs
    `reactmcp`) for help/version only.
  - `src/reactmcp/core/budget.py`: make `charge_tool` check-and-charge under one
    lock (atomic reservation); keep `charge_model` atomic; document semantics.
  - `src/reactmcp/core/config.py`: add `execution.retry_mutating_tools` (default
    false).
  - `src/reactmcp/mcp/manager.py`: retry only idempotent/read-only tools by
    default; retries for mutating tools require the explicit flag.
  - `src/reactmcp/agents/runtime.py`: pass the retry policy to `MCPManager`.
  - Tests: concurrent budget charges; mutating-tool retry default/flag.
  - README/CHANGELOG: ReActor positioning, `reactor` alias, compatibility note.
- Acceptance: concurrent charges never exceed budget; mutating tools not retried
  by default and are retried only with explicit opt-in; `reactor --help` works;
  full offline suite passes.
- Test evidence: pending this batch.
- Commit: pending.

## 4. External blockers / notes

- `gh` PR/issue listing is broken by a bundled-git permission error; use
  `git ls-remote`/direct API alternatives if needed.
- Tauri packaging, OAuth credentials, model downloads and live third-party
  services are external prerequisites and are not claimed as working.
- No installer, release artifact or deployment has been produced.

## 5. Definition of done reminders

- Existing ReActMCP functionality must remain operational.
- No fake integrations, fabricated benchmarks or simulated production success.
- Every milestone needs code + tests + docs + measurable acceptance evidence.
- When context is compacted, continue from this ledger, not from a plan.