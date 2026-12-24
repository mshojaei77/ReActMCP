# ReActor

**A local-first personal AI assistant built on an open tool ecosystem.**

ReActor is designed to help people turn a request into work they can review. Its Python engine, **ReActMCP**, connects tool-using agents to models and services through the [Model Context Protocol (MCP)](https://modelcontextprotocol.io). Start with the CLI today, or build on the Python services for persistent conversations, memory and scheduled tasks.

The project is open source under the [MIT license](LICENSE). The consumer desktop app is a development goal. The repository currently documents the CLI and Python APIs as the ways to use ReActor.

[Get started](#get-started) · [What works today](#what-works-today) · [Contribute](#contribute) · [Partner with ReActor](#model-and-tool-providers) · [Roadmap](#roadmap)

## Why ReActor

Useful AI work often crosses several boundaries. A model needs access to information and tools, users need to know what it can do, and a long-running assistant needs a way to retain context between sessions.

ReActor brings those pieces together in a local-first foundation. It combines a model-configurable agent runtime with explicit tool permissions, cost tracking, local personal storage and persistent task state. MCP makes it possible to connect additional tools without binding the assistant to a single provider.

The product direction is a simple personal assistant for research and everyday knowledge work, with a Windows-first desktop experience planned. The engine is available now. A packaged consumer installer and full desktop workflow are not yet established as released deliverables.

## What works today

| Capability | Current scope |
| --- | --- |
| Agent runs | Run a goal from the CLI with a configured model and discovered MCP tools. Inspect results, status, budget and traces. |
| Model choice | Configure OpenAI, OpenRouter, Ollama, vLLM or a custom OpenAI-compatible endpoint. Local inference requires a running compatible endpoint and a tool-capable model. |
| Web tools | Standalone Exa search and Firecrawl scraping, crawling and extraction MCP servers are available with provider credentials. |
| Personal state | Python services persist conversations and memories in local SQLite, with lexical search, provenance, export and deletion. |
| Scheduled tasks | The Python task engine supports local schedules, approvals, cancellation and recovery. Tasks run while an engine process is active. |
| Integrations | A curated catalog and connection registry describe setup and trust requirements. Some entries still require configuration or external OAuth registration. |
| Controls | Tool policies, approval gates, bounded execution, cost accounting and redacted traces help make agent runs inspectable. |
| Decision layer | Configurable decisions support model routing, risk assessment and result evaluation. Permission checks remain separate. |

Personal chat and task services are available through the Python API. The current chat service returns a completed turn, and the catalog does not imply that every listed connector has a working login flow. See the [implementation ledger](docs/engineering/IMPLEMENTATION_LEDGER.md) for verified scope and open work.

## Get started

### Run with a model

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), and access to a compatible model. Python 3.11–3.13 are covered by the repository's CI configuration.

```bash
git clone https://github.com/mshojaei77/ReActMCP.git
cd ReActMCP
uv sync --extra agent
```

Create a file named `reactor.local.yaml` in the repository root with this configuration for a local Ollama endpoint.

```yaml
version: 2
models:
  default:
    provider: ollama
    model: qwen2.5:7b
default_model: default
execution:
  max_usd: 0.25
```

Start Ollama and make sure the named model is available. Replace the model name with one installed on your machine that supports tool calling. ReActor does not download the model for you.

```bash
uv run --extra agent reactor doctor --config reactor.local.yaml
uv run --extra agent reactor run "Help me plan a focused workday" --config reactor.local.yaml
```

For a remote model, change `provider` to `openai`, set `model` to a model available to your account, and add `api_key_env: OPENAI_API_KEY` under the model. Set `OPENAI_API_KEY` in your environment or in a local `.env` file. Existing environment variables take precedence. Keep credentials out of configuration files and Git.

### Add web research

The example `reactmcp.yaml` configures Exa and Firecrawl. Install their extras and set `EXA_API_KEY` and `FIRECRAWL_API_KEY` in your environment or local `.env` before using it. Provider usage can incur charges.

```bash
uv sync --extra agent --extra exa --extra firecrawl
uv run --extra agent --extra exa --extra firecrawl reactor doctor --config reactmcp.yaml
uv run --extra agent --extra exa --extra firecrawl reactor tools --config reactmcp.yaml --profile research
uv run --extra agent --extra exa --extra firecrawl reactor run "Find recent developments in MCP and summarize the sources" --config reactmcp.yaml --profile research --interactive
```

The CLI can also print structured results with `--json`. Use `reactor --help` for commands and `reactor run --help` for run options. The `reactmcp` command and `reactmcp` Python package remain available for compatibility.

## How it fits together

```text
CLI -----------------------> Agent runtime
                                  ^
Python application -> ChatService-+
        |
        +-> PersonalStore
        +-> TaskEngine
        +-> IntegrationStore

Agent runtime -> Policies, budgets and traces
              -> Model endpoints and MCP servers
```

The personal services and the CLI share the existing engine. The personal store uses SQLite on the local filesystem by default. Models and connected tools can receive data when configured and invoked, so choose providers and permissions with the data in mind.

For implementation details, see [architecture](docs/architecture.md), [chat sessions](docs/assistant-sessions.md), [personal storage](docs/personal-storage.md), [tasks](docs/tasks.md) and [integrations](docs/integrations.md).

The Exa and Firecrawl servers can also run independently as MCP servers. See the [MCP server guide](docs/mcp_servers.md) for stdio and Streamable HTTP setup. To convert a legacy configuration, use `reactor migrate-config --input mcp_config.json --output reactmcp.yaml` and review the result before running it.

## For investors and collaborators

Our product thesis is that a personal assistant becomes more useful when people can choose where inference runs, connect the tools they already use, and inspect what the assistant does. ReActor is building the underlying capabilities in an open, provider-flexible engine, with a consumer desktop experience as the next product milestone.

The current evidence is the CLI, the Python personal services and the repository's automated checks. The [implementation ledger](docs/engineering/IMPLEMENTATION_LEDGER.md) records milestone status and test evidence. Desktop distribution, onboarding and end-to-end consumer validation remain work to demonstrate.

We welcome conversations about product direction, evaluation partnerships and early funding for desktop delivery, reliability and provider testing. The next product milestone is a real installation-to-conversation workflow. Useful measures for that work include task completion, time to a useful answer, cost per task and user control over sensitive actions.

## Model and tool providers

We would like to work with **LLM inference, web search, crawling and related API providers** on practical integrations. If you offer developer credits, research access or a pilot program, we would welcome a discussion about supporting

- Model compatibility and tool-calling tests across local and hosted endpoints.
- Search and extraction evaluations using real research tasks.
- Usage and cost reporting, failure handling and clear setup instructions for users.

A useful introduction includes the API or MCP endpoint, authentication approach, rate limits, available credits and any evaluation or attribution requirements. We can discuss a scoped pilot and share findings as the integration is tested. Please use [GitHub Issues](https://github.com/mshojaei77/ReActMCP/issues) for a public introduction. For a private conversation, ask the maintainer for a contact channel through an issue or visit their [GitHub profile](https://github.com/mshojaei77). Never post credentials or private test data in an issue.

## Contribute

We welcome focused contributions to the engine, MCP integrations, personal services, tests and documentation. Good starting points include improving provider compatibility, covering failure cases and making setup easier to follow.

```bash
uv sync --all-extras
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest -m "not network"
```

Open an [issue](https://github.com/mshojaei77/ReActMCP/issues) to discuss a change or send a focused pull request with tests. See [development](docs/development.md) for the test layout and [configuration](docs/configuration.md) for the contracts.

## Roadmap

The [implementation ledger](docs/engineering/IMPLEMENTATION_LEDGER.md) is the source of truth for milestone status.

- **Foundation:** Harden the engine and preserve the existing CLI and MCP interfaces.
- **Personal assistant:** Extend the verified storage, chat, task and integration foundations into a usable desktop experience.
- **Desktop:** Build and validate the Windows-first application, sidecar packaging, onboarding and real-provider workflows.
- **Further capabilities:** Explore browser and computer interaction, voice, reusable skills and companion access after the core experience is validated.

## Security and further reading

Review [security and cost controls](docs/security.md) before connecting tools. Permission policies do not sandbox a server, and untrusted tool output can still contain prompt injection. Budget estimates depend on available pricing and usage data. Local storage is not encrypted by the application; protect your device and exports accordingly.

- [Configuration reference](docs/configuration.md) · [Model decisions](docs/decisions.md)
- [MCP servers](docs/mcp_servers.md) · [Exa](docs/exa_docs.md) · [Firecrawl](docs/fire_crawl_docs.md)
- [Migration from v1](docs/migration.md) · [Changelog](CHANGELOG.md)

## License

[MIT](LICENSE)
