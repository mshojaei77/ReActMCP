# Integration catalog and connections

ReActor's integration layer is the consumer-facing front end for MCP. A
curated catalog describes what an integration can do and what it requires;
a connection stores the runtime server configuration that lets the engine use
it.

The catalog is intentionally honest about prerequisites. Integrations that
need an external OAuth client registration are marked `needs_registration` and
are rejected by the local connection API until the registration exists. No
connector claims a login flow, token exchange or API access that has not been
implemented and tested.

## Catalog

| ID | Integration | Auth | Install | Status |
| --- | --- | --- | --- | --- |
| `exa` | Exa Web Search | API key | Built-in MCP server | Available |
| `firecrawl` | Firecrawl scraping/extraction | API key | Built-in MCP server | Available |
| `filesystem` | Local Filesystem | None | User MCP server | Needs configuration |
| `browser` | Browser automation (Playwright MCP) | None | User MCP server | Needs configuration |
| `gmail` | Gmail | OAuth (Google) | Managed | Needs registration |
| `google_calendar` | Google Calendar | OAuth (Google) | Managed | Needs registration |
| `google_drive` | Google Drive | OAuth (Google) | Managed | Needs registration |
| `outlook` | Outlook / Microsoft 365 | OAuth (Entra ID) | Managed | Needs registration |
| `onedrive` | OneDrive / SharePoint | OAuth (Entra ID) | Managed | Needs registration |
| `telegram` | Telegram | Bot token | Managed | Needs configuration |

Catalog entries declare capabilities, required permissions, publisher,
platforms, setup guidance and documentation. The current list intentionally
includes the gaps so the UI and connector layer can be built before every
external credential is available.

## Connection configuration

A connection stores only:

- the integration ID and display name;
- the MCP server name and transport (`stdio` or `streamable_http`);
- the executable/command or URL;
- arguments and header **environment-variable names**;
- the credential **environment-variable name** (for built-in API-key servers);
- an explicit trust flag for executable servers.

It never stores a secret value, token, password or header value. The host
process is responsible for placing the real value in the environment before
launching the server. Configuration is SQLite-backed and owned by the same
local database as conversations and memory.

```python
from reactmcp.personal import IntegrationStore

store = IntegrationStore()
exa = store.connect(
    "exa",
    server_name="exa",
    transport="stdio",
    command="python",
    args=["servers/exa_web_search.py"],
    credential_env="EXA_API_KEY",
)
store.record_health(exa["id"], healthy=False, error="spawn failed")
```

## Trust model

- **Built-in** servers ship with ReActor and are first-party.
- **`mcp` integrations** are external executables. Connecting one requires
  `trusted=True`, an explicit user decision after reviewing the command,
  arguments and permissions. There is no silent install or auto-launch.
- **`managed`** integrations require external registration/credentials. The
  connection API rejects them in this build rather than pretending OAuth works.

An MCP permission policy is not an operating-system sandbox. Trust means the
user accepts that the server can do what its tool permissions allow; it does
not replace OS-level isolation or per-tool approval.

## Lifecycle

- `connect()` creates one connection per integration and rejects duplicates.
- `set_enabled()` toggles use without deleting configuration.
- `record_health()` records `healthy`/`unhealthy` and a bounded error summary.
- `disconnect()` removes the connection and its health state.

Connections are surfaced to the desktop UI as connected/disconnected, enabled/
disabled and healthy/unhealthy. The engine connects lazily and reports server
failures per run instead of aborting the whole assistant.

## Credentials and secrets

- Never commit secrets; `.env` is not a store of record and is excluded from
  the repository.
- OS-native credential storage is the target for desktop credentials; the
  current library layer stores only variable names so the host can inject
  values from the OS vault or the user's environment.
- Telemetry and traces must not include secret values; the existing redaction
  layer applies to model and tool outputs.

## Known gaps / blockers

- Google/Microsoft OAuth client registrations, consent screens and token
  refresh are external prerequisites and are not implemented here. The exact
  blocker is recorded per integration in the catalog.
- Telegram bot creation/token provisioning is manual; the connector itself is
  not implemented.
- Filesystem and browser servers are user-installed; ReActor does not ship or
  manage their binaries.
- Health checks are recorded by the host; automatic reconnect/circuit breaking
  belongs to the MCP manager and is not wired to this registry yet.
- No multi-account or per-connection credential scope model yet.