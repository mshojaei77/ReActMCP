"""Shared helpers for the standalone MCP servers.

The servers in this directory are intentionally self-contained: they depend on
the MCP SDK, ``python-dotenv`` and their provider SDK, not on the ``reactmcp``
agent package, so each one can be deployed or run on its own.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import os
import re
import socket
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain", ".home.arpa")
_BLOCKED_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
    "instance-data",
}


def load_env() -> None:
    """Load ``.env`` without overriding variables already set in the environment."""
    load_dotenv(override=False)


def require_env(name: str, *, purpose: str) -> str:
    """Return a required environment variable or raise a clear ``ToolError``."""
    value = os.getenv(name, "").strip()
    if not value:
        raise ToolError(
            f"Missing {name}. Set it in the environment or a .env file to use {purpose}."
        )
    return value


def safe_error(exc: BaseException, *, limit: int = 300) -> str:
    """Return a bounded, control-character-free description of an exception."""
    text = _CONTROL_RE.sub("", f"{type(exc).__name__}: {exc}")
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text


def redact_secret(text: str, secret: str | None) -> str:
    if secret and len(secret) >= 4:
        return text.replace(secret, "[REDACTED]")
    return text


def _is_blocked_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if (
        address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        return True
    return not address.is_global


async def validate_public_url(url: str) -> str:
    """Pre-flight check for URLs accepted by server tools.

    Rejects non-http(s) schemes, embedded credentials, control characters,
    local hostnames and any host that resolves to a non-public address. DNS
    resolution happens before the request and does not pin the address, so this
    is a pre-flight guard rather than a complete network sandbox.
    """
    if not isinstance(url, str) or not url.strip():
        raise ToolError("URL must be a non-empty string")
    if any(ch in url for ch in "\r\n\x00\t"):
        raise ToolError("URL contains control characters")
    candidate = url.strip()
    parts = urlsplit(candidate)
    if parts.scheme not in {"http", "https"}:
        raise ToolError("URL scheme must be http or https")
    if parts.username is not None or parts.password is not None:
        raise ToolError("URL must not contain embedded credentials")
    hostname = (parts.hostname or "").lower().rstrip(".")
    if not hostname:
        raise ToolError("URL must include a hostname")
    try:
        port = parts.port
    except ValueError as exc:
        raise ToolError("URL has an invalid port") from exc
    if hostname in _BLOCKED_HOSTS or hostname.endswith(_PRIVATE_SUFFIXES):
        raise ToolError(f"URL host {hostname!r} is a private or local name and is blocked")

    literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None
    try:
        literal = ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        if _is_blocked_ip(literal):
            raise ToolError(f"URL host {hostname!r} is not a public address")
        return candidate

    loop = asyncio.get_running_loop()
    default_port = 443 if parts.scheme == "https" else 80
    try:
        infos = await loop.getaddrinfo(hostname, port or default_port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ToolError(f"Could not resolve URL host {hostname!r}") from exc
    addresses = {str(info[4][0]) for info in infos}
    if not addresses:
        raise ToolError(f"Could not resolve URL host {hostname!r}")
    for raw in addresses:
        parsed = ipaddress.ip_address(raw.split("%")[0])
        if _is_blocked_ip(parsed):
            raise ToolError(f"URL host {hostname!r} resolves to a non-public address")
    return candidate


def run_server(server: MCPServer, argv: Sequence[str] | None = None) -> None:
    """Run an MCP server over stdio (default) or Streamable HTTP.

    CLI flags ``--transport stdio|streamable-http``, ``--host``, ``--port`` and
    ``--path`` are also readable from ``MCP_TRANSPORT``, ``MCP_HOST``,
    ``MCP_PORT`` and ``MCP_PATH`` environment variables.
    """
    parser = argparse.ArgumentParser(description=f"Run the {server.name} MCP server")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default=os.getenv("MCP_TRANSPORT", "stdio"),
        help="Transport to serve (default: stdio, or MCP_TRANSPORT)",
    )
    parser.add_argument(
        "--host",
        default=os.getenv("MCP_HOST", "127.0.0.1"),
        help="Bind host for streamable-http (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("MCP_PORT", "8000")),
        help="Bind port for streamable-http (default: 8000)",
    )
    parser.add_argument(
        "--path",
        default=os.getenv("MCP_PATH", "/mcp"),
        help="HTTP path for streamable-http (default: /mcp)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.transport == "stdio":
        server.run(transport="stdio")
    else:
        server.run(
            transport="streamable-http",
            host=args.host,
            port=args.port,
            streamable_http_path=args.path,
        )


def format_json(data: Any) -> str:
    import json

    return json.dumps(data, indent=2, ensure_ascii=False, default=str)


__all__ = [
    "ToolError",
    "format_json",
    "load_env",
    "redact_secret",
    "require_env",
    "run_server",
    "safe_error",
    "validate_public_url",
]
