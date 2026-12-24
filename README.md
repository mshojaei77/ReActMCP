<div align="center">
  <h1>ReActor</h1>
  <p><strong>Think. Act. Done.</strong></p>
  <p>A local-first, open-source personal AI assistant.<br />
  Less chatting. More doing.</p>
  <p>
    <a href="https://github.com/mshojaei77/ReActMCP/stargazers"><img src="https://img.shields.io/github/stars/mshojaei77/ReActMCP?style=flat-square&amp;color=2563eb" alt="GitHub stars" /></a>
    <a href="https://github.com/mshojaei77/ReActMCP/forks"><img src="https://img.shields.io/github/forks/mshojaei77/ReActMCP?style=flat-square&amp;color=2563eb" alt="GitHub forks" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-15803d?style=flat-square" alt="MIT license" /></a>
    <img src="https://img.shields.io/badge/Python-3.11%2B-475569?style=flat-square" alt="Python 3.11 and newer" />
  </p>
  <p>
    <a href="#quick-start"><strong>Quick start</strong></a> ·
    <a href="#what-works-today"><strong>Capabilities</strong></a> ·
    <a href="#contribute"><strong>Contribute</strong></a> ·
    <a href="#for-investors"><strong>Investors</strong></a> ·
    <a href="#api-credit-sponsors--technology-partners"><strong>Partner with us</strong></a> ·
    <a href="#roadmap"><strong>Roadmap</strong></a>
  </p>
</div>

> **Seeking API Credit Sponsors & Technology Partners**
>
> Help build and evaluate an open personal AI assistant with **LLM credits, search and extraction APIs, compute access or developer support**. Small grants and recurring partnerships are both welcome.
>
> [Discuss a sponsorship or integration](https://github.com/mshojaei77/ReActMCP/issues/new?title=API%20credits%20or%20technology%20partnership) · [See the partnership opportunities](#api-credit-sponsors--technology-partners)

ReActor is designed to help people turn a request into work they can review. Its Python engine, **ReActMCP**, connects a ReAct agent to models and tools through the [Model Context Protocol](https://modelcontextprotocol.io/). The CLI and Python services are available on the [ReActor v2 development branch](https://github.com/mshojaei77/ReActMCP/tree/feat/reactor-desktop-m1). A Windows-first consumer desktop app is planned. No packaged installer is published here.

## Why ReActor?

A useful personal assistant should give people a choice of model, a clear view of its actions and a place to keep their context. Subscription costs, provider lock-in and fragmented tools can make that difficult. Running every component in the cloud can also add infrastructure and privacy concerns.

ReActor aims to offer an open-source alternative to assistants such as Muse, Grok Bot, Dots and Claude Duet. Its approach combines local storage, configurable inference and MCP tools with permissions and cost visibility. Hosted models and connected services receive data when you choose to use them.

The goal is a lightweight experience for everyday research and knowledge work. Local inference can reduce dependence on paid APIs when suitable hardware and models are available. Actual speed and cost depend on the model, tools and workload.

## What works today

| Capability | Status | What you can do |
| --- | --- | --- |
| ReAct execution | Available | Run goals through the CLI with a configured model and discovered tools. |
| Local and hosted models | Available | Use OpenAI, OpenRouter, Ollama, vLLM or a custom OpenAI-compatible endpoint. Tool calling requires a capable model. |
| Web research | Available | Connect Exa search and Firecrawl scraping, crawling and extraction with API credentials. |
| Personal memory and chat | Python API | Store conversations and memories locally, retrieve relevant context and export or delete data. Chat returns completed turns. |
| Persistent tasks | Python API | Schedule work, inspect state, request approval and cancel through the task engine. The engine must be running to execute tasks. |
| Permissions and cost controls | Available | Apply tool policies and approval gates, track reported usage and inspect redacted traces. Unpriced usage remains unpriced. |
| Integration catalog | Python API | Review setup and trust requirements and manage connection records. Some catalog entries still need configuration or OAuth registration. |
| Desktop experience | Planned | A Windows-first app is planned around the existing engine. No packaged release is published here. |
| Interactive spaces, voice and computer use | Planned | Explore richer interaction after the core desktop workflow is validated. |

The [implementation ledger](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/engineering/IMPLEMENTATION_LEDGER.md) records milestone evidence and open work. Its verified chat-service checkpoint reported **310 offline tests passing** and strict type checking clean across 43 source files. This is engineering evidence for that checkpoint. Live-provider and desktop acceptance remain separate work.

## How it fits together

```mermaid
flowchart TD
    Desktop["Desktop app · planned"]:::planned
    CLI["CLI / Python API"]
    Personal["Personal services<br/>chat, memory, tasks"]
    Store[("Local SQLite")]
    Engine["ReActMCP engine<br/>ReAct execution loop"]
    Controls["Permissions, approvals<br/>and cost controls"]
    Models["Local or hosted models"]
    MCP["MCP tools<br/>search, extraction, other servers"]
    Desktop -.-> Engine
    Desktop -.-> Personal
    CLI --> Engine
    CLI --> Personal
    Personal --> Store
    Personal --> Engine
    Engine --> Controls
    Controls --> Models
    Controls --> MCP
    classDef planned stroke-dasharray: 5 5
```

The Python services share the engine and local store. MCP lets the engine discover and call configured tools. Policies govern tool access, while model and tool costs depend on available usage and pricing data.

[Architecture](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/architecture.md) · [Chat sessions](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/assistant-sessions.md) · [Personal storage](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/personal-storage.md) · [Tasks](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/tasks.md) · [Integrations](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/integrations.md)

## Quick start

The current way to run ReActor is the CLI. You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/) and access to a compatible model. CI is configured for Python 3.11–3.13. The commands below use the ReActor development branch.

```bash
git clone --branch feat/reactor-desktop-m1 https://github.com/mshojaei77/ReActMCP.git
cd ReActMCP
uv sync --extra agent
```

### Choose a model

For a hosted model, create `reactor.local.yaml` in the repository root.

```yaml
version: 2
models:
  default:
    provider: openai
    model: gpt-4o-mini
    api_key_env: OPENAI_API_KEY
default_model: default
execution:
  max_usd: 0.25
```

Set `OPENAI_API_KEY` in your environment or a local `.env` file. The repository ignores `.env`. Existing environment variables take precedence, and hosted usage can incur charges.

For local inference, replace the `default` model settings with the following and start Ollama with a tool-capable model already installed.

```yaml
  default:
    provider: ollama
    model: qwen2.5:7b
```

Use the name of a model available on your machine. ReActor does not download it for you. This example has no cloud fallback.

```bash
uv run --extra agent reactor doctor --config reactor.local.yaml
uv run --extra agent reactor run "Help me plan a focused workday" --config reactor.local.yaml
```

### Try web research

The supplied `reactmcp.yaml` configures Exa and Firecrawl. Set `OPENAI_API_KEY`, `EXA_API_KEY` and `FIRECRAWL_API_KEY` in your environment or local `.env`, then run

```bash
uv sync --extra agent --extra exa --extra firecrawl
uv run --extra agent --extra exa --extra firecrawl reactor tools --config reactmcp.yaml --profile research
uv run --extra agent --extra exa --extra firecrawl reactor run "Find recent developments in MCP and summarize the sources" --config reactmcp.yaml --profile research --interactive
```

The example uses external APIs and can incur charges. Use `reactor run --help` for budget and output options. The `reactmcp` command remains available for compatibility.

[Configuration guide](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/configuration.md) · [MCP server guide](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/mcp_servers.md) · [Migration from v1](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/migration.md)

## Roadmap

The [implementation ledger](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/engineering/IMPLEMENTATION_LEDGER.md) tracks the work and its verification. No release dates are set here.

- **Engine foundation** — Harden tool permissions, cost accounting and safe retries while preserving the CLI and MCP interfaces.
- **Personal context** — Build on durable conversations, memory and task state so the assistant can retain context between sessions.
- **Desktop experience** — Deliver a Windows-first installer, model onboarding, conversation history and visible task activity. Validate the full workflow with real providers.
- **Connected work** — Expand the integration catalog into usable, permission-aware connections and scheduled work.
- **Richer interaction** — Explore interactive spaces, voice, multimodal input and browser or computer interaction after the core experience is validated.

## Contribute

Engineers, designers, technical writers and people testing the setup are welcome. Good entry points include

- **Desktop and UX** — Onboarding, conversation views and accessible controls.
- **Agents and inference** — ReAct orchestration, provider compatibility, latency and cost measurement.
- **MCP integrations** — Search, extraction and other tools with clear permissions and reliable error handling.
- **Memory and tasks** — Retrieval quality, scheduling and safe recovery.
- **Security and evaluation** — Privacy boundaries, regression tests and reproducible benchmarks.
- **Documentation** — Setup guides, examples and localization.

Start with [open issues](https://github.com/mshojaei77/ReActMCP/issues), [development instructions](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/development.md) or the [implementation ledger](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/engineering/IMPLEMENTATION_LEDGER.md). Discuss a larger change in an issue before opening a focused pull request.

```bash
uv sync --all-extras
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest -m "not network"
```

## For investors

Consumer AI has room for assistants that can complete useful work across tools while keeping people in control. ReActor's thesis is that a local-first personal assistant with provider choice and open integrations can make that experience more accessible.

Local storage and optional local inference can reduce the infrastructure ReActor itself needs to operate. Hosted inference and tool APIs still carry usage costs. MCP creates a path to a broader ecosystem of capabilities without requiring a bespoke integration for every service.

The engineering foundation includes the agent runtime, personal storage, chat and task services, and an integration registry. The public repository's live stars and forks show interest in the project. Consumer adoption and commercial traction have yet to be demonstrated.

We welcome conversations about **early-stage funding and strategic collaboration** around desktop delivery, real-provider evaluations and reliability. [Contact the maintainer through GitHub](https://github.com/mshojaei77/ReActMCP/issues) to request a private discussion.

## API credit sponsors & technology partners

**Support the next generation of open, affordable personal AI assistants by sponsoring ReActor with API credits, compute resources or developer access.**

We welcome small credit grants, recurring sponsorships, open-source grants and technical partnerships across

- LLM inference APIs, GPU compute and model evaluation access.
- Web search, crawling and extraction APIs.
- Embeddings, reranking, voice and multimodal services.
- MCP infrastructure, developer tools and technical support.

### How credits would be used

Credits would support real-provider integration tests, multi-model compatibility and tool-calling evaluations, search and extraction workloads, latency and cost measurement, desktop end-to-end testing, and reliability and security checks.

### What partners can gain

A scoped partnership can produce maintained integration examples, reproducible bug reports, structured-output and tool-calling compatibility feedback, and transparent latency, reliability and cost benchmarks. Partners can also discuss acknowledgment, joint technical content or a case study. The existing public repository offers a channel for reaching developers interested in MCP and agent tooling.

Evaluation results remain independent. Sponsorship does not buy favorable results or exclusive placement.

Potential partners include OpenRouter, OpenAI, Anthropic, Google, Groq, Cerebras, Together AI, Fireworks AI, DeepInfra, Atlas Cloud, Inference.net, Mistral AI, Hugging Face, Exa and Firecrawl. These are **prospective partners**. Their inclusion does not imply sponsorship or endorsement.

[**Discuss API credits or a developer partnership**](https://github.com/mshojaei77/ReActMCP/issues/new?title=API%20credits%20or%20technology%20partnership)

For a useful first conversation, share the service or endpoint, authentication approach, rate limits, available credits and any evaluation or attribution requirements. Please keep keys and private data out of public issues.

## Contact and community

- **Sponsorships and technology partnerships** — [Open a partnership inquiry](https://github.com/mshojaei77/ReActMCP/issues/new?title=API%20credits%20or%20technology%20partnership).
- **Investment and private collaboration** — [Request a private contact channel](https://github.com/mshojaei77/ReActMCP/issues/new?title=Request%20for%20a%20private%20conversation).
- **Contributions and feedback** — [Browse issues](https://github.com/mshojaei77/ReActMCP/issues) or [submit a pull request](https://github.com/mshojaei77/ReActMCP/pulls).

## Security and license

Review [security and cost controls](https://github.com/mshojaei77/ReActMCP/blob/feat/reactor-desktop-m1/docs/security.md) before connecting tools. Tool permissions do not sandbox a server, and untrusted output can contain prompt injection. Local storage is not encrypted by the application. Protect your device and exports accordingly.

ReActor is available under the [MIT license](LICENSE).
