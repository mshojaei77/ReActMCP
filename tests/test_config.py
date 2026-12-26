"""Configuration loading, strict validation, env expansion and legacy migration."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from reactmcp.core.config import (
    ModelProvider,
    ModelSettings,
    ReActMCPConfig,
    config_to_json,
    discover_config_path,
    expand_env,
    is_legacy_config,
    load_config,
    migrate_legacy_config,
)
from reactmcp.core.errors import ConfigurationError, MissingCredentialError, ReActMCPError
from reactmcp.providers.models.base import resolve_model
from tests.helpers import base_config_data, deep_merge, write_config


def _write_yaml(path: Path, data: dict[str, object]) -> Path:
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def test_load_config_expands_env_and_defaults(tmp_path: Path) -> None:
    data = deep_merge(
        base_config_data(),
        {
            "models": {
                "default": {
                    "model": "${MODEL_NAME:-fallback-model}",
                    "base_url": "${BASE_URL:-https://api.example.com/v1}",
                    "api_key_env": "MY_KEY",
                }
            }
        },
    )
    path = _write_yaml(tmp_path / "reactmcp.yaml", data)

    config = load_config(path, env={"MODEL_NAME": "from-env"}, load_env_file=False)

    assert config.models["default"].model == "from-env"
    assert config.models["default"].base_url == "https://api.example.com/v1"
    assert config.models["default"].resolve_api_key({"MY_KEY": "secret"}) == "secret"
    with pytest.raises(MissingCredentialError):
        config.models["default"].resolve_api_key({})


def test_load_config_maps_compatible_ai_environment_without_storing_key(tmp_path: Path) -> None:
    path = write_config(tmp_path, {}, base=base_config_data())
    env = {
        "AI_PROVIDER": "compatible",
        "AI_BASE_URL": "https://openrouter.ai/api/v1",
        "AI_API_KEY": "unit-test-credential-value",
        "AI_DEFAULT_MODEL": "configured/model-id",
    }

    config = load_config(path, env=env, load_env_file=False)

    model = config.models[config.default_model]
    assert model.provider is ModelProvider.CUSTOM
    assert model.model == "configured/model-id"
    assert model.resolved_base_url == "https://openrouter.ai/api/v1"
    assert model.resolved_api_key_env == "AI_API_KEY"
    assert "unit-test-credential-value" not in config_to_json(config)


def test_compatible_ai_profile_requires_an_endpoint(tmp_path: Path) -> None:
    path = write_config(tmp_path, {}, base=base_config_data())

    with pytest.raises(ConfigurationError, match="AI_BASE_URL"):
        load_config(
            path,
            env={"AI_PROVIDER": "compatible", "AI_DEFAULT_MODEL": "configured/model-id"},
            load_env_file=False,
        )


def test_expand_env_preserves_empty_default_and_errors_when_missing() -> None:
    assert expand_env("prefix-${MISSING:-value}-suffix", {}) == "prefix-value-suffix"
    assert expand_env("${EMPTY:-default}", {"EMPTY": ""}) == "default"
    assert expand_env("${SET}", {"SET": "ok"}) == "ok"
    with pytest.raises(ConfigurationError):
        expand_env("${MISSING}", {})


def test_load_config_missing_env_raises_configuration_error(tmp_path: Path) -> None:
    data = deep_merge(
        base_config_data(),
        {"models": {"default": {"model": "${MISSING_MODEL_VAR}"}}},
    )
    path = _write_yaml(tmp_path / "reactmcp.yaml", data)
    with pytest.raises(ConfigurationError, match="MISSING_MODEL_VAR"):
        load_config(path, env={}, load_env_file=False)


def test_strict_config_rejects_unknown_keys(tmp_path: Path) -> None:
    data = deep_merge(base_config_data(), {"unknown_top_level": True})
    path = _write_yaml(tmp_path / "reactmcp.yaml", data)
    with pytest.raises(ConfigurationError, match="unknown_top_level"):
        load_config(path, env={}, load_env_file=False)

    nested = deep_merge(base_config_data(), {"execution": {"surprise": 1}})
    path = _write_yaml(tmp_path / "nested.yaml", nested)
    with pytest.raises(ConfigurationError, match="surprise"):
        load_config(path, env={}, load_env_file=False)


def test_model_and_server_validation_rules(tmp_path: Path) -> None:
    # custom provider without base_url
    data = deep_merge(
        base_config_data(),
        {"models": {"default": {"provider": "custom"}}},
    )
    path = _write_yaml(tmp_path / "custom.yaml", data)
    with pytest.raises(ConfigurationError, match="base_url"):
        load_config(path, env={}, load_env_file=False)

    # provider local requires llm.base_url
    local = deep_merge(
        base_config_data(),
        {"decisions": {"provider": "local", "llm": {"model": "small"}}},
    )
    path = _write_yaml(tmp_path / "local.yaml", local)
    with pytest.raises(ConfigurationError, match="base_url"):
        load_config(path, env={}, load_env_file=False)

    # llm provider requires llm.model
    llm = deep_merge(base_config_data(), {"decisions": {"provider": "llm"}})
    path = _write_yaml(tmp_path / "llm.yaml", llm)
    with pytest.raises(ConfigurationError, match="model"):
        load_config(path, env={}, load_env_file=False)

    # negative tool cost
    costs = deep_merge(base_config_data(), {"policies": {"tool_costs": {"a.b": -1}}})
    path = _write_yaml(tmp_path / "costs.yaml", costs)
    with pytest.raises(ConfigurationError, match="cost"):
        load_config(path, env={}, load_env_file=False)


def test_http_server_config_validation(tmp_path: Path) -> None:
    overlap = deep_merge(
        base_config_data(),
        {
            "servers": {
                "remote": {
                    "transport": "streamable_http",
                    "url": "https://mcp.example.com/mcp",
                    "headers": {"Authorization": "Bearer x"},
                    "headers_env": {"Authorization": "REMOTE_TOKEN"},
                }
            }
        },
    )
    path = _write_yaml(tmp_path / "overlap.yaml", overlap)
    with pytest.raises(ConfigurationError, match="headers_env"):
        load_config(path, env={}, load_env_file=False)

    bad_header = deep_merge(
        base_config_data(),
        {
            "servers": {
                "remote": {
                    "transport": "streamable_http",
                    "url": "https://mcp.example.com/mcp",
                    "headers": {"X-Test": "line1\nline2"},
                }
            }
        },
    )
    path = _write_yaml(tmp_path / "header.yaml", bad_header)
    with pytest.raises(ConfigurationError, match="control characters"):
        load_config(path, env={}, load_env_file=False)

    bad_url = deep_merge(
        base_config_data(),
        {
            "servers": {
                "remote": {
                    "transport": "streamable_http",
                    "url": "ftp://example.com/mcp",
                }
            }
        },
    )
    path = _write_yaml(tmp_path / "url.yaml", bad_url)
    with pytest.raises(ConfigurationError, match="http"):
        load_config(path, env={}, load_env_file=False)


def test_model_fallback_validation_and_cycles(tmp_path: Path) -> None:
    data = deep_merge(
        base_config_data(),
        {
            "models": {
                "default": {"fallbacks": ["missing"]},
            }
        },
    )
    path = _write_yaml(tmp_path / "unknown.yaml", data)
    with pytest.raises(ConfigurationError, match="unknown fallback"):
        load_config(path, env={}, load_env_file=False)

    data = deep_merge(
        base_config_data(),
        {
            "models": {
                "default": {"fallbacks": ["default"]},
            }
        },
    )
    path = _write_yaml(tmp_path / "self.yaml", data)
    with pytest.raises(ConfigurationError, match="fall back to itself"):
        load_config(path, env={}, load_env_file=False)

    cycle_models = {
        "default": {"model": "a", "fallbacks": ["other"]},
        "other": {"model": "b", "fallbacks": ["default"]},
    }
    data = deep_merge(base_config_data(), {"models": cycle_models})
    path = _write_yaml(tmp_path / "cycle.yaml", data)
    with pytest.raises(ConfigurationError, match="cycle"):
        load_config(path, env={}, load_env_file=False)

    many = {
        "default": {"model": "a", "fallbacks": ["m1", "m2", "m3", "m4"]},
        **{f"m{i}": {"model": "x", "api_key_env": None} for i in range(1, 5)},
    }
    data = deep_merge(base_config_data(), {"models": many})
    path = _write_yaml(tmp_path / "many.yaml", data)
    with pytest.raises(ConfigurationError, match="at most 3"):
        load_config(path, env={}, load_env_file=False)


def test_provider_presets_and_local_placeholder(tmp_path: Path) -> None:
    config = load_config(
        write_config(
            tmp_path,
            {
                "models": {
                    "default": {"provider": "ollama", "model": "qwen", "api_key_env": None},
                    "router": {
                        "provider": "openrouter",
                        "model": "openai/gpt-4o-mini",
                        "api_key_env": "OPENROUTER_API_KEY",
                    },
                    "local": {"provider": "vllm", "model": "served-model", "api_key_env": None},
                }
            },
        ),
        env={},
        load_env_file=False,
    )

    ollama = resolve_model(config.models["default"], env={})
    assert ollama.base_url == "http://localhost:11434/v1"
    assert ollama.api_key is None
    assert ollama.requires_placeholder_key is True

    vllm = resolve_model(config.models["local"], env={})
    assert vllm.base_url == "http://localhost:8000/v1"
    assert vllm.requires_placeholder_key is True

    router_settings = config.models["router"]
    assert router_settings.resolved_base_url == "https://openrouter.ai/api/v1"
    router = resolve_model(router_settings, config_name="router", env={"OPENROUTER_API_KEY": "k"})
    assert router.api_key == "k"
    assert router.requires_placeholder_key is False

    with pytest.raises(ConfigurationError, match="tool calling"):
        resolve_model(
            ModelSettings(
                provider=ModelProvider.OLLAMA,
                model="no-tools",
                capabilities={"tool_calling": False},  # type: ignore[arg-type]
            ),
            require_tool_calling=True,
        )


def test_load_config_dotenv_does_not_override_existing_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Keep a previously loaded repository .env from selecting another profile.
    monkeypatch.setenv("AI_PROVIDER", "")
    dotenv = tmp_path / ".env"
    dotenv.write_text("OPENAI_API_KEY=from-dotenv-file\nEXTRA_FLAG=dotenv\n", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "from-process")
    monkeypatch.delenv("EXTRA_FLAG", raising=False)
    path = write_config(
        tmp_path,
        {
            "models": {
                "default": {
                    "provider": "openai",
                    "model": "gpt-test",
                    "api_key_env": "OPENAI_API_KEY",
                }
            }
        },
    )

    config = load_config(path, dotenv_path=dotenv)

    assert config.models["default"].resolve_api_key() == "from-process"
    import os

    assert os.environ["EXTRA_FLAG"] == "dotenv"


def test_config_paths_are_relative_to_config_directory(tmp_path: Path) -> None:
    nested = tmp_path / "project"
    config = load_config(
        write_config(
            nested,
            {"observability": {"trace_dir": "custom-traces"}},
        ),
        env={},
        load_env_file=False,
    )

    assert config.config_path == (nested / "reactmcp.yaml").resolve()
    assert config.resolve_path("custom-traces") == (nested / "custom-traces").resolve()
    assert config.resolve_path(tmp_path / "absolute") == (tmp_path / "absolute").resolve()


def test_discover_config_path_order(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="No configuration file"):
        discover_config_path(tmp_path)
    legacy = tmp_path / "mcp_config.json"
    legacy.write_text("{}", encoding="utf-8")
    assert discover_config_path(tmp_path) == legacy
    preferred = tmp_path / "reactmcp.yaml"
    preferred.write_text("version: 2\n", encoding="utf-8")
    assert discover_config_path(tmp_path) == preferred


def test_legacy_config_detection_and_migration() -> None:
    legacy = {
        "websearch": {
            "script": "servers/exa_web_search.py",
            "encoding_error_handler": "ignore",
            "description": "Exa search",
            "required_env_vars": ["EXA_API_KEY"],
            "active": True,
        },
        "disabled": {
            "script": "servers/fire_crawl.py",
            "required_env_vars": ["FIRECRAWL_API_KEY"],
        },
        "settings": {"model": "gpt-4o", "system_prompt_path": "prompts/system_prompt.txt"},
    }
    assert is_legacy_config(legacy) is True
    assert is_legacy_config(base_config_data()) is False

    migrated = migrate_legacy_config(legacy)
    assert migrated["version"] == 2
    assert migrated["default_model"] == "default"
    assert migrated["models"]["default"]["model"] == "gpt-4o"
    assert migrated["agent"]["system_prompt_path"] == "prompts/system_prompt.txt"
    assert migrated["execution"]["profile"] == "hybrid"
    web = migrated["servers"]["websearch"]
    assert web["transport"] == "stdio"
    assert web["command"] == sys.executable
    assert web["args"] == ["servers/exa_web_search.py"]
    assert web["enabled"] is True
    assert web["required_env"] == ["EXA_API_KEY"]
    assert web["encoding_error_handler"] == "ignore"
    assert migrated["servers"]["disabled"]["enabled"] is False

    config = ReActMCPConfig.model_validate(migrated)
    assert config.servers["websearch"].enabled is True

    with pytest.raises(ConfigurationError, match=r"settings\.model"):
        migrate_legacy_config({"websearch": legacy["websearch"], "settings": {}})


def test_repository_legacy_fixture_migrates_and_serializes_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    fixture = repo_root / "mcp_config.json"
    # Resolve paths relative to the real repository root in a copied location.
    target = tmp_path / "mcp_config.json"
    target.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")

    config = load_config(target, env={}, load_env_file=False)

    assert set(config.servers) == {"websearch", "firecrawl"}
    assert config.models[config.default_model].model == "gpt-4o"
    dumped = json.loads(config_to_json(config))
    assert "config_path" not in dumped
    assert "api_key" not in json.dumps(dumped).lower() or "api_key_env" in json.dumps(dumped)
    assert config.enabled_servers and all(
        server.transport == "stdio" for server in config.servers.values()
    )
    monkeypatch.chdir(repo_root)


def test_default_config_file_is_valid(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    config = load_config(repo_root / "reactmcp.yaml", env={}, load_env_file=False)
    assert config.version == 2
    assert config.default_model == "default"
    assert config.execution.max_usd == 0.25
    assert config.decisions.provider == "deterministic"
    assert config.servers["exa"].required_env == ["EXA_API_KEY"]
    assert config.servers["firecrawl"].required_env == ["FIRECRAWL_API_KEY"]


def test_config_errors_are_reactmcp_errors() -> None:
    assert issubclass(ConfigurationError, ReActMCPError)
    assert issubclass(MissingCredentialError, ConfigurationError)
