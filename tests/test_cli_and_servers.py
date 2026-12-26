"""CLI and standalone MCP server tests (network-free with fake provider clients)."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from servers import common, exa_web_search, fire_crawl

from reactmcp import cli
from reactmcp.agents.runtime import RunResult
from reactmcp.core.config import load_config
from tests.helpers import base_config_data, deep_merge, write_config


@pytest.fixture(autouse=True)
def _clear_server_client_caches() -> Iterator[None]:
    exa_web_search._client_cache.clear()
    fire_crawl._client_cache.clear()
    yield
    exa_web_search._client_cache.clear()
    fire_crawl._client_cache.clear()


# ---------------------------------------------------------------------------
# servers/common.py
# ---------------------------------------------------------------------------


class TestServerCommonHelpers:
    def test_safe_error_is_bounded_and_strips_control_characters(self) -> None:
        text = common.safe_error(ValueError("bad\x00\n\tvalue"))
        assert text == "ValueError: bad value"
        long_text = common.safe_error(RuntimeError("x" * 100), limit=12)
        assert len(long_text) == 12
        assert long_text.endswith("...")

    def test_redact_secret(self) -> None:
        assert common.redact_secret("key=abcd1234", "abcd1234") == "key=[REDACTED]"
        assert common.redact_secret("plain", None) == "plain"
        assert common.redact_secret("abc", "abc") == "abc"

    def test_require_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("REACTMCP_SERVER_TEST_KEY", raising=False)
        with pytest.raises(common.ToolError, match="Missing REACTMCP_SERVER_TEST_KEY"):
            common.require_env("REACTMCP_SERVER_TEST_KEY", purpose="testing")
        monkeypatch.setenv("REACTMCP_SERVER_TEST_KEY", "  value  ")
        assert common.require_env("REACTMCP_SERVER_TEST_KEY", purpose="testing") == "value"
        monkeypatch.setenv("REACTMCP_SERVER_TEST_KEY", "   ")
        with pytest.raises(common.ToolError):
            common.require_env("REACTMCP_SERVER_TEST_KEY", purpose="testing")

    def test_format_json(self) -> None:
        assert common.format_json({"b": 1, "a": "é"}) == '{\n  "b": 1,\n  "a": "é"\n}'

    def test_load_env_does_not_override_process_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / ".env").write_text(
            "REACTMCP_LOAD_ENV_EXISTING=from-file\nREACTMCP_LOAD_ENV_NEW=file-value\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("REACTMCP_LOAD_ENV_EXISTING", "from-process")
        monkeypatch.delenv("REACTMCP_LOAD_ENV_NEW", raising=False)

        from dotenv import load_dotenv

        calls: list[bool | None] = []

        def fake_load_dotenv(*, override: bool | None = None) -> bool:
            calls.append(override)
            return load_dotenv(dotenv_path=tmp_path / ".env", override=override)

        monkeypatch.setattr(common, "load_dotenv", fake_load_dotenv)

        common.load_env()

        import os

        assert calls == [False]
        assert os.environ["REACTMCP_LOAD_ENV_EXISTING"] == "from-process"
        assert os.environ["REACTMCP_LOAD_ENV_NEW"] == "file-value"

    @pytest.mark.parametrize(
        "url",
        [
            "",
            "   ",
            "ftp://example.com/file",
            "file:///etc/passwd",
            "https://user:pass@example.com/",
            "http://localhost/",
            "http://api.localhost/",
            "http://service.local/",
            "http://metadata.google.internal/",
            "http://127.0.0.1/",
            "http://10.1.2.3/",
            "http://169.254.169.254/latest/meta-data/",
            "http://0.0.0.0/",
            "http://[::1]/",
            "http://[::ffff:127.0.0.1]/",
            "https://example.com/\nInjected: yes",
            "https://example.com:99999/",
            "https:///missing-host",
        ],
    )
    async def test_validate_public_url_rejects_unsafe_urls(self, url: str) -> None:
        with pytest.raises(common.ToolError):
            await common.validate_public_url(url)

    async def test_validate_public_url_allows_public_literal(self) -> None:
        url = "https://93.184.216.34/path?q=1"
        assert await common.validate_public_url(url) == url

    async def test_validate_public_url_checks_dns_answers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        loop = asyncio.get_running_loop()

        async def public_lookup(host: str, port: int, **kwargs: Any) -> list[tuple[Any, ...]]:
            del host, kwargs
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

        monkeypatch.setattr(loop, "getaddrinfo", public_lookup)
        assert (
            await common.validate_public_url("https://example.com/page")
            == "https://example.com/page"
        )

        async def mixed_lookup(host: str, port: int, **kwargs: Any) -> list[tuple[Any, ...]]:
            del host, kwargs
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port)),
            ]

        monkeypatch.setattr(loop, "getaddrinfo", mixed_lookup)
        with pytest.raises(common.ToolError, match="non-public"):
            await common.validate_public_url("https://example.com/page")

        async def empty_lookup(host: str, port: int, **kwargs: Any) -> list[tuple[Any, ...]]:
            del host, port, kwargs
            return []

        monkeypatch.setattr(loop, "getaddrinfo", empty_lookup)
        with pytest.raises(common.ToolError, match="Could not resolve"):
            await common.validate_public_url("https://example.com/page")

        async def failing_lookup(host: str, port: int, **kwargs: Any) -> list[tuple[Any, ...]]:
            raise socket.gaierror("name not known")

        monkeypatch.setattr(loop, "getaddrinfo", failing_lookup)
        with pytest.raises(common.ToolError, match="Could not resolve"):
            await common.validate_public_url("https://example.com/page")


class TestRunServerArguments:
    class FakeServer:
        name = "fake-server"

        def __init__(self) -> None:
            self.runs: list[dict[str, Any]] = []

        def run(self, **kwargs: Any) -> None:
            self.runs.append(kwargs)

    def test_stdio_and_streamable_http_flags_forwarded(self) -> None:
        server = self.FakeServer()
        common.run_server(server, argv=[])  # type: ignore[arg-type]
        common.run_server(
            server,
            argv=[
                "--transport",
                "streamable-http",
                "--host",
                "127.0.0.2",
                "--port",
                "9000",
                "--path",
                "/custom",
            ],
        )  # type: ignore[arg-type]
        assert server.runs == [
            {"transport": "stdio"},
            {
                "transport": "streamable-http",
                "host": "127.0.0.2",
                "port": 9000,
                "streamable_http_path": "/custom",
            },
        ]

    def test_environment_defaults(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
        monkeypatch.setenv("MCP_HOST", "127.0.0.2")
        monkeypatch.setenv("MCP_PORT", "9100")
        monkeypatch.setenv("MCP_PATH", "/env-path")
        server = self.FakeServer()
        common.run_server(server, argv=[])  # type: ignore[arg-type]
        assert server.runs == [
            {
                "transport": "streamable-http",
                "host": "127.0.0.2",
                "port": 9100,
                "streamable_http_path": "/env-path",
            }
        ]


# ---------------------------------------------------------------------------
# Exa standalone server
# ---------------------------------------------------------------------------


class FakeExaClient:
    def __init__(self) -> None:
        self.search_calls: list[tuple[str, dict[str, Any]]] = []
        self.response: Any = SimpleNamespace(results=[])
        self.error: BaseException | None = None
        self.awaited = False

    async def search(self, query: str, **kwargs: Any) -> Any:
        self.search_calls.append((query, dict(kwargs)))
        await asyncio.sleep(0)
        self.awaited = True
        if self.error is not None:
            raise self.error
        return self.response


class FakeExaFactory:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.client = FakeExaClient()

    def __call__(self, **kwargs: Any) -> FakeExaClient:
        self.created.append(dict(kwargs))
        return self.client


def _install_fake_exa(monkeypatch: pytest.MonkeyPatch) -> FakeExaFactory:
    import exa_py

    factory = FakeExaFactory()
    monkeypatch.setattr(exa_py, "AsyncExa", factory)
    return factory


class TestExaServer:
    def test_validation_helpers(self) -> None:
        assert exa_web_search.resolve_num_results(None) == 5
        assert exa_web_search.resolve_num_results(1) == 1
        assert exa_web_search.resolve_num_results(100) == 100
        for bad in (0, -1, 101, True, "5"):
            with pytest.raises(common.ToolError, match="num_results"):
                exa_web_search.resolve_num_results(bad)  # type: ignore[arg-type]

        assert exa_web_search.validate_include_text(None) is None
        assert exa_web_search.validate_include_text("  hello ") == ["hello"]
        with pytest.raises(common.ToolError, match="include_text"):
            exa_web_search.validate_include_text("   ")

        assert exa_web_search.resolve_start_date(None) is None
        start = exa_web_search.resolve_start_date(7)
        assert start is not None and start.endswith("Z") and "T" in start
        for bad in (0, -3, True, "7"):
            with pytest.raises(common.ToolError, match="max_age_days"):
                exa_web_search.resolve_start_date(bad)  # type: ignore[arg-type]

        assert exa_web_search.clean_domains(None) is None
        assert exa_web_search.clean_domains([]) is None
        assert exa_web_search.clean_domains([" Example.com ", "docs.python.org"]) == [
            "example.com",
            "docs.python.org",
        ]
        for bad_domains in (["not-a-domain"], ["a.com/path"], ["a b.com"], [""], [123]):
            with pytest.raises(common.ToolError):
                exa_web_search.clean_domains(bad_domains)  # type: ignore[arg-type]

        assert exa_web_search.validate_query("  cats  ") == "cats"
        for bad_query in ("", "   "):
            with pytest.raises(common.ToolError, match="query"):
                exa_web_search.validate_query(bad_query)

    def test_format_search_results(self) -> None:
        assert exa_web_search.format_search_results(SimpleNamespace(results=[])) == (
            "No results found."
        )
        response = SimpleNamespace(
            results=[
                SimpleNamespace(
                    title="Example",
                    url="https://example.com/a",
                    published_date="2025-01-02",
                    summary="Line one\nLine two",
                ),
                {"title": None, "url": "https://example.com/b"},
            ]
        )
        rendered = exa_web_search.format_search_results(response)
        assert "**1.** [Example](https://example.com/a) (Published: 2025-01-02)" in rendered
        assert "> **Summary:** Line one Line two" in rendered
        assert "**2.** [No title](https://example.com/b)" in rendered
        assert exa_web_search.format_search_results({"results": []}) == "No results found."

    async def test_search_calls_async_client_and_formats_results(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EXA_API_KEY", "exa-secret-key")
        monkeypatch.setenv("EXA_TIMEOUT_SECONDS", "12.5")
        factory = _install_fake_exa(monkeypatch)
        factory.client.response = SimpleNamespace(
            results=[
                SimpleNamespace(
                    title="Result",
                    url="https://example.com/result",
                    published_date=None,
                    summary="Summary text",
                )
            ]
        )

        output = await exa_web_search.search_web("  test query  ", 3)

        assert "### Search Results:" in output
        assert "[Result](https://example.com/result)" in output
        assert "Summary text" in output
        assert factory.client.awaited is True
        assert factory.created == [{"api_key": "exa-secret-key", "timeout": 12.5}]
        assert factory.client.search_calls == [
            (
                "test query",
                {
                    "num_results": 3,
                    "contents": {"summary": {"query": exa_web_search.SUMMARY_QUERY}},
                },
            )
        ]

    async def test_advanced_search_filters_and_defaults(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EXA_API_KEY", "exa-secret-key")
        monkeypatch.delenv("EXA_TIMEOUT_SECONDS", raising=False)
        factory = _install_fake_exa(monkeypatch)
        factory.client.response = {"results": []}

        output = await exa_web_search.advanced_search_web(
            "python",
            num_results=None,
            include_domains=["Example.com"],
            include_text=" release ",
            max_age_days=30,
        )

        assert output == "No results found."
        query, kwargs = factory.client.search_calls[0]
        assert query == "python"
        assert kwargs["num_results"] == 5
        assert kwargs["include_domains"] == ["example.com"]
        assert kwargs["include_text"] == ["release"]
        assert kwargs["start_published_date"].endswith("Z")
        assert factory.created == [{"api_key": "exa-secret-key", "timeout": 60.0}]

    async def test_zero_num_results_is_rejected_before_client_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EXA_API_KEY", "exa-secret-key")
        factory = _install_fake_exa(monkeypatch)
        with pytest.raises(common.ToolError, match="between 1 and 100"):
            await exa_web_search.search_web("query", num_results=0)
        assert factory.created == []
        assert factory.client.search_calls == []

    async def test_missing_api_key_raises_tool_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("EXA_API_KEY", raising=False)
        factory = _install_fake_exa(monkeypatch)
        with pytest.raises(common.ToolError, match="Missing EXA_API_KEY"):
            await exa_web_search.search_web("query")
        assert factory.created == []

    async def test_upstream_error_is_wrapped_and_redacted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = "exa-super-secret-value"
        monkeypatch.setenv("EXA_API_KEY", secret)
        factory = _install_fake_exa(monkeypatch)
        factory.client.error = RuntimeError(f"upstream rejected key {secret}")
        with pytest.raises(common.ToolError) as exc_info:
            await exa_web_search.search_web("query")
        message = str(exc_info.value)
        assert message.startswith("Exa search failed: RuntimeError:")
        assert secret not in message
        assert "[REDACTED]" in message

    async def test_client_is_cached_by_key_and_timeout(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EXA_API_KEY", "key-one")
        monkeypatch.setenv("EXA_TIMEOUT_SECONDS", "10")
        factory = _install_fake_exa(monkeypatch)
        await exa_web_search.search_web("one")
        await exa_web_search.search_web("two")
        assert len(factory.created) == 1
        monkeypatch.setenv("EXA_TIMEOUT_SECONDS", "20")
        await exa_web_search.search_web("three")
        assert len(factory.created) == 2
        monkeypatch.setenv("EXA_API_KEY", "key-two")
        await exa_web_search.search_web("four")
        assert len(factory.created) == 3

    async def test_tool_schema_and_annotations(self) -> None:
        tools = {tool.name: tool for tool in await exa_web_search.mcp.list_tools()}
        assert set(tools) == {"search_web", "advanced_search_web"}
        search = tools["search_web"]
        assert search.annotations is not None
        assert search.annotations.read_only_hint is True
        assert search.annotations.open_world_hint is True
        assert search.input_schema["required"] == ["query"]
        assert set(search.input_schema["properties"]) == {"query", "num_results"}
        advanced = tools["advanced_search_web"]
        assert set(advanced.input_schema["properties"]) == {
            "query",
            "num_results",
            "include_domains",
            "include_text",
            "max_age_days",
        }


# ---------------------------------------------------------------------------
# Firecrawl standalone server
# ---------------------------------------------------------------------------


class FakeFirecrawlClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.scrape_response: Any = None
        self.scrape_error: BaseException | None = None
        self.crawl_response: Any = SimpleNamespace(id="job-1")
        self.crawl_error: BaseException | None = None
        self.status_response: Any = None
        self.status_error: BaseException | None = None
        self.map_response: Any = None
        self.map_error: BaseException | None = None
        self.extract_response: Any = None
        self.extract_error: BaseException | None = None

    async def scrape(self, url: str, *, formats: list[str]) -> Any:
        self.calls.append(("scrape", {"url": url, "formats": formats}))
        await asyncio.sleep(0)
        if self.scrape_error is not None:
            raise self.scrape_error
        return self.scrape_response

    async def start_crawl(
        self,
        url: str,
        *,
        limit: int,
        max_discovery_depth: int,
        scrape_options: dict[str, Any],
    ) -> Any:
        self.calls.append(
            (
                "start_crawl",
                {
                    "url": url,
                    "limit": limit,
                    "max_discovery_depth": max_discovery_depth,
                    "scrape_options": scrape_options,
                },
            )
        )
        if self.crawl_error is not None:
            raise self.crawl_error
        return self.crawl_response

    async def get_crawl_status(self, job_id: str) -> Any:
        self.calls.append(("get_crawl_status", {"job_id": job_id}))
        if self.status_error is not None:
            raise self.status_error
        return self.status_response

    async def map(self, url: str, *, include_subdomains: bool) -> Any:
        self.calls.append(("map", {"url": url, "include_subdomains": include_subdomains}))
        if self.map_error is not None:
            raise self.map_error
        return self.map_response

    async def extract(self, **kwargs: Any) -> Any:
        self.calls.append(("extract", dict(kwargs)))
        if self.extract_error is not None:
            raise self.extract_error
        return self.extract_response


class FakeFirecrawlFactory:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.client = FakeFirecrawlClient()

    def __call__(self, **kwargs: Any) -> FakeFirecrawlClient:
        self.created.append(dict(kwargs))
        return self.client


def _install_fake_firecrawl(monkeypatch: pytest.MonkeyPatch) -> FakeFirecrawlFactory:
    from firecrawl.v2 import client_async

    factory = FakeFirecrawlFactory()
    monkeypatch.setattr(client_async, "AsyncFirecrawlClient", factory)
    return factory


PUBLIC_URL = "https://93.184.216.34/page"


class TestFirecrawlServer:
    def test_validation_helpers(self) -> None:
        assert fire_crawl.clean_formats(None) == ["markdown"]
        assert fire_crawl.clean_formats([" markdown ", "html"]) == ["markdown", "html"]
        for bad in ([], [""], [1], "markdown"):
            with pytest.raises(common.ToolError):
                fire_crawl.clean_formats(bad)  # type: ignore[arg-type]

        assert fire_crawl.clean_limit(5, low=1, high=10, name="limit") == 5
        for bad in (0, 11, True, "5"):
            with pytest.raises(common.ToolError, match="limit"):
                fire_crawl.clean_limit(bad, low=1, high=10, name="limit")  # type: ignore[arg-type]

    async def test_scrape_url_success_and_metadata(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-secret-key")
        monkeypatch.setenv("FIRECRAWL_API_URL", "https://firecrawl.example.test/")
        monkeypatch.setenv("FIRECRAWL_TIMEOUT_SECONDS", "30")
        factory = _install_fake_firecrawl(monkeypatch)
        factory.client.scrape_response = SimpleNamespace(
            markdown="# Hello\n\nBody copy",
            title="Example Page",
            description="Page description",
            url=PUBLIC_URL,
        )

        output = await fire_crawl.scrape_url(PUBLIC_URL)

        assert output.startswith("# Example Page")
        assert "*Page description*" in output
        assert f"**Source URL:** {PUBLIC_URL}" in output
        assert "# Hello\n\nBody copy" in output
        assert factory.created == [
            {
                "api_key": "fc-secret-key",
                "api_url": "https://firecrawl.example.test",
                "timeout": 30.0,
            }
        ]
        assert factory.client.calls == [("scrape", {"url": PUBLIC_URL, "formats": ["markdown"]})]

    async def test_scrape_url_html_json_and_metadata_fallbacks(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-secret-key")
        monkeypatch.delenv("FIRECRAWL_API_URL", raising=False)
        monkeypatch.delenv("FIRECRAWL_TIMEOUT_SECONDS", raising=False)
        factory = _install_fake_firecrawl(monkeypatch)

        factory.client.scrape_response = SimpleNamespace(
            markdown=None,
            html="<p>html body</p>",
            raw_html="<p>raw</p>",
            json=None,
            metadata=SimpleNamespace(
                title="Meta Title",
                description="Meta description",
                source_url="https://example.com/source",
            ),
        )
        html_output = await fire_crawl.scrape_url(PUBLIC_URL, formats=["html"])
        assert "# Meta Title" in html_output
        assert "**Source URL:** https://example.com/source" in html_output
        assert "<p>html body</p>" in html_output
        assert factory.created[0] == {
            "api_key": "fc-secret-key",
            "api_url": "https://api.firecrawl.dev",
            "timeout": 120.0,
        }

        factory.client.scrape_response = SimpleNamespace(json={"answer": 42})
        json_output = await fire_crawl.scrape_url(PUBLIC_URL, formats=["json"])
        assert '"answer": 42' in json_output
        assert f"**Source URL:** {PUBLIC_URL}" in json_output

        factory.client.scrape_response = SimpleNamespace(links=["https://example.com/a"])
        links_output = await fire_crawl.scrape_url(PUBLIC_URL, formats=["links"])
        assert '"links"' in links_output

    async def test_scrape_blocks_private_url_before_client_creation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-secret-key")
        factory = _install_fake_firecrawl(monkeypatch)
        with pytest.raises(common.ToolError, match="public"):
            await fire_crawl.scrape_url("http://127.0.0.1/internal")
        assert factory.created == []
        assert factory.client.calls == []

    async def test_scrape_missing_document_and_redacted_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = "fc-super-secret-value"
        monkeypatch.setenv("FIRECRAWL_API_KEY", secret)
        factory = _install_fake_firecrawl(monkeypatch)
        factory.client.scrape_response = None
        with pytest.raises(common.ToolError, match="no document"):
            await fire_crawl.scrape_url(PUBLIC_URL)

        factory.client.scrape_error = RuntimeError(f"rejected {secret}")
        with pytest.raises(common.ToolError) as exc_info:
            await fire_crawl.scrape_url(PUBLIC_URL)
        message = str(exc_info.value)
        assert message.startswith("Firecrawl scrape failed: RuntimeError:")
        assert secret not in message
        assert "[REDACTED]" in message

    async def test_missing_firecrawl_key_raises_tool_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
        factory = _install_fake_firecrawl(monkeypatch)
        with pytest.raises(common.ToolError, match="Missing FIRECRAWL_API_KEY"):
            await fire_crawl.scrape_url(PUBLIC_URL)
        assert factory.created == []

    async def test_crawl_website_validation_and_start(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-secret-key")
        factory = _install_fake_firecrawl(monkeypatch)
        factory.client.crawl_response = SimpleNamespace(id="job-xyz")

        output = await fire_crawl.crawl_website(
            PUBLIC_URL, limit=25, max_depth=3, formats=["markdown", "links"]
        )

        assert "**Job ID:** job-xyz" in output
        assert "check_crawl_status" in output
        assert factory.client.calls == [
            (
                "start_crawl",
                {
                    "url": PUBLIC_URL,
                    "limit": 25,
                    "max_discovery_depth": 3,
                    "scrape_options": {"formats": ["markdown", "links"]},
                },
            )
        ]

        factory.client.crawl_response = SimpleNamespace(id=None)
        with pytest.raises(common.ToolError, match="job ID"):
            await fire_crawl.crawl_website(PUBLIC_URL)

        with pytest.raises(common.ToolError, match="limit"):
            await fire_crawl.crawl_website(PUBLIC_URL, limit=101)
        with pytest.raises(common.ToolError, match="max_depth"):
            await fire_crawl.crawl_website(PUBLIC_URL, max_depth=-1)
        with pytest.raises(common.ToolError, match="formats"):
            await fire_crawl.crawl_website(PUBLIC_URL, formats=[])

    async def test_crawl_website_redacts_upstream_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = "fc-super-secret-value"
        monkeypatch.setenv("FIRECRAWL_API_KEY", secret)
        factory = _install_fake_firecrawl(monkeypatch)
        factory.client.crawl_error = RuntimeError(f"bad key {secret}")
        with pytest.raises(common.ToolError) as exc_info:
            await fire_crawl.crawl_website(PUBLIC_URL)
        assert secret not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)

    async def test_check_crawl_status_formats_and_validates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-secret-key")
        factory = _install_fake_firecrawl(monkeypatch)
        factory.client.status_response = SimpleNamespace(
            id="job-123",
            status="completed",
            total=2,
            completed=2,
            credits_used=4,
            expires_at="2026-12-31T00:00:00Z",
            warning="partial content",
            data=[
                SimpleNamespace(
                    title="Page One",
                    metadata=SimpleNamespace(url="https://example.com/one"),
                ),
                "not-a-document",
            ],
        )

        output = await fire_crawl.check_crawl_status("  job-123  ")

        assert "**Job ID:** job-123" in output
        assert "**Current Status:** completed" in output
        assert "**Total Pages:** 2" in output
        assert "**Credits Used:** 4" in output
        assert "**Expires At:** 2026-12-31T00:00:00Z" in output
        assert "**Warning:** partial content" in output
        assert "1. **Page One**" in output
        assert "URL: https://example.com/one" in output
        assert factory.client.calls == [("get_crawl_status", {"job_id": "job-123"})]

        factory.client.status_response = None
        with pytest.raises(common.ToolError, match="no status"):
            await fire_crawl.check_crawl_status("job-123")

        for bad_job in ("", "   ", "job id", "job/1", "job\n1"):
            with pytest.raises(common.ToolError):
                await fire_crawl.check_crawl_status(bad_job)

    async def test_check_crawl_status_redacts_upstream_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = "fc-super-secret-value"
        monkeypatch.setenv("FIRECRAWL_API_KEY", secret)
        factory = _install_fake_firecrawl(monkeypatch)
        factory.client.status_error = RuntimeError(f"failure {secret}")
        with pytest.raises(common.ToolError) as exc_info:
            await fire_crawl.check_crawl_status("job-1")
        assert secret not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)

    async def test_map_website(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-secret-key")
        factory = _install_fake_firecrawl(monkeypatch)
        factory.client.map_response = SimpleNamespace(
            links=[
                SimpleNamespace(url="https://example.com/", title="Home"),
                "https://example.com/plain",
                {"url": "https://example.com/dict"},
                SimpleNamespace(url=None, title="Missing URL"),
            ]
        )
        output = await fire_crawl.map_website(PUBLIC_URL, include_subdomains=False)
        assert "Found 4 links:" in output
        assert "https://example.com/ — Home" in output
        assert "https://example.com/plain" in output
        assert "https://example.com/dict" in output
        assert factory.client.calls == [("map", {"url": PUBLIC_URL, "include_subdomains": False})]

        factory.client.map_response = None
        with pytest.raises(common.ToolError, match="no map results"):
            await fire_crawl.map_website(PUBLIC_URL)

        factory.client.map_error = RuntimeError("map failed")
        with pytest.raises(common.ToolError, match="Firecrawl map failed"):
            await fire_crawl.map_website(PUBLIC_URL)

    async def test_extract_structured_data(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-secret-key")
        factory = _install_fake_firecrawl(monkeypatch)
        factory.client.extract_response = SimpleNamespace(
            success=True, data={"title": "Example", "tags": ["a"]}
        )
        schema = {"type": "object", "properties": {"title": {"type": "string"}}}

        output = await fire_crawl.extract_structured_data(
            [PUBLIC_URL, "https://93.184.216.35/other"],
            "  Extract the title  ",
            schema,
        )

        assert "# Extracted Structured Data" in output
        assert '"title": "Example"' in output
        assert factory.client.calls == [
            (
                "extract",
                {
                    "urls": [PUBLIC_URL, "https://93.184.216.35/other"],
                    "prompt": "Extract the title",
                    "schema": schema,
                },
            )
        ]

        factory.client.extract_response = SimpleNamespace(success=False, error="quota exceeded")
        with pytest.raises(common.ToolError, match="quota exceeded"):
            await fire_crawl.extract_structured_data([PUBLIC_URL], "prompt", schema)

        factory.client.extract_response = None
        with pytest.raises(common.ToolError, match="no extraction response"):
            await fire_crawl.extract_structured_data([PUBLIC_URL], "prompt", schema)

    async def test_extract_structured_data_validates_inputs_before_client(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-secret-key")
        factory = _install_fake_firecrawl(monkeypatch)
        schema = {"type": "object"}
        with pytest.raises(common.ToolError, match="non-empty list"):
            await fire_crawl.extract_structured_data([], "prompt", schema)
        with pytest.raises(common.ToolError, match="at most 10"):
            await fire_crawl.extract_structured_data([PUBLIC_URL] * 11, "prompt", schema)
        with pytest.raises(common.ToolError, match="public"):
            await fire_crawl.extract_structured_data(
                [PUBLIC_URL, "http://10.0.0.1/private"], "prompt", schema
            )
        with pytest.raises(common.ToolError, match="prompt"):
            await fire_crawl.extract_structured_data([PUBLIC_URL], "  ", schema)
        with pytest.raises(common.ToolError, match="schema"):
            await fire_crawl.extract_structured_data([PUBLIC_URL], "prompt", {})
        assert factory.created == []
        assert factory.client.calls == []

    async def test_extract_structured_data_redacts_upstream_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = "fc-super-secret-value"
        monkeypatch.setenv("FIRECRAWL_API_KEY", secret)
        factory = _install_fake_firecrawl(monkeypatch)
        factory.client.extract_error = RuntimeError(f"failure with {secret}")
        with pytest.raises(common.ToolError) as exc_info:
            await fire_crawl.extract_structured_data([PUBLIC_URL], "prompt", {"type": "object"})
        assert secret not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)

    async def test_client_cache_key_includes_url_and_timeout(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-secret-key")
        monkeypatch.setenv("FIRECRAWL_API_URL", "https://api-a.example.test")
        monkeypatch.setenv("FIRECRAWL_TIMEOUT_SECONDS", "10")
        factory = _install_fake_firecrawl(monkeypatch)
        factory.client.map_response = SimpleNamespace(links=[])
        await fire_crawl.map_website(PUBLIC_URL)
        await fire_crawl.map_website(PUBLIC_URL)
        assert len(factory.created) == 1
        monkeypatch.setenv("FIRECRAWL_API_URL", "https://api-b.example.test")
        await fire_crawl.map_website(PUBLIC_URL)
        assert len(factory.created) == 2
        monkeypatch.setenv("FIRECRAWL_TIMEOUT_SECONDS", "20")
        await fire_crawl.map_website(PUBLIC_URL)
        assert len(factory.created) == 3

    async def test_tool_schema_and_annotations(self) -> None:
        tools = {tool.name: tool for tool in await fire_crawl.mcp.list_tools()}
        assert set(tools) == {
            "scrape_url",
            "crawl_website",
            "check_crawl_status",
            "map_website",
            "extract_structured_data",
        }
        assert all(tool.annotations is not None for tool in tools.values())
        assert all(
            tool.annotations.read_only_hint is True
            for name, tool in tools.items()
            if name != "crawl_website"
        )
        assert tools["crawl_website"].annotations.read_only_hint is False
        assert tools["crawl_website"].annotations.idempotent_hint is False
        assert tools["scrape_url"].input_schema["required"] == ["url"]
        assert tools["crawl_website"].input_schema["required"] == ["url"]
        assert tools["check_crawl_status"].input_schema["required"] == ["job_id"]
        assert tools["map_website"].input_schema["required"] == ["url"]
        assert set(tools["extract_structured_data"].input_schema["required"]) == {
            "urls",
            "prompt",
            "schema",
        }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _doctor_config(tmp_path: Path) -> Path:
    data = deep_merge(
        base_config_data(),
        {
            "servers": {
                "web": {
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": ["-c", "pass"],
                    "required_env": ["CLI_MISSING_KEY"],
                    "profiles": ["web"],
                },
                "disabled": {
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": ["-c", "pass"],
                    "enabled": False,
                    "required_env": ["DISABLED_SERVER_KEY"],
                },
            },
            "decisions": {
                "enabled": True,
                "provider": "jev",
                "fallback_provider": "deterministic",
            },
        },
    )
    return write_config(tmp_path, data)


class TestCliDoctor:
    def test_doctor_json_reports_config_credentials_and_warnings(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        config_path = _doctor_config(tmp_path)
        # Ignore the developer's repository .env for this explicit-profile test.
        monkeypatch.setenv("AI_PROVIDER", "")
        monkeypatch.setenv("TEST_API_KEY", "test-key-value")
        monkeypatch.delenv("CLI_MISSING_KEY", raising=False)
        monkeypatch.delenv("DISABLED_SERVER_KEY", raising=False)
        monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)

        code = cli.main(["doctor", "--config", str(config_path), "--json"])

        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
        assert payload["config_path"] == str(config_path.resolve())
        assert payload["models"]["default"]["api_key_present"] is True
        assert payload["models"]["default"]["default"] is True
        assert payload["models"]["default"]["api_key_env"] == "TEST_API_KEY"
        assert payload["servers"]["web"]["ready"] is False
        assert payload["servers"]["web"]["required_env_missing"] == ["CLI_MISSING_KEY"]
        assert payload["servers"]["disabled"]["enabled"] is False
        assert payload["servers"]["disabled"]["ready"] is False
        assert payload["decisions"]["enabled"] is True
        assert payload["decisions"]["provider"] == "jev"
        assert payload["decisions"]["env"]["TYPESAFE_API_KEY"] is False
        warnings = "\n".join(payload["warnings"])
        assert "CLI_MISSING_KEY" in warnings
        assert "TYPESAFE_API_KEY" in warnings
        assert "DISABLED_SERVER_KEY" not in warnings

    def test_doctor_text_mode_lists_sections(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        config_path = _doctor_config(tmp_path)
        monkeypatch.setenv("AI_PROVIDER", "")
        monkeypatch.setenv("TEST_API_KEY", "test-key-value")
        monkeypatch.setenv("CLI_MISSING_KEY", "present")
        monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)

        code = cli.main(["doctor", "--config", str(config_path)])
        output = capsys.readouterr().out
        assert code == 0
        assert "ReActMCP 2.0.0" in output
        assert "Models:" in output
        assert "Servers:" in output
        assert "Extras:" in output
        assert "Warnings:" in output
        assert "web (stdio): ready" in output

    def test_doctor_invalid_config_json_returns_2(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        missing = tmp_path / "does-not-exist.yaml"
        code = cli.main(["doctor", "--config", str(missing), "--json"])
        assert code == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert "not found" in payload["error"].lower()


TOOLS_TEST_SERVER = """
import sys

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

server = MCPServer(name="cli-test-server", version="1.0.0", description="CLI test server.")


@server.tool(
    name="search_web",
    description="Search the web.",
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
)
def search_web(query: str) -> str:
    return query


@server.tool(
    name="delete_page",
    description="Delete a page.",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True),
)
def delete_page(url: str) -> str:
    return url


if __name__ == "__main__":
    server.run(transport="stdio")
"""


def _write_tools_server(tmp_path: Path) -> Path:
    script = tmp_path / "cli_test_server.py"
    script.write_text(TOOLS_TEST_SERVER, encoding="utf-8")
    return script


class TestCliTools:
    @pytest.mark.integration
    def test_tools_json_discovers_filters_and_reports_failures(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        script = _write_tools_server(tmp_path)
        config_path = write_config(
            tmp_path,
            {
                "servers": {
                    "local": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": [str(script)],
                        "timeout_seconds": 30,
                    },
                    "broken": {
                        "transport": "stdio",
                        "command": "reactmcp-definitely-missing-cli-command",
                        "args": [],
                        "timeout_seconds": 5,
                    },
                }
            },
        )

        code = cli.main(["tools", "--config", str(config_path), "--json"])

        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["profile"] == "hybrid"
        assert payload["discovered"] == 2
        assert payload["servers_connected"] == ["local"]
        assert {item["id"] for item in payload["selected"]} == {
            "local.search_web",
            "local.delete_page",
        }
        by_id = {item["id"]: item for item in payload["selected"]}
        assert by_id["local.search_web"]["read_only"] is True
        assert by_id["local.search_web"]["destructive"] is False
        assert by_id["local.delete_page"]["read_only"] is False
        assert by_id["local.delete_page"]["destructive"] is True
        assert payload["dropped"] == 0
        assert len(payload["failures"]) == 1
        assert payload["failures"][0]["server"] == "broken"
        assert payload["failures"][0]["code"] == "connection_error"

    @pytest.mark.integration
    def test_tools_profile_filter_and_unknown_profile(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        script = _write_tools_server(tmp_path)
        config_path = write_config(
            tmp_path,
            {
                "servers": {
                    "local": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": [str(script)],
                        "timeout_seconds": 30,
                    }
                }
            },
        )

        code = cli.main(["tools", "--config", str(config_path), "--profile", "web", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["profile"] == "web"
        assert [item["id"] for item in payload["selected"]] == ["local.search_web"]

        code = cli.main(["tools", "--config", str(config_path), "--profile", "nope", "--json"])
        captured = capsys.readouterr()
        assert code == 2
        assert "Unknown tool profile" in captured.err


class TestCliRun:
    def test_run_empty_goal_returns_config_error(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        config_path = write_config(tmp_path, {})
        code = cli.main(["run", "   ", "--config", str(config_path)])
        captured = capsys.readouterr()
        assert code == 2
        assert "Goal" in captured.err

    def test_run_json_output_with_stubbed_runtime(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        config_path = write_config(tmp_path, {})
        result = RunResult(
            run_id="run_test",
            goal="hello",
            status="needs_review",
            answer="Hello from stub",
            model="test-model",
            model_config_name="default",
            profile="hybrid",
            tools_available=0,
            tools_used=0,
            trace_path="trace.jsonl",
            decision_summary={},
            evaluation=None,
            needs_review=True,
            budget={"spent_usd": 0.001, "max_usd": 0.25, "unpriced_model_calls": 0},
            server_failures=[],
            error=None,
        )

        class FakeRuntime:
            def __init__(self, config: Any) -> None:
                self.config = config

            async def run(self, goal: str, **kwargs: Any) -> RunResult:
                assert goal == "hello"
                assert kwargs["profile"] is None
                assert kwargs["model_override"] is None
                assert kwargs["max_usd"] == 0.5
                return result

        monkeypatch.setattr("reactmcp.agents.runtime.AgentRuntime", FakeRuntime)
        code = cli.main(
            [
                "run",
                "hello",
                "--config",
                str(config_path),
                "--json",
                "--max-usd",
                "0.5",
            ]
        )
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["run_id"] == "run_test"
        assert payload["status"] == "needs_review"
        assert payload["answer"] == "Hello from stub"

    def test_run_text_output_and_error_exit_code(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        config_path = write_config(tmp_path, {})
        result = RunResult(
            run_id="run_err",
            goal="hello",
            status="error",
            answer="",
            profile="hybrid",
            budget={"spent_usd": 0.0, "max_usd": 0.25, "unpriced_model_calls": 0},
            error="something failed",
        )

        class FakeRuntime:
            def __init__(self, config: Any) -> None:
                del config

            async def run(self, goal: str, **kwargs: Any) -> RunResult:
                del goal, kwargs
                return result

        monkeypatch.setattr("reactmcp.agents.runtime.AgentRuntime", FakeRuntime)
        code = cli.main(["run", "hello", "--config", str(config_path)])
        captured = capsys.readouterr()
        assert code == 1
        assert captured.out.strip() == "(no answer)"
        assert "Run ID: run_err" in captured.err
        assert "Status: error" in captured.err
        assert "Error: something failed" in captured.err


class TestCliMigrate:
    def _legacy(self) -> dict[str, Any]:
        return {
            "settings": {
                "model": "gpt-4o",
                "system_prompt_path": "prompts/system_prompt.txt",
            },
            "websearch": {
                "script": "servers/exa_web_search.py",
                "active": True,
                "required_env_vars": ["EXA_API_KEY"],
                "description": "Exa search",
            },
            "firecrawl": {
                "script": "servers/fire_crawl.py",
                "active": False,
                "required_env_vars": ["FIRECRAWL_API_KEY"],
            },
            "not_a_server": {"active": True},
        }

    def test_migrate_default_output_and_force(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source = tmp_path / "mcp_config.json"
        source.write_text(json.dumps(self._legacy()), encoding="utf-8")

        code = cli.main(["migrate-config", "--input", str(source)])

        assert code == 0
        assert "Wrote" in capsys.readouterr().out
        output = tmp_path / "reactmcp.yaml"
        assert output.is_file()
        data = yaml.safe_load(output.read_text(encoding="utf-8"))
        assert data["version"] == 2
        assert data["default_model"] == "default"
        assert data["models"]["default"]["model"] == "gpt-4o"
        assert data["models"]["default"]["provider"] == "openai"
        assert data["servers"]["websearch"]["enabled"] is True
        assert data["servers"]["firecrawl"]["enabled"] is False
        assert data["servers"]["websearch"]["required_env"] == ["EXA_API_KEY"]
        assert data["servers"]["websearch"]["description"] == "Exa search"
        assert data["servers"]["websearch"]["args"] == [
            str((tmp_path / "servers" / "exa_web_search.py").resolve())
        ]
        assert data["agent"]["system_prompt_path"] == "prompts/system_prompt.txt"

        loaded = load_config(output, env={}, load_env_file=False)
        assert loaded.models["default"].model == "gpt-4o"
        assert set(loaded.servers) == {"websearch", "firecrawl"}

        code = cli.main(["migrate-config", "--input", str(source)])
        captured = capsys.readouterr()
        assert code == 2
        assert "Refusing to overwrite" in captured.err
        assert "--force" in captured.err

        code = cli.main(["migrate-config", "--input", str(source), "--force"])
        assert code == 0
        assert "Wrote" in capsys.readouterr().out

    def test_migrate_custom_output_and_invalid_inputs(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source = tmp_path / "legacy.json"
        source.write_text(json.dumps(self._legacy()), encoding="utf-8")
        custom = tmp_path / "nested" / "config.yaml"
        code = cli.main(["migrate-config", "--input", str(source), "--output", str(custom)])
        assert code == 0
        assert custom.is_file()
        assert "Wrote" in capsys.readouterr().out

        missing_code = cli.main(["migrate-config", "--input", str(tmp_path / "missing.json")])
        assert missing_code == 2
        assert "not found" in capsys.readouterr().err.lower()

        not_legacy = tmp_path / "modern.json"
        not_legacy.write_text(json.dumps({"version": 2}), encoding="utf-8")
        code = cli.main(["migrate-config", "--input", str(not_legacy)])
        assert code == 2
        assert "does not look like" in capsys.readouterr().err

        no_model = tmp_path / "no_model.json"
        no_model.write_text(json.dumps({"settings": {}}), encoding="utf-8")
        code = cli.main(["migrate-config", "--input", str(no_model)])
        assert code == 2
        assert "settings.model" in capsys.readouterr().err

    def test_legacy_main_shim_prints_deprecation(self, capsys: pytest.CaptureFixture[str]) -> None:
        from main import main as legacy_main

        assert legacy_main(["--help"]) == 0
        captured = capsys.readouterr()
        assert "deprecated" in captured.err.lower()
        assert "Usage: python main.py" in captured.out

        assert legacy_main([]) == 2
        captured = capsys.readouterr()
        assert "deprecated" in captured.err.lower()
