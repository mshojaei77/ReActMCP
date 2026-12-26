"""Firecrawl MCP server (v2 async client).

Run over stdio (default)::

    python servers/fire_crawl.py

or over Streamable HTTP::

    python servers/fire_crawl.py --transport streamable-http --port 8000

Environment variables:
    FIRECRAWL_API_KEY          required Firecrawl API key
    FIRECRAWL_API_URL          optional API base URL (default https://api.firecrawl.dev)
    FIRECRAWL_TIMEOUT_SECONDS  optional request timeout in seconds (default 120)
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

try:  # package import (tests, `python -m servers.fire_crawl`)
    from servers.common import (
        ToolError,
        format_json,
        load_env,
        redact_secret,
        require_env,
        run_server,
        safe_error,
        validate_public_url,
    )
except ImportError:  # direct script execution: `python servers/fire_crawl.py`
    from common import (  # type: ignore[no-redef]
        ToolError,
        format_json,
        load_env,
        redact_secret,
        require_env,
        run_server,
        safe_error,
        validate_public_url,
    )

load_env()

DEFAULT_FORMATS = ["markdown"]
READ_ANNOTATIONS = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

mcp = MCPServer(
    name="firecrawl",
    description=(
        "Web scraping, crawling, mapping and structured extraction using the Firecrawl API."
    ),
    version="2.0.0",
)

_client_cache: dict[tuple[str, str, float], Any] = {}


def _get_client() -> Any:
    try:
        from firecrawl.v2.client_async import AsyncFirecrawlClient
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise ToolError(
            "The firecrawl-py package is required. Install it with: pip install 'firecrawl-py'"
        ) from exc
    api_key = require_env("FIRECRAWL_API_KEY", purpose="Firecrawl tools")
    api_url = os.getenv("FIRECRAWL_API_URL", "https://api.firecrawl.dev").rstrip("/")
    timeout = float(os.getenv("FIRECRAWL_TIMEOUT_SECONDS", "120"))
    cache_key = (api_key, api_url, timeout)
    client = _client_cache.get(cache_key)
    if client is None:
        client = AsyncFirecrawlClient(api_key=api_key, api_url=api_url, timeout=timeout)
        _client_cache[cache_key] = client
    return client


def _tool_failure(action: str, exc: BaseException) -> ToolError:
    message = safe_error(exc)
    message = redact_secret(message, os.getenv("FIRECRAWL_API_KEY"))
    return ToolError(f"Firecrawl {action} failed: {message}")


def clean_formats(formats: list[str] | None) -> list[str]:
    if formats is None:
        return list(DEFAULT_FORMATS)
    if not isinstance(formats, list) or not formats:
        raise ToolError("formats must be a non-empty list of format names")
    cleaned: list[str] = []
    for value in formats:
        if not isinstance(value, str) or not value.strip():
            raise ToolError("formats entries must be non-empty strings")
        cleaned.append(value.strip())
    return cleaned


def clean_limit(limit: int, *, low: int, high: int, name: str) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ToolError(f"{name} must be an integer")
    if limit < low or limit > high:
        raise ToolError(f"{name} must be between {low} and {high}")
    return limit


def _document_fields(document: Any) -> tuple[str | None, str | None, str | None]:
    metadata = getattr(document, "metadata", None)
    title = getattr(document, "title", None) or getattr(metadata, "title", None)
    description = getattr(document, "description", None) or getattr(metadata, "description", None)
    url = (
        getattr(document, "url", None)
        or getattr(metadata, "url", None)
        or getattr(metadata, "source_url", None)
    )
    return (
        str(title) if title else None,
        str(description) if description else None,
        str(url) if url else None,
    )


def format_scraped_document(document: Any, *, requested_url: str, formats: list[str]) -> str:
    title, description, source_url = _document_fields(document)
    markdown = getattr(document, "markdown", None)
    body = markdown
    if not body and "html" in formats:
        body = getattr(document, "html", None)
    if not body and "rawHtml" in formats:
        body = getattr(document, "raw_html", None)
    if not body and getattr(document, "json", None) is not None:
        body = format_json(document.json)
    if not body:
        body = format_json(
            {
                key: getattr(document, key)
                for key in ("summary", "links", "metadata")
                if getattr(document, key, None)
            }
        )

    lines = [f"# {title or 'Scraped Content'}", ""]
    if description:
        lines.extend([f"*{description}*", ""])
    lines.extend([f"**Source URL:** {source_url or requested_url}", "", "---", "", str(body)])
    return "\n".join(lines)


def format_crawl_job(job: Any) -> str:
    status = getattr(job, "status", None) or "unknown"
    total = getattr(job, "total", 0) or 0
    completed = getattr(job, "completed", 0) or 0
    credits = getattr(job, "credits_used", 0) or 0
    lines = [
        "# Crawl Status",
        "",
        f"**Job ID:** {getattr(job, 'id', None) or 'unknown'}",
        f"**Current Status:** {status}",
        f"**Total Pages:** {total}",
        f"**Completed Pages:** {completed}",
        f"**Credits Used:** {credits}",
    ]
    expires = getattr(job, "expires_at", None)
    if expires:
        lines.append(f"**Expires At:** {expires}")
    warning = getattr(job, "warning", None)
    if warning:
        lines.extend(["", f"**Warning:** {warning}"])
    data = getattr(job, "data", None) or []
    if isinstance(data, list) and data:
        lines.extend(["", f"## Crawled Pages: {len(data)}", ""])
        for index, page in enumerate(data, start=1):
            title, _description, url = _document_fields(page)
            lines.append(f"{index}. **{title or 'Unknown Title'}**")
            lines.append(f"   URL: {url or 'Unknown URL'}")
    return "\n".join(lines)


def format_mapped_links(links: list[Any]) -> str:
    lines = ["# Website Map Results", "", f"Found {len(links)} links:", ""]
    for index, link in enumerate(links, start=1):
        if isinstance(link, str):
            lines.append(f"{index}. {link}")
            continue
        url = getattr(link, "url", None) or (link.get("url") if isinstance(link, dict) else None)
        if not url:
            continue
        title = getattr(link, "title", None)
        suffix = f" — {title}" if title else ""
        lines.append(f"{index}. {url}{suffix}")
    return "\n".join(lines)


@mcp.tool(
    name="scrape_url",
    description="Scrape a single web page and return its content in the requested formats.",
    annotations=READ_ANNOTATIONS,
)
async def scrape_url(url: str, formats: list[str] | None = None) -> str:
    """Scrape one page.

    Args:
        url: Public http(s) URL of the page to scrape.
        formats: Optional output formats (default ["markdown"]).
    """
    target = await validate_public_url(url)
    cleaned_formats = clean_formats(formats)
    try:
        client = _get_client()
        document = await client.scrape(target, formats=cleaned_formats)
    except ToolError:
        raise
    except Exception as exc:
        raise _tool_failure("scrape", exc) from exc
    if document is None:
        raise ToolError("Firecrawl returned no document for the requested URL")
    return format_scraped_document(document, requested_url=target, formats=cleaned_formats)


@mcp.tool(
    name="crawl_website",
    description="Start an asynchronous crawl job for a website and return its job ID.",
    annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=False, openWorldHint=True),
)
async def crawl_website(
    url: str,
    limit: int = 10,
    max_depth: int = 2,
    formats: list[str] | None = None,
) -> str:
    """Start a crawl job.

    Args:
        url: Public http(s) starting URL.
        limit: Maximum pages to crawl (1-100).
        max_depth: Maximum crawl depth (0-10).
        formats: Optional scrape formats per page (default ["markdown"]).
    """
    target = await validate_public_url(url)
    cleaned_limit = clean_limit(limit, low=1, high=100, name="limit")
    cleaned_depth = clean_limit(max_depth, low=0, high=10, name="max_depth")
    cleaned_formats = clean_formats(formats)
    try:
        client = _get_client()
        response = await client.start_crawl(
            target,
            limit=cleaned_limit,
            max_discovery_depth=cleaned_depth,
            scrape_options={"formats": cleaned_formats},
        )
    except ToolError:
        raise
    except Exception as exc:
        raise _tool_failure("crawl", exc) from exc
    job_id = getattr(response, "id", None)
    if not job_id:
        raise ToolError("Firecrawl did not return a crawl job ID")
    return (
        "# Crawl Job Started\n\n"
        f"**Job ID:** {job_id}\n\n"
        "Check progress with the `check_crawl_status` tool using this job ID."
    )


@mcp.tool(
    name="check_crawl_status",
    description="Check the status and results of a Firecrawl crawl job.",
    annotations=READ_ANNOTATIONS,
)
async def check_crawl_status(job_id: str) -> str:
    """Check a crawl job.

    Args:
        job_id: The crawl job ID returned by crawl_website.
    """
    cleaned = job_id.strip() if isinstance(job_id, str) else ""
    if not cleaned:
        raise ToolError("job_id must be a non-empty string")
    if any(ch in cleaned for ch in "\r\n\x00\t /\\"):
        raise ToolError("job_id contains invalid characters")
    try:
        client = _get_client()
        job = await client.get_crawl_status(cleaned)
    except ToolError:
        raise
    except Exception as exc:
        raise _tool_failure("crawl status check", exc) from exc
    if job is None:
        raise ToolError("Firecrawl returned no status for the crawl job")
    return format_crawl_job(job)


@mcp.tool(
    name="map_website",
    description="Discover the links available on a website.",
    annotations=READ_ANNOTATIONS,
)
async def map_website(url: str, include_subdomains: bool = True) -> str:
    """Map a website.

    Args:
        url: Public http(s) URL of the site to map.
        include_subdomains: Whether to include subdomains.
    """
    target = await validate_public_url(url)
    try:
        client = _get_client()
        data = await client.map(target, include_subdomains=include_subdomains)
    except ToolError:
        raise
    except Exception as exc:
        raise _tool_failure("map", exc) from exc
    if data is None:
        raise ToolError("Firecrawl returned no map results")
    links = getattr(data, "links", None) or []
    return format_mapped_links(links)


@mcp.tool(
    name="extract_structured_data",
    description="Extract structured data from one or more pages using a JSON schema.",
    annotations=READ_ANNOTATIONS,
)
async def extract_structured_data(
    urls: list[str],
    prompt: str,
    schema: dict[str, Any],
) -> str:
    """Extract structured data.

    Args:
        urls: Public http(s) URLs to extract from.
        prompt: Description of the data to extract.
        schema: JSON schema describing the extracted data.
    """
    if not isinstance(urls, list) or not urls:
        raise ToolError("urls must be a non-empty list of URLs")
    if len(urls) > 10:
        raise ToolError("urls accepts at most 10 URLs per request")
    targets = [await validate_public_url(url) for url in urls]
    if not isinstance(prompt, str) or not prompt.strip():
        raise ToolError("prompt must be a non-empty string")
    if not isinstance(schema, dict) or not schema:
        raise ToolError("schema must be a non-empty JSON schema object")
    try:
        client = _get_client()
        response = await client.extract(urls=targets, prompt=prompt.strip(), schema=schema)
    except ToolError:
        raise
    except Exception as exc:
        raise _tool_failure("extraction", exc) from exc
    if response is None:
        raise ToolError("Firecrawl returned no extraction response")
    if not getattr(response, "success", False):
        error = getattr(response, "error", None) or "extraction was not successful"
        raise ToolError(f"Firecrawl extraction failed: {error}")
    data = getattr(response, "data", None)
    rendered = format_json(data if data is not None else {})
    return f"# Extracted Structured Data\n\n```json\n{rendered}\n```"


if __name__ == "__main__":
    run_server(mcp)
