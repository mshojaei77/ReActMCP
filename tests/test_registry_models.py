"""Tool registry, profiles and model configuration resolution."""

from __future__ import annotations

from pathlib import Path

import pytest

from reactmcp.core.config import ModelProvider, ModelSettings, ToolProfileConfig
from reactmcp.core.errors import ConfigurationError, MissingCredentialError, ToolNotFoundError
from reactmcp.mcp.models import MAX_TOOL_NAME_LENGTH, make_model_tool_name
from reactmcp.mcp.registry import BUILTIN_PROFILES, ToolRegistry
from reactmcp.providers.models.base import build_chat_model, resolve_model
from tests.helpers import make_tool


def test_model_tool_name_sanitizes_and_truncates() -> None:
    assert make_model_tool_name("srv", "search_web") == "srv__search_web"
    assert make_model_tool_name("my.server", "a b/c") == "my_server__a_b_c"
    assert make_model_tool_name("", "") == "server__tool"
    long_server = "s" * 60
    long_tool = "t" * 40
    name = make_model_tool_name(long_server, long_tool)
    assert len(name) <= MAX_TOOL_NAME_LENGTH
    assert name == make_model_tool_name(long_server, long_tool)
    assert name != make_model_tool_name(long_server, "t" * 39 + "u")
    assert name[-9] == "_"


def test_registry_deduplicates_model_names_and_handles_long_names() -> None:
    first = make_tool(server="srv", name="a.b")
    second = make_tool(server="srv", name="a b")
    assert first.model_name == second.model_name  # both sanitize to srv__a_b
    long_tool = make_tool(server="srv", name="x" * 80)
    assert len(long_tool.model_name) <= MAX_TOOL_NAME_LENGTH

    registry = ToolRegistry([first, second, long_tool])
    names = {spec.model_name for spec in registry.all()}
    assert len(names) == 3
    assert len(registry) == 3
    assert registry.get_by_id("srv.a.b").id == "srv.a.b"
    assert (
        registry.get(first.model_name).id == "srv.a.b"
        or registry.get(first.model_name).server == "srv"
    )
    assert registry.has_model_name(long_tool.model_name)
    with pytest.raises(ToolNotFoundError):
        registry.get("does_not_exist")
    with pytest.raises(ToolNotFoundError):
        registry.get_by_id("srv.missing")
    with pytest.raises(ConfigurationError):
        ToolRegistry([first, first])


def test_builtin_profiles_filter_and_overrides() -> None:
    tools = [
        make_tool(server="exa", name="search_web"),
        make_tool(server="exa", name="advanced_search_web"),
        make_tool(server="firecrawl", name="scrape_url"),
        make_tool(server="firecrawl", name="map_website"),
        make_tool(server="crm", name="find_company"),
        make_tool(server="crm", name="delete_record", read_only=False),
        make_tool(server="util", name="ping"),
    ]
    registry = ToolRegistry(tools)

    assert set(BUILTIN_PROFILES) == {"web", "research", "scraping", "b2b", "hybrid"}
    web_ids = {spec.id for spec in registry.filter("web").tools}
    assert {"exa.search_web", "firecrawl.scrape_url", "firecrawl.map_website"} <= web_ids
    assert "crm.find_company" not in web_ids
    assert "util.ping" not in web_ids

    scraping_ids = {spec.id for spec in registry.filter("scraping").tools}
    assert scraping_ids == {"firecrawl.scrape_url", "firecrawl.map_website"}

    b2b_ids = {spec.id for spec in registry.filter("b2b").tools}
    assert "crm.find_company" in b2b_ids
    assert "exa.search_web" in b2b_ids

    all_ids = {spec.id for spec in registry.filter("hybrid").tools}
    assert len(all_ids) == len(tools)

    override = ToolProfileConfig(
        include_servers=["crm"],
        include_tools=["*"],
        exclude_tools=["delete_*"],
    )
    custom = registry.filter("team", overrides={"team": override})
    assert {spec.id for spec in custom.tools} == {"crm.find_company"}

    # A custom profile replaces a built-in profile of the same name.
    replaced = registry.filter(
        "web",
        overrides={"web": ToolProfileConfig(include_tools=["ping"])},
    )
    assert {spec.id for spec in replaced.tools} == {"util.ping"}

    with pytest.raises(ConfigurationError, match="Unknown tool profile"):
        registry.filter("missing")


def test_registry_server_profiles_allowlists_and_max_tools() -> None:
    tools = [
        make_tool(server="exa", name="search_web"),
        make_tool(server="exa", name="advanced_search_web"),
        make_tool(server="firecrawl", name="scrape_url"),
        make_tool(server="firecrawl", name="map_website"),
    ]
    registry = ToolRegistry(tools)

    # Servers that declare profiles only contribute to those profiles.
    web_only = registry.filter(
        "web",
        server_profiles={"exa": ["web"], "firecrawl": ["scraping"]},
    )
    assert {spec.server for spec in web_only.tools} == {"exa"}

    scraping_only = registry.filter(
        "scraping",
        server_profiles={"exa": ["web"], "firecrawl": ["scraping"]},
    )
    assert {spec.server for spec in scraping_only.tools} == {"firecrawl"}

    excluded = registry.filter(
        "hybrid",
        server_profiles={"exa": ["web"], "firecrawl": ["scraping"]},
    )
    assert excluded.tools == []

    allowed = registry.filter(
        "web",
        server_profiles={"exa": ["web"], "firecrawl": ["web"]},
        server_allowlists={"exa": ["*search*"], "firecrawl": ["firecrawl.scrape_url"]},
    )
    assert {spec.id for spec in allowed.tools} == {
        "exa.search_web",
        "exa.advanced_search_web",
        "firecrawl.scrape_url",
    }

    capped = registry.filter("hybrid", max_tools=2)
    assert len(capped.tools) == 2
    assert capped.dropped == 2
    assert [spec.id for spec in capped.tools] == sorted(spec.id for spec in tools)[:2]


def test_resolve_model_credentials_and_requirements() -> None:
    settings = ModelSettings(provider=ModelProvider.OPENAI, model="gpt-test")
    assert settings.resolved_api_key_env == "OPENAI_API_KEY"
    with pytest.raises(MissingCredentialError, match="OPENAI_API_KEY"):
        resolve_model(settings, env={})
    resolved = resolve_model(settings, env={"OPENAI_API_KEY": "key"})
    assert resolved.api_key == "key"
    assert resolved.base_url is None
    assert resolved.requires_placeholder_key is False

    with pytest.raises(ConfigurationError, match="tool calling"):
        resolve_model(
            ModelSettings(
                provider=ModelProvider.OPENAI,
                model="no-tools",
                api_key_env=None,
                capabilities={"tool_calling": False},  # type: ignore[arg-type]
            ),
            env={},
            require_tool_calling=True,
        )


def test_build_chat_model_uses_openai_compatible_chat_completions() -> None:
    settings = ModelSettings(
        provider=ModelProvider.VLLM,
        model="served-model",
        base_url="http://localhost:8000/v1",
        temperature=0.2,
        timeout_seconds=12,
        max_retries=1,
    )
    model = build_chat_model(settings, env={})
    # We only inspect construction; no request is made.
    assert model.model_name == "served-model"
    assert str(model.openai_api_base) == "http://localhost:8000/v1"
    assert model.temperature == 0.2
    assert model.request_timeout == 12


def test_build_chat_model_missing_credential_error(tmp_path: Path) -> None:
    del tmp_path
    settings = ModelSettings(provider=ModelProvider.OPENAI, model="gpt-test")
    with pytest.raises(MissingCredentialError):
        build_chat_model(settings, env={})
