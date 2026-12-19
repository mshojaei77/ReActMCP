"""Exa web search MCP server.

Run over stdio (default)::

    python servers/exa_web_search.py

or over Streamable HTTP::

    python servers/exa_web_search.py --transport streamable-http --port 8000

Environment variables:
    EXA_API_KEY       required Exa API key
    EXA_TIMEOUT_SECONDS  optional request timeout (default 60)
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

try:  # package import (tests, `python -m servers.exa_web_search`)
    from servers.common import (
        ToolError,
        load_env,
        redact_secret,
        require_env,
        run_server,
        safe_error,
    )
except ImportError:  # direct script execution: `python servers/exa_web_search.py`
    from common import (  # type: ignore[no-redef]
        ToolError,
        load_env,
        redact_secret,
        require_env,
        run_server,
        safe_error,
    )

load_env()

DEFAULT_NUM_RESULTS = 5
MAX_NUM_RESULTS = 100
SUMMARY_QUERY = "Main points and key takeaways"

mcp = MCPServer(
    name="websearch",
    description=(
        "Web search capability using the Exa API with real-time results, domain filters, "
        "required text and publication date filtering."
    ),
    version="2.0.0",
)

_client_cache: dict[tuple[str, float], Any] = {}


def _get_client() -> Any:
    try:
        from exa_py import AsyncExa
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise ToolError(
            "The exa-py package is required. Install it with: pip install 'exa-py'"
        ) from exc
    api_key = require_env("EXA_API_KEY", purpose="Exa web search")
    timeout = float(os.getenv("EXA_TIMEOUT_SECONDS", "60"))
    cache_key = (api_key, timeout)
    client = _client_cache.get(cache_key)
    if client is None:
        client = AsyncExa(api_key=api_key, timeout=timeout)
        _client_cache[cache_key] = client
    return client


def resolve_num_results(num_results: int | None) -> int:
    """Resolve an optional result count.

    ``None`` selects the default; an explicit value (including ``0``) is
    validated rather than silently replaced by the default.
    """
    if num_results is None:
        return DEFAULT_NUM_RESULTS
    if isinstance(num_results, bool) or not isinstance(num_results, int):
        raise ToolError("num_results must be an integer")
    if num_results < 1 or num_results > MAX_NUM_RESULTS:
        raise ToolError(f"num_results must be between 1 and {MAX_NUM_RESULTS}")
    return num_results


def validate_include_text(include_text: str | None) -> list[str] | None:
    if include_text is None:
        return None
    cleaned = include_text.strip()
    if not cleaned:
        raise ToolError("include_text must not be empty when provided")
    return [cleaned]


def resolve_start_date(max_age_days: int | None) -> str | None:
    if max_age_days is None:
        return None
    if isinstance(max_age_days, bool) or not isinstance(max_age_days, int):
        raise ToolError("max_age_days must be an integer")
    if max_age_days < 1:
        raise ToolError("max_age_days must be at least 1")
    start = datetime.now(UTC) - timedelta(days=max_age_days)
    return start.strftime("%Y-%m-%dT%H:%M:%SZ")


def clean_domains(include_domains: list[str] | None) -> list[str] | None:
    if include_domains is None:
        return None
    cleaned: list[str] = []
    for domain in include_domains:
        if not isinstance(domain, str):
            raise ToolError("include_domains must be a list of domain names")
        value = domain.strip().lower()
        if not value:
            continue
        if any(ch in value for ch in " \t\r\n/\\") or "." not in value:
            raise ToolError(f"Invalid domain in include_domains: {domain!r}")
        cleaned.append(value)
    if len(cleaned) != len(include_domains):
        raise ToolError("include_domains entries must be non-empty domain names")
    return cleaned or None


def validate_query(query: str) -> str:
    if not isinstance(query, str) or not query.strip():
        raise ToolError("query must be a non-empty string")
    return query.strip()


async def _search(
    *,
    query: str,
    num_results: int | None,
    include_domains: list[str] | None,
    include_text: str | None,
    max_age_days: int | None,
) -> str:
    cleaned_query = validate_query(query)
    resolved_count = resolve_num_results(num_results)
    domains = clean_domains(include_domains)
    text_filter = validate_include_text(include_text)
    start_date = resolve_start_date(max_age_days)
    try:
        client = _get_client()
        kwargs: dict[str, Any] = {
            "num_results": resolved_count,
            "contents": {"summary": {"query": SUMMARY_QUERY}},
        }
        if domains is not None:
            kwargs["include_domains"] = domains
        if text_filter is not None:
            kwargs["include_text"] = text_filter
        if start_date is not None:
            kwargs["start_published_date"] = start_date
        results = await client.search(cleaned_query, **kwargs)
        return format_search_results(results)
    except ToolError:
        raise
    except Exception as exc:
        message = safe_error(exc)
        message = redact_secret(message, os.getenv("EXA_API_KEY"))
        raise ToolError(f"Exa search failed: {message}") from exc


@mcp.tool(
    name="search_web",
    description=(
        "Search the web using the Exa API. Returns markdown-formatted results with titles, "
        "URLs, publication dates and summaries."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
)
async def search_web(query: str, num_results: int | None = None) -> str:
    """Search the web and return formatted results.

    Args:
        query: The search query.
        num_results: Optional number of results (1-100, default 5).
    """
    return await _search(
        query=query,
        num_results=num_results,
        include_domains=None,
        include_text=None,
        max_age_days=None,
    )


@mcp.tool(
    name="advanced_search_web",
    description=(
        "Advanced Exa web search with domain filters, required text and a maximum "
        "publication age in days. Returns markdown-formatted results."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
)
async def advanced_search_web(
    query: str,
    num_results: int | None = None,
    include_domains: list[str] | None = None,
    include_text: str | None = None,
    max_age_days: int | None = None,
) -> str:
    """Search the web with filters and return formatted results.

    Args:
        query: The search query.
        num_results: Optional number of results (1-100, default 5).
        include_domains: Optional list of domains to restrict results to.
        include_text: Optional text that results should contain.
        max_age_days: Optional maximum age of results in days.
    """
    return await _search(
        query=query,
        num_results=num_results,
        include_domains=include_domains,
        include_text=include_text,
        max_age_days=max_age_days,
    )


def _get_attr(result: Any, name: str, default: Any = None) -> Any:
    if isinstance(result, dict):
        return result.get(name, default)
    return getattr(result, name, default)


def format_search_results(search_results: Any) -> str:
    """Format Exa search results as markdown."""
    results = getattr(search_results, "results", None)
    if results is None and isinstance(search_results, dict):
        results = search_results.get("results")
    if not results:
        return "No results found."
    lines = ["### Search Results:", ""]
    for index, result in enumerate(results, start=1):
        title = _get_attr(result, "title") or "No title"
        url = _get_attr(result, "url") or ""
        published = _get_attr(result, "published_date")
        date_suffix = f" (Published: {published})" if published else ""
        lines.append(f"**{index}.** [{title}]({url}){date_suffix}")
        summary = _get_attr(result, "summary")
        if summary:
            summary_text = " ".join(str(summary).split())
            lines.append(f"> **Summary:** {summary_text}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


if __name__ == "__main__":
    run_server(mcp)
