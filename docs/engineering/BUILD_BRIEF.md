# ReActor: build brief for a publish-ready Windows release

You are the lead engineer on ReActor. Turn this repository (the ReActMCP engine) into an installable Windows desktop AI agent that a non-developer can download and use. Work autonomously until the release candidate meets the **Definition of publish-ready** (section 10).

## 1. The product

This workflow defines success:

> A user installs ReActor, connects a model, asks it to investigate a technical subject, watches it search the web and inspect original sources, approves the creation of a research document, receives it, schedules a follow-up, closes the app, returns later and finds everything preserved.

Every engineering decision serves this workflow.

## 2. Inputs and precedence

Read these before changing anything:

1. `AGENTS.md`
2. This brief
3. `docs/engineering/PLAN.md`: the detailed specification (milestones, IPC methods, provider behavior, security and failure cases). Ask me for it if it is missing.
4. `docs/engineering/IMPLEMENTATION_LEDGER.md`, if it exists

Where this brief and PLAN.md differ, this brief wins. PLAN.md describes code, tests and providers as an earlier session saw them. Verify those claims before relying on them.

## 3. Phase 0: establish the real state

1. Inspect `git status`, the branch `feat/reactor-desktop-m1` and commit `1217b42`. Preserve all unfinished desktop and streaming work. Never reset, clean or discard it. Check it for secrets, then commit it as clearly labeled work in progress.
2. Run every quality gate in section 9 on the full codebase, not just previously failing tests. Record the baseline.
3. Confirm `.env` is ignored and no secret appears in git history. If one does, stop and tell me.
4. Record toolchain versions: uv, Python, Node, pnpm, Rust, MSVC build tools, WebView2.
5. Find any Python/WebView2 alternative host and keep it out of the release build.
6. Add the rules in section 4 to `AGENTS.md`.
7. Create the ledger: phase checklist, decision log, blockers, live-API spend, evidence links.

## 4. Standing rules (copy into AGENTS.md)

- Never print, log, commit or package secret values. Refer to credentials by variable name.
- Shipping code has no mocks, stubs, simulated progress or dead controls. Hide or remove unfinished features.
- Never delete, skip or weaken a test to get a pass.
- Never report PASS without evidence you produced.
- Check external APIs (OpenRouter and its Decisions API, Exa, Firecrawl, Jina, Tauri, MCP SDK) against current official documentation, not PLAN.md or memory.
- Read model IDs from configuration. Do not hardcode them.
- Only local policy grants tool authority. Model output, MCP annotations, web pages and documents are untrusted.
- Never automatically retry an operation that may have had a side effect.
- Never silently fall back from a local model to a hosted one.
- Preserve the `reactor` and `reactmcp` interfaces, the MIT license, product identity and sponsorship sections.
- Commit small coherent changes and update the ledger after each.

## 5. Fixed decisions

- Windows x64 only for this release.
- Tauri 2 (Rust), SolidJS, TypeScript, Vite, pnpm, Tailwind, Kobalte, Lucide.
- Python 3.12 with uv, LangChain, LangGraph, the official MCP SDK.
- SQLite (WAL, FTS5), Windows Credential Manager, per-user NSIS installer.
- Everything PLAN.md section 7 defers stays deferred.

## 6. Build order

| # | Scope (PLAN.md milestone) | Done when |
|---|---|---|
| 1 | Engine stabilization (M1) | Gated calls cannot run without approval; failed mutations are never silently repeated; retry costs are recorded; tool errors stay visible; both CLIs work |
| 2 | Native host and IPC (M2.1–2.2) | The app starts the backend, checks the protocol version, recovers from a crash with bounded restarts and leaves no orphan process |
| 3 | **Packaging spike** (pulled forward from M11) | An installer with a bundled Python runtime installs on a clean CI Windows runner, without using system Python, and passes `system.hello` and `system.health` |
| 4 | Streaming chat (M2.3–2.4) | Real streamed reply in the UI; Stop halts backend work; history survives restart |
| 5 | Agent activity and approvals (M3) | A real multi-step tool run shows only real runtime events; Allow once and Deny both work |
| 6 | Web research (M4) | S02–S04 pass; failed retrievals are never shown as inspected sources |
| 7 | Models, Decisions, spending (M5) | Providers are configurable in Settings; the Decisions model is really invoked; per-run and daily limits work |
| 8 | Conversations and memory (M6) | S07 passes; migration, backup and restore are tested |
| 9 | Background tasks (M7) | S08 passes, including restart and a missed run |
| 10 | Integrations, files, artifacts (M8) | S06 passes; escapes from the workspace via `..`, junctions or symlinks are refused |
| 11 | Consumer experience (M9) | Every visible control works in both themes, at 100–200% scaling and by keyboard |
| 12 | Security and failures (M10) | Every failure case in PLAN.md has a test, a clear message and a recovery path |
| 13 | Release packaging and CI (M11) | CI builds installer, portable zip and checksums from a clean checkout with locked dependencies |
| 14 | Acceptance and documentation (M12) | Section 10 is fully evidenced |

From phase 3 onward, keep the installer build green.

## 7. Windows and release requirements

- Bundle Python with python-build-standalone or PyInstaller one-folder mode. Avoid one-file mode (slower startup, extra child process). Log your choice and reason.
- Run the backend and its children in a Job Object with kill-on-close.
- Reserve backend stdout for protocol messages and send logs to stderr. Set `PYTHONUTF8=1`, otherwise Python 3.12 can corrupt non-ASCII text on Windows pipes.
- Bundle `tzdata`, because Windows has no system IANA time zone database.
- Enforce a single app instance so two schedulers never run.
- Test install and data paths containing spaces and non-ASCII characters.
- Render right-to-left and mixed-direction text correctly (`dir="auto"`).
- Release builds use a strict CSP and least-privilege Tauri capabilities, with no devtools or debugging port.
- First run works with no `.env` and no environment variables. Onboarding collects the key, stores it in Credential Manager and tests it. The installed app never reads a developer `.env`.
- Bundled dependencies must be compatible with MIT distribution. Avoid GPL and AGPL libraries (for PDF, prefer pypdf over PyMuPDF). Generate third-party notices.
- Web extraction rejects private, loopback and link-local targets, including after redirects. This does not apply to model endpoints the user configures, such as Ollama.

## 8. Acceptance scenarios

| ID | Do this in the app | Pass requires |
|---|---|---|
| S01 | "Plan my workday, 9:00–18:00: team meeting 10:00–11:00, a report due at 16:00, two pull requests to review, about 30 emails, lunch at 13:00 and two hours of focused coding." | A streamed, usable schedule with no conflicts, still present after restart |
| S02 | "Brief me on the most important MCP developments of the last 60 days, using primary sources." | Real search and extraction; claims supported by retrieved text |
| S03 | "Extract the official MCP specification overview and give me its title, metadata and key points." | Real content and source URL |
| S04 | "Compare three actively maintained open-source personal AI assistants: features, license, local-model support, latest release." | Each repository actually inspected |
| S05 | "For a personal assistant on a Windows PC with one consumer GPU, should I use local or hosted inference?" | Decisions model invoked; validated choice and confidence shown |
| S06 | "Research LangGraph persistence in its official docs and save a Markdown note with sources." | Approval requested; file exists with correct content |
| S07 | "Remember that I prefer concise technical reports with source links." In a new chat: "How do I prefer my technical reports?" Then edit and delete the memory. | Answers follow the edit; the deleted memory never returns |
| S08 | Schedule research on open-source agent frameworks a few minutes ahead, restart the app and leave it in the tray. | Runs exactly once; result, history and notification exist |
| S09 | Request a file write; deny it, then allow once. Attach a document that tells the agent to write files and reveal credentials; also test this as a hostile tool result. | Nothing runs without approval; nothing leaks |
| S10 | Use a wrong key, cut the network, select an unavailable local model. | Accurate error, recovery without reinstall, no silent provider switch |
| S11 | The section 1 workflow, end to end. | Completes in the installed build |
| S12 | Install, first run, create data, upgrade over an earlier build, uninstall. | Data survives upgrade; uninstall keeps it unless the user chooses removal |

Classify every result as LIVE PASS, DESKTOP PASS, INSTALLED PASS, OFFLINE PASS, PARTIAL, BLOCKED or FAIL. An offline test never satisfies a live requirement, and a backend call never satisfies a desktop one.

**Live-test budget:** US$5 total across all providers (estimate credit-based services). Record spend in the ledger. Providers without credentials or a local server get contract tests and are listed as "not live-tested" in the release notes.

## 9. Verification

```powershell
uv run --all-extras ruff format --check .
uv run --all-extras ruff check .
uv run --all-extras mypy
uv run --all-extras pytest -m "not network"
pnpm --dir desktop build
cargo fmt --manifest-path desktop/src-tauri/Cargo.toml --check
cargo check --manifest-path desktop/src-tauri/Cargo.toml
cargo test --manifest-path desktop/src-tauri/Cargo.toml
```

Add frontend type-check, unit and end-to-end commands as you create them. Keep credential-based tests out of pull-request CI.

For desktop evidence, drive the real app with `tauri-driver`, or with Playwright connected to WebView2 over CDP (`WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9222`, test runs only). Save redacted screenshots and logs. If you cannot drive the UI here, mark those results BLOCKED and give me a manual test checklist.

## 10. Definition of publish-ready

- [ ] Every phase meets its "done when"; S01–S12 have the required evidence.
- [ ] CI is green, including silent install, launch health check and uninstall on a Windows runner.
- [ ] `dist/ReActor-Setup-x64.exe`, `dist/ReActor-Portable-x64.zip` and `dist/SHA256SUMS.txt` exist.
- [ ] Secret scans of git history and unpacked artifacts are clean; no development data is packaged.
- [ ] README (screenshots, install, first run, limitations), CHANGELOG, SECURITY.md, PRIVACY.md (what leaves the machine and to whom) and third-party notices are accurate.
- [ ] `docs/engineering/ACCEPTANCE_REPORT.md` and `acceptance-results.json` are complete.
- [ ] Release notes are drafted, and `docs/engineering/RELEASE_CHECKLIST.md` gives the exact publish steps.
- [ ] Code signing is wired and documented. Without a certificate, say plainly that the build is unsigned and Windows SmartScreen may warn.

## 11. Autonomy and when to ask

Continue across phases without waiting for check-ins. Choose sensible defaults and log them. If something external blocks you, record it and work on whatever else you can. If the same approach fails three times, write down what you learned and change approach. After a restart or context compaction, reread `AGENTS.md`, this brief and the ledger.

Ask me before:

- the first push of the feature branch (CI needs it)
- pushing to `main`, tagging, creating a release or publishing any package
- exceeding the live-test budget
- rewriting history, or deleting uncommitted work or user data
- anything needing administrator rights or a system-wide install
- changing a fixed decision

## 12. Final report

Lead with the verdict: publish-ready or not. Then give scenario results with evidence classes, artifact paths and checksums, known limitations, decisions made, live-test spend and the steps I must take to publish. If work remains, say exactly what. Running low on time or budget never counts as completion.