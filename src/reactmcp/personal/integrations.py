"""Curated MCP integration catalog and connection registry.

The catalog describes what an integration can do, what it requires and how it
should be installed. Connections hold runtime server configuration and
environment-variable *names* only — never secret values. Executable custom
servers require an explicit trust decision.
"""

from __future__ import annotations

import json
import re
import sys
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from reactmcp.personal.storage import PersonalStore, iso_utc

AuthType = Literal["none", "api_key", "oauth", "browser"]
InstallKind = Literal["builtin", "mcp", "managed"]
IntegrationStatus = Literal["available", "needs_configuration", "needs_registration", "blocked"]


@dataclass(frozen=True)
class Integration:
    id: str
    name: str
    description: str
    publisher: str
    capabilities: tuple[str, ...]
    required_permissions: tuple[str, ...]
    auth: AuthType
    install: InstallKind
    platforms: tuple[str, ...]
    docs_url: str | None
    setup: str
    status: IntegrationStatus
    suggested_command: str | None = None


def _integration(
    id: str,
    name: str,
    description: str,
    publisher: str,
    capabilities: tuple[str, ...],
    permissions: tuple[str, ...],
    auth: AuthType,
    install: InstallKind,
    platforms: tuple[str, ...],
    setup: str,
    status: IntegrationStatus,
    docs_url: str | None = None,
    suggested_command: str | None = None,
) -> Integration:
    return Integration(
        id=id,
        name=name,
        description=description,
        publisher=publisher,
        capabilities=capabilities,
        required_permissions=permissions,
        auth=auth,
        install=install,
        platforms=platforms,
        docs_url=docs_url,
        setup=setup,
        status=status,
        suggested_command=suggested_command,
    )


CATALOG: tuple[Integration, ...] = (
    _integration(
        "exa",
        "Exa Web Search",
        "Neural and keyword web search with domain, text and age filters.",
        "ReActMCP contributors",
        ("web_search", "advanced_search", "citations"),
        ("network:outbound",),
        "api_key",
        "builtin",
        ("windows", "macos", "linux"),
        "Set EXA_API_KEY and enable the built-in Exa MCP server.",
        "available",
        "https://github.com/mshojaei77/ReActMCP/blob/main/docs/exa_docs.md",
        f"{sys.executable} servers/exa_web_search.py",
    ),
    _integration(
        "firecrawl",
        "Firecrawl Scraping & Extraction",
        "Scrape pages, crawl sites, map links and extract structured JSON.",
        "ReActMCP contributors",
        ("web_scrape", "crawl", "site_map", "structured_extraction"),
        ("network:outbound", "read:web"),
        "api_key",
        "builtin",
        ("windows", "macos", "linux"),
        "Set FIRECRAWL_API_KEY and enable the built-in Firecrawl MCP server.",
        "available",
        "https://github.com/mshojaei77/ReActMCP/blob/main/docs/fire_crawl_docs.md",
        f"{sys.executable} servers/fire_crawl.py",
    ),
    _integration(
        "filesystem",
        "Local Filesystem",
        "Read, search and edit files inside an explicitly approved directory.",
        "ReActMCP contributors",
        ("read:files", "write:files", "search:files"),
        ("files:read", "files:write", "files:approve"),
        "none",
        "mcp",
        ("windows", "macos", "linux"),
        "Connect an approved filesystem MCP server and choose the allowed root(s).",
        "needs_configuration",
        "https://modelcontextprotocol.io/examples/server-filesystem",
        "npx -y @modelcontextprotocol/server-filesystem",
    ),
    _integration(
        "browser",
        "Browser Automation",
        "Navigate, extract, fill forms and download files through Playwright MCP.",
        "ReActMCP contributors",
        ("browser:navigate", "browser:extract", "browser:form", "browser:download"),
        ("browser:use", "network:outbound", "files:download"),
        "none",
        "mcp",
        ("windows", "macos", "linux"),
        "Install/run an isolated Playwright MCP server; ReActor launches it on demand.",
        "needs_configuration",
        "https://playwright.dev/mcp",
        "npx -y @playwright/mcp",
    ),
    _integration(
        "gmail",
        "Gmail",
        "Read, send and search email with explicit approval for sending.",
        "Google",
        ("email:read", "email:send", "email:search"),
        ("email:read", "email:send", "network:outbound"),
        "oauth",
        "managed",
        ("windows", "macos", "linux"),
        "Connect Google OAuth with an approved OAuth client/registration.",
        "needs_registration",
        "https://developers.google.com/gmail/api",
    ),
    _integration(
        "google_calendar",
        "Google Calendar",
        "Read events, create invitations and manage schedules.",
        "Google",
        ("calendar:read", "calendar:write"),
        ("calendar:read", "calendar:write", "network:outbound"),
        "oauth",
        "managed",
        ("windows", "macos", "linux"),
        "Connect Google OAuth with an approved OAuth client/registration.",
        "needs_registration",
        "https://developers.google.com/calendar",
    ),
    _integration(
        "google_drive",
        "Google Drive",
        "Search, read and share files and folders.",
        "Google",
        ("drive:read", "drive:write", "drive:share"),
        ("drive:read", "drive:write", "network:outbound"),
        "oauth",
        "managed",
        ("windows", "macos", "linux"),
        "Connect Google OAuth with an approved OAuth client/registration.",
        "needs_registration",
        "https://developers.google.com/workspace/drive",
    ),
    _integration(
        "outlook",
        "Microsoft Outlook / Calendar",
        "Read and send mail and manage Microsoft 365 calendars.",
        "Microsoft",
        ("email:read", "email:send", "calendar:read", "calendar:write"),
        ("email:read", "email:send", "calendar:read", "calendar:write", "network:outbound"),
        "oauth",
        "managed",
        ("windows", "macos", "linux"),
        "Connect Microsoft Entra ID OAuth with an approved app registration.",
        "needs_registration",
        "https://learn.microsoft.com/graph/api/overview",
    ),
    _integration(
        "onedrive",
        "Microsoft OneDrive",
        "Search, read and upload files in OneDrive/SharePoint.",
        "Microsoft",
        ("drive:read", "drive:write"),
        ("drive:read", "drive:write", "network:outbound"),
        "oauth",
        "managed",
        ("windows", "macos", "linux"),
        "Connect Microsoft Entra ID OAuth with an approved app registration.",
        "needs_registration",
        "https://learn.microsoft.com/graph/api/overview",
    ),
    _integration(
        "telegram",
        "Telegram",
        "Read messages and send notifications through a user bot.",
        "Telegram",
        ("messaging:read", "messaging:send"),
        ("messaging:read", "messaging:send", "network:outbound"),
        "api_key",
        "managed",
        ("windows", "macos", "linux"),
        "Create a Telegram bot and store its token in an environment variable.",
        "needs_configuration",
        "https://core.telegram.org/bots/api",
    ),
)

_CATALOG_BY_ID = {item.id: item for item in CATALOG}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS connections (
    id TEXT PRIMARY KEY,
    integration_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    server_name TEXT NOT NULL,
    transport TEXT NOT NULL CHECK (transport IN ('stdio', 'streamable_http')),
    command TEXT,
    args TEXT NOT NULL DEFAULT '[]',
    url TEXT,
    headers_env TEXT NOT NULL DEFAULT '{}',
    credential_env TEXT NOT NULL DEFAULT '',
    trusted INTEGER NOT NULL DEFAULT 0,
    last_health TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (integration_id)
);
"""


class IntegrationStore(PersonalStore):
    """Catalog lookups plus persisted, non-secret connection configuration."""

    def __init__(self, path: str | Path | None = None) -> None:
        super().__init__(path)
        with self._transaction() as conn:
            conn.executescript(_SCHEMA)

    # ------------------------------------------------------------------
    def catalog(self) -> list[dict[str, Any]]:
        return [asdict(item) for item in CATALOG]

    def get_integration(self, integration_id: str) -> dict[str, Any] | None:
        item = _CATALOG_BY_ID.get(integration_id)
        return None if item is None else asdict(item)

    # ------------------------------------------------------------------
    def _row_to_connection(self, row: Any) -> dict[str, Any]:
        conn = dict(row)
        conn["enabled"] = bool(conn["enabled"])
        conn["trusted"] = bool(conn["trusted"])
        conn["args"] = json.loads(conn["args"] or "[]")
        conn["headers_env"] = json.loads(conn["headers_env"] or "{}")
        return conn

    def list_connections(self, enabled: bool | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM connections"
        params: list[Any] = []
        if enabled is not None:
            sql += " WHERE enabled = ?"
            params.append(1 if enabled else 0)
        sql += " ORDER BY display_name ASC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_connection(row) for row in rows]

    def get_connection(self, connection_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM connections WHERE id = ?", (connection_id,)
            ).fetchone()
        return None if row is None else self._row_to_connection(row)

    def connect(
        self,
        integration_id: str,
        *,
        server_name: str,
        transport: Literal["stdio", "streamable_http"],
        command: str | None = None,
        args: list[str] | None = None,
        url: str | None = None,
        headers_env: dict[str, str] | None = None,
        credential_env: str = "",
        trusted: bool = False,
        enabled: bool = True,
        display_name: str | None = None,
    ) -> dict[str, Any]:
        integration = _CATALOG_BY_ID.get(integration_id)
        if integration is None:
            raise ValueError(f"unknown integration: {integration_id!r}")
        if integration.status in {"needs_registration", "blocked"}:
            raise ValueError(
                f"{integration.name} is not connectable in this build: "
                f"{integration.setup}. See the integration catalog for the blocker."
            )
        if transport == "stdio" and not command:
            raise ValueError("stdio connections require a command")
        if transport == "streamable_http" and not url:
            raise ValueError("streamable_http connections require a url")
        if any("\r" in value or "\n" in value for value in (command or "", url or "")):
            raise ValueError("command/url must not contain control characters")
        if credential_env and not _is_env_name(credential_env):
            raise ValueError("credential_env must be an environment variable name")
        for header, env_name in (headers_env or {}).items():
            if not _is_env_name(env_name):
                raise ValueError(f"header {header!r} must reference an environment variable name")

        # Executable custom/third-party servers are never trusted implicitly.
        if integration.install == "mcp" and not trusted:
            raise ValueError(
                f"{integration.name} launches executable code; set trusted=True "
                "only after reviewing the server and its permissions"
            )

        existing = self._conn.execute(
            "SELECT id FROM connections WHERE integration_id = ?", (integration_id,)
        ).fetchone()
        if existing is not None:
            raise ValueError(f"{integration.name} is already connected")

        connection_id = uuid.uuid4().hex
        now = iso_utc(datetime.now(UTC))
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO connections "
                "(id, integration_id, display_name, enabled, server_name, transport, "
                "command, args, url, headers_env, credential_env, trusted, "
                "created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    connection_id,
                    integration_id,
                    display_name or integration.name,
                    1 if enabled else 0,
                    server_name,
                    transport,
                    command,
                    json.dumps(list(args or [])),
                    url,
                    json.dumps(dict(headers_env or {}), ensure_ascii=False),
                    credential_env,
                    1 if trusted else 0,
                    now,
                    now,
                ),
            )
        created = self.get_connection(connection_id)
        if created is None:
            raise RuntimeError("failed to load the created connection")
        return created

    def set_enabled(self, connection_id: str, enabled: bool) -> bool:
        with self._transaction() as conn:
            cursor = conn.execute(
                "UPDATE connections SET enabled = ?, updated_at = ? WHERE id = ?",
                (1 if enabled else 0, iso_utc(datetime.now(UTC)), connection_id),
            )
            return cursor.rowcount > 0

    def record_health(
        self,
        connection_id: str,
        healthy: bool,
        *,
        error: str | None = None,
    ) -> bool:
        with self._transaction() as conn:
            safe_error = error[:1000] if error else None
            cursor = conn.execute(
                "UPDATE connections SET last_health = ?, last_error = ?, updated_at = ? "
                "WHERE id = ?",
                (
                    "healthy" if healthy else "unhealthy",
                    safe_error,
                    iso_utc(datetime.now(UTC)),
                    connection_id,
                ),
            )
            return cursor.rowcount > 0

    def disconnect(self, connection_id: str) -> bool:
        with self._transaction() as conn:
            cursor = conn.execute("DELETE FROM connections WHERE id = ?", (connection_id,))
            return cursor.rowcount > 0


def _is_env_name(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value))
