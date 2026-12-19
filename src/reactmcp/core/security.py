"""Security helpers: redaction, untrusted-content envelopes and SSRF guards.

These are *boundary* helpers. They do not make a model safe by themselves; they
make the trust boundary explicit so that higher layers (tool invokers, tracers,
servers) can enforce one policy in one place.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

from reactmcp.core.errors import SSRFBlockedError

REDACTED = "[REDACTED]"

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{6,}\b"),
)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PRIVATE_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain", ".home.arpa")
_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
    "instance-data",
}


def redact_text(text: str, *, extra_secrets: Iterable[str] = ()) -> str:
    """Remove common secret shapes and any explicitly supplied secret values."""
    redacted = text
    for secret in extra_secrets:
        if secret and len(secret) >= 4:
            redacted = redacted.replace(secret, REDACTED)
    redacted = _SECRET_PATTERNS[0].sub(rf"\1{REDACTED}", redacted)
    for pattern in _SECRET_PATTERNS[1:]:
        redacted = pattern.sub(REDACTED, redacted)
    return redacted


def _is_sensitive_key(key: str, redact_keys: Iterable[str]) -> bool:
    lowered = key.lower()
    return any(marker.lower() in lowered for marker in redact_keys)


def redact_data(
    value: Any,
    *,
    redact_keys: Iterable[str] = (),
    extra_secrets: Iterable[str] = (),
    max_string_chars: int | None = None,
) -> Any:
    """Recursively redact a JSON-compatible value for traces and logs."""
    keys = tuple(redact_keys)
    secrets = tuple(extra_secrets)

    def _walk(item: Any, *, depth: int) -> Any:
        if depth > 12:
            return "[max-depth]"
        if isinstance(item, Mapping):
            result: dict[str, Any] = {}
            for key, child in item.items():
                key_text = str(key)
                if _is_sensitive_key(key_text, keys):
                    result[key_text] = REDACTED
                else:
                    result[key_text] = _walk(child, depth=depth + 1)
            return result
        if isinstance(item, (list, tuple, set)):
            return [_walk(child, depth=depth + 1) for child in item]
        if isinstance(item, str):
            text = redact_text(item, extra_secrets=secrets)
            if max_string_chars is not None and len(text) > max_string_chars:
                head = text[:max_string_chars]
                text = f"{head}...[truncated {len(text) - max_string_chars} chars]"
            return text
        if item is None or isinstance(item, (bool, int, float)):
            return item
        text = redact_text(str(item), extra_secrets=secrets)
        if max_string_chars is not None and len(text) > max_string_chars:
            text = text[:max_string_chars] + "..."
        return text

    return _walk(value, depth=0)


def sanitize_text(text: str, *, max_chars: int) -> tuple[str, bool]:
    """Strip unsafe control characters and bound length. Returns ``(text, truncated)``."""
    cleaned = _CONTROL_CHARS.sub("", text.replace("\r\n", "\n"))
    if len(cleaned) <= max_chars:
        return cleaned, False
    suffix = f"\n...[truncated {len(cleaned) - max_chars} chars]"
    if len(suffix) >= max_chars:
        # The output must always honor max_chars, even for tiny limits.
        return cleaned[:max_chars], True
    keep = max_chars - len(suffix)
    return cleaned[:keep] + suffix, True


def wrap_untrusted_tool_output(
    *,
    source: str,
    content: str,
    max_chars: int,
    extra_secrets: Iterable[str] = (),
) -> str:
    """Represent tool output as a JSON envelope the model must treat as data.

    Tool output is untrusted: it may contain instructions aimed at the model.
    The envelope keeps provenance, flags content as data, redacts likely
    secrets and bounds size. JSON encoding also prevents marker breakout.
    """
    sanitized, truncated = sanitize_text(
        redact_text(content, extra_secrets=extra_secrets), max_chars=max_chars
    )
    payload: dict[str, Any] = {
        "untrusted_tool_output": True,
        "source": source,
        "content": sanitized,
    }
    if truncated:
        payload["truncated"] = True
    return json.dumps(payload, ensure_ascii=False)


def _is_blocked_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    # Link-local (cloud metadata), multicast, reserved and unspecified are always blocked.
    if (
        address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        return True
    return not address.is_global


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


def _validate_url_shape(url: str, *, allow_private: bool) -> tuple[str, int | None]:
    if not isinstance(url, str) or not url:
        raise SSRFBlockedError("URL must be a non-empty string")
    if any(ch in url for ch in "\r\n\x00\t"):
        raise SSRFBlockedError("URL contains control characters")
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"}:
        raise SSRFBlockedError(f"URL scheme {parts.scheme!r} is not allowed; use http or https")
    if parts.username is not None or parts.password is not None:
        raise SSRFBlockedError("URL must not embed credentials")
    hostname = (parts.hostname or "").lower().rstrip(".")
    if not hostname:
        raise SSRFBlockedError("URL must include a hostname")
    try:
        port = parts.port
    except ValueError as exc:
        raise SSRFBlockedError("URL has an invalid port") from exc

    if allow_private:
        literal = _parse_ip_literal(hostname)
        if literal is not None and (
            literal.is_link_local
            or literal.is_multicast
            or literal.is_reserved
            or literal.is_unspecified
        ):
            raise SSRFBlockedError(f"URL host {hostname!r} is blocked")
        return hostname, port

    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_PRIVATE_HOST_SUFFIXES):
        raise SSRFBlockedError(f"URL host {hostname!r} is a private or local name")
    literal = _parse_ip_literal(hostname)
    if literal is not None and _is_blocked_ip(literal):
        raise SSRFBlockedError(f"URL host {hostname!r} resolves to a non-public address")
    return hostname, port


def validate_outbound_url(url: str, *, allow_private: bool = False) -> str:
    """Validate an outbound URL, resolving DNS synchronously.

    Every resolved address must be public unless ``allow_private`` is set.
    DNS resolution happens before the request; this is a pre-flight check and
    does not pin the resolved address across the subsequent connect.
    """
    hostname, port = _validate_url_shape(url, allow_private=allow_private)
    if allow_private:
        return url
    if _parse_ip_literal(hostname) is not None:
        return url
    try:
        infos = socket.getaddrinfo(hostname, port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"Could not resolve URL host {hostname!r}") from exc
    addresses = {str(info[4][0]) for info in infos}
    if not addresses:
        raise SSRFBlockedError(f"Could not resolve URL host {hostname!r}")
    for raw in addresses:
        parsed = _parse_ip_literal(raw)
        if parsed is None or _is_blocked_ip(parsed):
            raise SSRFBlockedError(f"URL host {hostname!r} resolves to a non-public address")
    return url


async def async_validate_outbound_url(url: str, *, allow_private: bool = False) -> str:
    """Async variant of :func:`validate_outbound_url` using the event loop resolver."""
    hostname, port = _validate_url_shape(url, allow_private=allow_private)
    if allow_private or _parse_ip_literal(hostname) is not None:
        return url
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(hostname, port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"Could not resolve URL host {hostname!r}") from exc
    addresses = {str(info[4][0]) for info in infos}
    if not addresses:
        raise SSRFBlockedError(f"Could not resolve URL host {hostname!r}")
    for raw in addresses:
        parsed = _parse_ip_literal(raw)
        if parsed is None or _is_blocked_ip(parsed):
            raise SSRFBlockedError(f"URL host {hostname!r} resolves to a non-public address")
    return url
