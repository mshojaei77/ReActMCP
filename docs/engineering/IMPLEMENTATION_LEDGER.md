# ReActor implementation ledger

**Snapshot** 2026-12-26 · `feat/reactor-desktop-m1` · M2/M3 chat UI revision `218e591`, following packaging checkpoint `6a48344`.

Follow [AGENTS.md](../../AGENTS.md) for execution and [PLAN.md](PLAN.md) for scope, contracts and [release gates](PLAN.md#release-gates). This is the single progress record. Update affected rows after each coherent change with revision, checks, evidence level, remaining work and dependencies. Keep secrets and private payloads out of evidence.

**Release state** — No complete desktop scenario or publish-ready release is verified. The local Windows x64 NSIS installer and portable ZIP pass bundled-backend smoke checks. The first chat UI slice now consumes the existing RPC/event contract, but native UI-to-backend interaction remains unverified; no S01–S12 scenario is complete.

## Phase 0 — Establish the real state

| Check | Status | Evidence |
|---|---|---|
| Read `AGENTS.md`, the brief, `PLAN.md` and this ledger | DONE | Read in the requested precedence order. The brief governs where it differs from PLAN. |
| Preserve and checkpoint unfinished desktop and streaming work | DONE | The initial checkout was `feat/reactor-desktop-m1`, with `1217b42` in its ancestry and 23 unstaged desktop/streaming files. Committed them as `9b9bd3b` (`wip: checkpoint desktop startup and streaming work`). No reset, clean or push occurred. |
| Scan ignored credentials, current WIP and Git history | DONE | `.env` matches `.gitignore:16`, is not tracked, and has no exact-path history entry. A local no-value-output pattern scan found zero current WIP matches. Reachable-history matches were confined to an old test fixture/assertion and an Exa documentation example; no confirmed credential was identified. Gitleaks was not installed in this session, so this is not a substitute for a fresh Gitleaks release scan. During baseline pytest, an assertion diff printed the value resolved from `AI_API_KEY`; it was not copied to files or repeated here. **User action: rotate `AI_API_KEY` before live testing.** |
| Record Windows build toolchain | DONE | Windows x64; uv `0.5.31`; system Python `3.11.0`; project Python `3.12.13`; Node `24.18.0`; pnpm `11.20.0`; Rust/Cargo `1.100.1`; rustfmt `1.11.0-stable`; stable `x86_64-pc-windows-msvc`; VS 2022 Build Tools `17.14.0`, MSVC `14.44.35207`; WebView2 runtime `159.0.4402.78`. |
| Exclude the Python WebView alternative from release inputs | DONE | The earlier checkpoint removed the unused `pywebview` extra and lock entries. Current searches found no PyWebView source import or dependency reference. Tauri remains the only desktop host. |
| Check `.env` names against application configuration | DONE | The prior inventory records provider mapping gaps: the AI profile resolver exists in current source; Jina and OpenRouter Decisions still need integrated paths. Values were not inspected in this session. Recheck names/presence only before live validation. |
| Add Section 4 standing rules to `AGENTS.md` | DONE | Updated this session with the requested secret-handling, no-stub, test-integrity, official-documentation, configured-model, local-authority, retry, fallback, compatibility, and ledger rules. |
| Record full quality-gate baseline | DONE | Full-code results are recorded below. Initial Python test failures were actionable and preserved. |

### Latest M2/M3 UI slice

- Revision: `218e591` (`feat: add native desktop conversation view`).
- Replaced the Tauri starter greeting with a Solid chat workspace: recent saved conversations, message history, new conversation, provider/backend readiness, real `rpc` calls for chat send/cancel, runtime activity events, retained prompts on failure, and responsive keyboard-accessible history navigation.
- Added strict frontend protocol/provider checks and Node tests. The UI does not claim streaming; the Python backend still advertises `streaming_supported: false`.
- Current local evidence: desktop unit tests **4 passed**, TypeScript typecheck passed, Vite production build passed, existing desktop protocol backend tests **8 passed**, GitHub workflow YAML parsed, and `git diff --check` passed.
- **Not verified:** no Tauri window or real frontend-to-Rust-to-backend interaction was exercised. Browse reported the paired browser offline/reconnecting, so no browser-based visual check was possible. These results do not establish S01 or any installed-app scenario.

### Baseline quality gates

Results were first run against WIP checkpoint `9b9bd3b`, before test isolation from the ignored developer `.env`. After the isolated test changes, the full offline suite passed; this does not verify a desktop workflow.

| Gate | Baseline result | Cause / scope |
|---|---|---|
| `uv run --all-extras ruff format --check .` | PASS | 93 files already formatted. |
| `uv run --all-extras ruff check .` | PASS | No diagnostics. |
| `uv run --all-extras mypy` | PASS | 50 source files, no issues. |
| `uv run --all-extras pytest -m "not network"` | PASS after test isolation | Initial checkpoint: 322 passed, 3 failed because previously loaded `AI_PROVIDER` from the ignored developer `.env` overrode explicit test profiles. The assertion output also exposed the resolved key; rotate `AI_API_KEY`. Tests now set an empty `AI_PROVIDER` for profile-isolation cases. Focused tests: 5 passed; full offline suite: 325 passed in 34.66 s (`--tb=no`). |
| `pnpm --dir desktop build` | PASS | Vite built the current starter page only; no consumer feature or UI-to-backend integration was exercised. |
| `cargo fmt --manifest-path desktop/src-tauri/Cargo.toml --check` | PASS | No formatting changes. |
| `cargo check --manifest-path desktop/src-tauri/Cargo.toml` | PASS | Debug host compile succeeded on this developer Windows machine. |
| `cargo test --manifest-path desktop/src-tauri/Cargo.toml` | PASS | 2 Rust unit tests passed; no native UI or installed workflow was exercised. |

### Current implementation evidence

- Added isolation for tests that exercise explicit model profiles, so a developer `.env` cannot silently select a different profile in those cases. Focused dotenv/doctor tests passed (5); the full offline suite passed (325) before the next protocol regression was added.
- Added a subprocess regression for `system.ready`. It failed against the checkpoint because `src/reactmcp/desktop/entrypoint.py` emitted the event twice after `system.hello`; removed the duplicate send. The focused sidecar subprocess test then passed.
- Added a PyInstaller 6.22.3 one-folder backend build, Tauri resource mapping, and release `SpawnSpec` selection. The backend now builds in an isolated locked Python 3.12 environment with only the `agent`, `desktop` and `desktop-build` extras; a build-time guard rejects bundled `mypy`, `pytest` or `ruff`. The generated directory includes the interpreter and is ignored by Git.
- The first bundle attempt exposed that broad `mcp` submodule collection enters the optional `mcp.cli` and fails without `typer`. Removed that unnecessary collection; the next build completed with Python 3.12.13. LangChain's optional `langchain.mcp` collection warning remains non-fatal and is not part of the backend's runtime imports.
- The isolated packaged-backend smoke passed `system.hello` and `system.health`, confirmed `runtime.bundled_runtime`, created SQLite at a temporary path with spaces and non-ASCII characters, and launched with a clean environment that excludes developer Python and provider variables. It passes on the dedicated-environment bundle, whose `_internal` directory contains none of `mypy`, `pytest` or `ruff`. The test initially held stdin open after shutdown; closing it to match the Rust client's shutdown contract produced a clean exit.
- The first production Tauri build compiled `desktop.exe` and the bundled backend, then failed at NSIS compilation because Tauri selected the w64devkit `makensis.exe` on PATH; its stubs lacked `zlib-x86-unicode`. Added a Windows build wrapper that removes only PATH entries containing `makensis.exe`, clears a custom `NSIS_PATH` for that process, and lets Tauri use its verified NSIS download. Its check-only run confirmed `makensis` is no longer discoverable while `pnpm`, `uv` and `cargo` remain available. The next local Tauri build succeeded with Tauri-managed NSIS 3.13. After switching to the dedicated Python build environment, a fresh build produced `ReActor_0.1.0_x64-setup.exe` (35.11 MiB). The generated NSIS script confirmed the installed backend layout is `resources/reactor-backend`.
- The per-user installer installed in a Unicode/space-containing temporary path. Its installed backend passed `system.hello` and `system.health`, reported the bundled runtime, and created SQLite under a separate Unicode/space-containing data path. Silent uninstall removed the app resources. The smoke harness now deletes the remaining `uninstall.exe` after the uninstaller exits, as required when NSIS `_?=` runs in place. The complete install/backend-health/uninstall check passes.
- Added portable ZIP packaging with `PORTABLE.txt`, a `release-manifest.json` (version, Git revision, target, signing status, artifact hashes), and `SHA256SUMS`. The fresh local portable ZIP (43.21 MiB) contains `desktop.exe`, the bundled backend, README, MIT license and portable instructions. Extraction and backend health passed, as did a fresh per-user NSIS install, installed-backend health and uninstall. The manifest and checksums were independently verified. This local validation manifest correctly records `working_tree_clean: false`; it is not a publishable release artifact. The Windows CI job now builds and tests both package forms and uploads CI artifacts, but remote clean-runner evidence is unavailable until an approved push. No native UI launch or S01–S12 scenario has been verified.

### Decision log

| Decision | Rationale and consequence |
|---|---|
| Retain Tauri 2/Rust/SolidJS as the only release host | Fixed by the brief. No Python WebView host or dependency remains. |
| Preserve the v1 JSON-lines IPC and implement the negotiated v2 contract from PLAN M3 | Existing test consumers use v1. A breaking reinterpretation would violate compatibility. |
| Bundle the backend with PyInstaller one-folder mode | The selected Python 3.12 Windows x64 runtime can be included with required modules in a resource directory. One-folder mode avoids one-file extraction and is easier to inspect when a packaged dependency is missing. |
| Let Tauri select its verified NSIS toolchain during Windows builds | A w64devkit `makensis.exe` on PATH lacked the required Unicode zlib stub. The checked-in Windows build wrapper removes NSIS compiler directories only for the build process so the Tauri CLI can use its verified tool download; other build tools remain available. |
| Preserve the two prior commits and checkpoint the WIP | Branch history remains intact. `869c06e` is not a functional or release claim. |
| Do not push while working locally | BUILD_BRIEF §11 requires user approval before the first feature-branch push. CI on the remote Windows runner remains unavailable until that approval. |

### Blockers and live-test spend

- **Remote Windows CI evidence is BLOCKED** until the user supplies approval to push `feat/reactor-desktop-m1` to `origin`. No push, main update, tag or release occurred.
- MSVC and WebView2 are installed locally. The NSIS install and backend smoke passed on this developer host; a clean-runner CI install and native UI launch remain unverified.
- The earlier direct OpenRouter probes returned provider-reported costs totaling `$0.00004142` across completion, streaming and tool-request calls. The successful Decisions request reported `$0`. Exa, Firecrawl and Jina did not return cost metadata. Therefore total cross-provider spend and remaining headroom under the `$5` cap are **unknown**. Do not claim a precise remaining balance until account usage or billing evidence is available. The probe summary is the ignored development artifact `build/providers.json`; it is not release evidence.
- The full file-by-file and scenario acceptance reports do not exist yet. Gate output recorded above is the Phase 0 baseline, not a release report.

### Credentials and host mapping

The ignored `.env` has all 11 named fields present. The existing config loader reads `.env` next to its YAML config in development, but presence alone does not map `AI_*` and `DECISION_*` to working providers. Exa and Firecrawl read their expected names. Jina has no tool. Do not mark the primary or Decisions profile operational until the application resolver accepts the exact names, keeps secrets in the backend/vault, and the installed build uses onboarding without `.env`.

## Build Brief phase checklist

This 14-step sequence is the execution order. Detailed component statuses and evidence are in the M1–M12 table below. Phase 3 is the pulled-forward installer spike. The installer build must remain green afterward.

| Phase | Scope | Status | Exit evidence still required |
|---|---|---|---|
| 1 | M1 engine stabilization | PARTIAL | Fix baseline Ruff/mypy/tests; prove permission, non-retry, retry-cost, visible-error and CLI contracts. |
| 2 | M2 native host and IPC | PARTIAL | Complete missing workspace composition, handshake, owned-process restart and clean shutdown. |
| 3 | Packaging spike | PARTIAL | Local Windows x64 per-user NSIS install and portable ZIP both pass isolated bundled-backend `system.hello` / `system.health` smokes, including Unicode/space paths. Clean-runner CI install evidence remains unverified. |
| 4 | M3 streaming chat | PARTIAL | Deltas and Stop work through desktop; conversation survives application restart. |
| 5 | M4 agent activity and approval | PARTIAL | Real runtime events plus working Allow once and Deny controls. |
| 6 | M5 web research | PARTIAL | S02–S04 through the app; failed fetches remain absent from inspected-source claims. |
| 7 | M6 models, Decisions and spending | PARTIAL | Settings, native Decisions request and validated per-run/daily budget enforcement. |
| 8 | M7 conversations and memory | PARTIAL | S07, migrations, backup and restore. |
| 9 | M8 background tasks | PARTIAL | S08 executes once through restart and missed-schedule handling. |
| 10 | M9 integrations, files and artifacts | PARTIAL | S06 and traversal/junction/symlink refusal. |
| 11 | M10 consumer experience | PARTIAL | First chat workspace is implemented; remaining evidence includes visual/native interaction, themes and 100–200% scaling. |
| 12 | M11 security and failures | PARTIAL | Every specified failure has a real test, clear message and recovery path. |
| 13 | M12 release packaging and CI | PARTIAL | Windows CI job builds installer, portable ZIP, checksums and manifest, then runs package smokes; remote clean-checkout evidence remains blocked on push approval. |
| 14 | M12 acceptance and documentation | TODO | S01–S12 and every publish-ready deliverable have required evidence or exact external block. |

## Current checklist

DONE requires implementation and the specified verification for that item. PARTIAL means some implementation or evidence exists. TODO means the target work is outstanding. BLOCKED requires a concrete external obstacle and recovery condition. A defect with an available fix remains actionable. Check a box only for DONE. The [evidence levels](PLAN.md#evidence-levels) describe individual checks, independently of milestone status.

| Item | Status | Implementation evidence | Verification evidence | Remaining work and exit check | Dependencies and blockers |
|---|---|---|---|---|---|
| [ ] M1 — ReAct engine hardening | PARTIAL | `c139d0c` atomic tool charges and compatibility alias; `1217b42` trust hardening; `f85530e` approval-gated mutation recovery, local retry classification, per-attempt reservations, error envelopes and Firecrawl mutation annotation. | Current offline suite: **325 passed**. Ruff format/check and mypy pass; 50 source files type-checked. Both `reactor --help` and `reactmcp --help` work with `PYTHONUTF8=1`. | Verify full execution and approval behavior through desktop consumers and exercise both real CLI execution paths. | Existing CLI and manager fixtures; desktop workflow evidence is still incomplete. |
| [ ] M2 — Tauri 2 / Rust desktop host | PARTIAL | WIP checkpoint `9b9bd3b` contains the host, Windows Job Object wrapper and single-instance guard. Production builds select the bundled backend beneath Tauri's resource directory; release child environment is cleared and rebuilt from a small OS/runtime allowlist, including `PATH` for configured stdio tools. The Solid client now calls the existing Tauri `rpc` command and subscribes to the sidecar event channel. | Developer-host `cargo check` and `cargo test --locked` pass; 4 Windows unit tests include resource lookup, missing-resource refusal, instance ownership and Job Object cleanup. The local release installer built and its backend passed the installed hello/health smoke. Frontend typecheck/build pass; native window interaction is not verified. | Verify native UI launch, frontend-to-Rust-to-backend RPC, restart handshake, ownership races and clean quit through the application. | Packaging spike, clean-runner Windows CI and actual WebView2 launch evidence. |
| [ ] M3 — Versioned JSON-RPC IPC and streaming chat | PARTIAL | Local `src/reactmcp/desktop/` protocol, dispatcher, backend, workspace and entrypoint. Local observer hooks in runtime and model factory. The first chat view wires hello/health, provider status, conversation list/history, send/cancel and activity events to the existing v1 contract. | Offline dispatcher and subprocess roundtrip pass. New regression caught and fixed duplicate `system.ready`. Packaged backend passes hello/health smoke; backend still advertises streaming false. Frontend protocol tests: 4 passed; existing backend desktop protocol tests: 8 passed. | Implement negotiated v2, connect genuine model deltas, test interleaving/EOF/cancel/long requests and verify through the native UI. Complete S01 and restart. | M1–M2. No native UI or installed-app proof yet. |
| [ ] M4 — MCP execution, activity events and approvals | PARTIAL | `mcp/manager.py`, `agents/invoker.py`, `core/policies.py`, tracer and CLI approval handler. Local dispatcher registers `approval.respond`. | Historical local MCP and policy checks, focused reruns below. No desktop approval evidence. | Connect approval futures, scoped expiry, activity and execution summaries. Prove S09 and trace S11. | M1, M3. Local backend currently rejects approval responses without a pending approval implementation. |
| [ ] M5 — Exa, Firecrawl and Jina research orchestration | PARTIAL | `servers/exa_web_search.py` and `servers/fire_crawl.py`. Jina appears in a local probe only. | Direct API observations below. No integrated research acceptance. | Add Jina Reader tool, source provenance, bounded orchestration and consent-aware failover. Run S02–S04. | M4, model profile, provider availability and bounded quotas. |
| [ ] M6 — Model management and OpenRouter Decisions / Jev integration | PARTIAL | `providers/models/`, `decisions/engine.py` and deterministic, LLM/local and Jev providers. | Primary and direct Decisions probes below. Jev wire evidence is mocked. | Bind `AI_*` and `DECISION_*` profiles, vault, capability discovery and native Decisions adapter. Verify confidence, cost reconciliation and S05. | M1, M3–M4. Current environment aliases are not accepted by Pydantic config. Additional provider credentials and Jev live service unverified. |
| [ ] M7 — Persistent conversations and personal memory | PARTIAL | `bbc76c5` SQLite/FTS store, `3103ed4` chat and agent adapter, `1217b42` context change. | Batches B and E cover offline persistence and chat. No live cross-conversation recall. | Finish archive, search UI, memory lifecycle, import, migrations and rollback. Prove S01, S07 and recovery. | M3, isolated old-schema and corrupt backup fixtures. |
| [ ] M8 — Background tasks and scheduling | PARTIAL | `personal/tasks.py` claim, schedule, approval and recovery logic in `bbc76c5`, changes in `1217b42`. Local task list/get/cancel handlers. | Batch C offline tests. No running desktop scheduler demonstrated. | Start and stop real runners, fence leases, test recurrence, consent, missed schedules, recovery, tray and notifications in S08. | M1, M4, M6–M7. A health flag alone cannot establish scheduler readiness. |
| [ ] M9 — Integrations, filesystem and document workflows | PARTIAL | `f03a8fe` catalog and connection store. Local catalog, list and enable handlers. | Batch D offline registry evidence. No connected filesystem or artifact workflow verified. | Bind connections to runtime discovery, add permissions, GitHub, native grants, document readers and verified exports. Run S06 and S09. | M4–M8, approved workspace, optional OAuth registration for selected connectors. |
| [ ] M10 — Consumer UI/UX | PARTIAL | `desktop/src/App.tsx` now provides the first Chat workspace with saved history, message timeline, composer, stop, provider setup/error states, keyboard send, and responsive history drawer with focus return and Escape handling. | Frontend protocol tests: 4 passed; TypeScript typecheck and Vite production build pass. `tests/test_desktop_protocol.py`: 8 passed. Browser/native visual review remains unverified because Browse was offline. | Verify visual layout and real Tauri interaction; then build Tasks, Memory, Integrations, Activity and Settings. Prove S11, keyboard, themes, DPI and error recovery. | M2–M9 incrementally. No need to wait for all services to begin chat. |
| [ ] M11 — Security, reliability and failure recovery | PARTIAL | `core/security.py`, policy engine, URL preflight, private trace creation mode and error wrapping. | Historical offline checks and source inspection. Windows ACLs, vault, renderer and packaged protections unverified. | Test SSRF and redirects, file grants, redaction, IPC resource limits, crash handling, dependencies and S09–S10. | M1–M10. Provider-controlled fetch destinations and OS-specific permissions need separate evidence. |
| [ ] M12 — Windows packaging, real-world acceptance and release | PARTIAL | PyInstaller one-folder backend, Tauri resources, per-user NSIS, portable ZIP and Windows CI packaging/smoke workflow are implemented. | Local NSIS installer build succeeded; installed backend hello/health and uninstall passed. Portable ZIP extraction/health passed. Manifest and SHA-256 checksums verified. The backend build now uses an isolated exact-synced Python 3.12 environment. | Run Windows CI from a clean checkout after approved push; verify remote artifacts and complete S01–S12. Signing is not configured. | M1–M11, first feature-branch push approval, live provider credential rotation and spend evidence. Publication needs authority. |

## Evidence for the current snapshot

**Source boundaries.** Paths in the table omit `src/reactmcp/` for engine modules. Phase 0 checkpoint `869c06e` contains the starter Tauri files, v1 Python IPC, desktop protocol tests, `BUILD_BRIEF.md` and the bounded probe script. It is explicitly WIP and does not contain a functional consumer UI. Follow-up commit `20839a5` removes unused PyWebView from the desktop extra and updates the lockfile. The current ledger records the full baseline.

**Phase 0 baseline and first M1 run.** At the earlier checkpoint, the Phase 0 full offline run produced 317 passes and two failures. After M1 hardening, the suite produced 322 passes and one sidecar failure because `reactmcp.desktop.workspace` was missing; that module is now present and the current offline suite passes (325). The M1-focused selection produced 145 passes. These historical tests do not verify a complete desktop scenario.

**Desktop diagnostics.** The earlier `opener:default` build-script failure and missing Python workspace were resolved before this packaging pass. Current Windows `cargo test --locked` passes 4 tests, and Tauri built the release executable and per-user NSIS installer. Installed and portable backend health smokes pass. The new Solid chat frontend passes its local protocol tests, typecheck and Vite production build. It has not been launched or exercised as a native UI-to-backend workflow, so these checks do not establish S01 or any other complete scenario.

**Direct provider probes.** Prior Windows development-session observations using the configured profiles and public inputs. The [probe script](../../scripts/providers.py) and ignored [redacted result file](../../build/providers.json) are development evidence only. No credentials or response bodies belong in Git. These observations were not rerun for this documentation change.

| Capability | Observed result | Evidence limit |
|---|---|---|
| OpenRouter auth, discovery and primary completion | HTTP 200 in 2,062 / 1,688 / 969 ms respectively. Five response characters, reported USD 0.00000204 for completion. | LIVE PASS for direct authentication and basic completion. Discovery advertises features, structured output still needs a schema test. |
| DeepSeek streaming and tool request | HTTP 200 in 1,078 / 1,235 ms. Seven stream deltas and a generated `get_time` call. Reported USD 0.00000497 / 0.00003441. | LIVE PASS for direct streaming and tool-call generation. No MCP invocation or desktop proof from this probe. |
| Perplexity decision | Saved probe shows HTTP 400 on chat completions. A separate direct request to `/api/v1/decisions` returned HTTP 200 in about 998 ms, a hosted choice, probabilities, confidence about 0.733 and reported cost zero. | LIVE PASS for a direct choice only. No production adapter invoked it. Reproduce through the adapter for S05. |
| Exa | HTTP 200 in 1,516 ms with two source URLs. | LIVE PASS for direct search. Ranking quality and synthesis remain open. |
| Firecrawl and Jina Reader | HTTP 200 in 1,953 / 5,781 ms with the MCP Tools title and 152,036 / 148,797 characters respectively. | LIVE PASS for direct content retrieval. Metadata completeness, quality and integration still require S03. |

**Scenario tracking.** No S01–S12 scenario has a recorded end-to-end pass. Record each [scenario](PLAN.md#real-world-scenarios) with its owning milestone, evidence labels and redacted report reference as it runs. Current gaps and prerequisites are in the checklist. A direct probe must never promote a desktop or installed scenario.

## Historical evidence — 2026-12-19

Retained for provenance. Old M0 maps to current M1, old M1 to M2–M3 and M10/M12, old M2 to M3/M7, old M3 to M8 and old M4 to M9. The former future-feature roadmap is superseded. The following observations, defects, branch names and test counts apply only to their original checkpoints. The storage and task commit abbreviation has been corrected against Git history.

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

## Historical implementation batches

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
- Test evidence: **279 passed in 20.72s** (`uv run pytest -m "not network"`),
  mypy strict clean (37 source files), ruff format/check clean. `reactor
  --version` → `reactor 2.0.0`; `reactmcp --version` remains `reactmcp 2.0.0`.
  Baseline CLI help 0.699s / ~5.2 MB RSS; import baseline 0.517s (core) and
  0.565s (agent).
- Commit: `c139d0c` (`feat(reactor): add product alias, atomic budget charges
  and safe retry policy`).

### Batch B — M2 persistence/memory foundation (verified)

- Requirement: local-first persistence for conversations, messages and personal
  memory with WAL SQLite, FTS5 search, provenance, importance/confidence,
  retention fields, export and deletion; file permissions restricted to owner.
- Implementation:
  - `src/reactmcp/personal/storage.py` — `PersonalStore`, schema migration
    (`user_version = 1`), cascades, FTS5 triggers (insert/update/delete),
    BM25 search, memory CRUD/update, export, `0600` file modes.
  - `src/reactmcp/personal/__init__.py` — public exports.
  - `tests/test_personal_storage.py` — persistence/restart, FTS search and
    snippets, memory CRUD/update/delete, restart durability, cascade delete,
    export JSON, invalid inputs, update validation.
  - `docs/personal-storage.md` — data model, API, privacy/retention limits.
- Acceptance: CRUD survives restart; FTS stays correct across updates/deletes;
  export is valid JSON; invalid roles/kinds/values are rejected; full suite,
  mypy strict and ruff pass.
- Test evidence: **287 passed in 17.11s**; mypy strict clean (39 source files);
  ruff format/check clean.
- Commit: `bbc76c5` (`feat(personal): add durable task scheduling with safe
  recovery`; includes storage/memory and task-engine batches).

### Batch C — M3 persistent task engine (verified)

- Requirement: durable scheduled/recurring tasks, transactional state
  transitions, atomic claiming, bounded retries, approval gating, cooperative
  cancellation, and safe crash recovery that never auto-repeats ambiguous side
  effects.
- Implementation:
  - `src/reactmcp/personal/tasks.py` — `TaskStore` (schema v1 tasks/events,
    atomic `UPDATE ... RETURNING` claims, retry/backoff, approval, pause,
    cancel, explicit resume with side-effect guard, stale-lease recovery) and
    `TaskEngine` (registered runners, bounded concurrency, runtime cap,
    cancellation watchdog, recurring next-run computation).
  - `src/reactmcp/personal/storage.py` — added canonical `iso_utc()`.
  - `src/reactmcp/personal/__init__.py` — export task APIs.
  - `tests/test_personal_tasks.py` — once, recurring interval + until, retry
    backoff/max attempts, timeout → interrupted → explicit resume, approval
    gate, pause/cancel, atomic claim/no double execution, stale-lease recovery
    without auto-resume, daily/weekly scheduling.
  - `docs/tasks.md` — schedules, states, recovery semantics, limitations.
- Acceptance: recurring tasks chain correctly; failures retry then stop at
  max attempts; timeouts are interrupted, not retried; approval blocks execution;
  claims never duplicate; stale runs require explicit side-effect-aware resume.
  Full suite, mypy strict and ruff pass.
- Test evidence: **296 passed in 19.95s**; mypy strict clean (40 source files);
  ruff format/check clean.
- Commit: `bbc76c5` (same batch as the storage/memory foundation).

### Batch D — M4 integration catalog/registry (verified)

- Requirement: a curated integration catalog (provenance, capabilities,
  permissions, auth, install method, platform/status) plus persisted connection
  configuration that stores environment-variable names only, never secrets;
  explicit trust for executable MCP servers; clear blockers for registrations
  that require external OAuth client credentials.
- Implementation:
  - `src/reactmcp/personal/integrations.py` — `Integration`/`CATALOG` (Exa,
    Firecrawl, filesystem, browser, Gmail, Google Calendar/Drive, Outlook,
    OneDrive, Telegram), `IntegrationStore` with CRUD/enable/health/disconnect
    and trust/registration guards.
  - `src/reactmcp/personal/__init__.py` — export `IntegrationStore`.
  - `tests/test_personal_integrations.py` — catalog completeness, no-secret
    storage, duplicate handling, disable/disable persistence, executable-trust
    enforcement, registration gating, health persistence and restart survival.
  - `docs/integrations.md` — catalog, trust model, secret handling and blockers.
- Acceptance: catalog entries are complete; connect rejects registration-gated
  and untrusted executable integrations; secrets are never stored; health and
  disable state survive restart; full suite/mypy/ruff pass.
- Test evidence: **302 passed in 20.16s**; mypy strict clean (41 source files);
  ruff format/check clean.
- Commit: `f03a8fe` (`feat(personal): add integration catalog and non-secret
  connection registry`).

### Batch E — M2 chat/context/memory service (verified)

- Requirement: durable multi-turn conversations, bounded deterministic context
  assembly, optional memory retrieval, persisted turns with provenance, and a
  real adapter to the existing ReAct runtime; runner failures must not fabricate
  replies and must leave a visible user turn.
- Implementation:
  - `src/reactmcp/personal/sessions.py` — `ChatService` (conversation creation,
    history, `send`), `render_context` (bounded, truncation marker, memories
    labeled as data), `TurnResult`.
  - `src/reactmcp/personal/assistant.py` — `AgentTurnRunner` lazy config/runtime
    loading, context-prepended goal, profile/budget passthrough, empty-answer
    failure.
  - `src/reactmcp/personal/__init__.py` — exports.
  - `tests/test_personal_chat.py` — multi-turn history/memory provenance,
    context truncation/limit, runner failure leaves no assistant reply, empty
    input, conversation delete cascade, runtime prompt composition, empty-answer
    failure.
  - `docs/assistant-sessions.md` — turn flow, context policy, adapter and limits.
- Acceptance: turns persist across calls; prior turns/memory influence context;
  bounded context never silently exceeds budget; failures are visible; the
  runtime adapter composes context correctly. Full suite/mypy/ruff pass.
- Test evidence: **310 passed in 19.31s**; mypy strict clean (43 source files);
  ruff format/check clean.
- Commit: `3103ed4` (`feat(personal): add durable chat sessions with bounded
  memory context`).

## Historical external blockers

- `gh` PR/issue listing is broken by a bundled-git permission error; use
  `git ls-remote`/direct API alternatives if needed.
- Tauri packaging, OAuth credentials, model downloads and live third-party
  services are external prerequisites and are not claimed as working.
- No installer, release artifact or deployment has been produced.

Resume from the current checklist and the corresponding [plan](PLAN.md) section. Preserve working functionality and require code, tests, documentation and measured evidence for completion.
