"""Shared test helpers for building configurations and tool specs."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

from reactmcp.core.config import ReActMCPConfig, load_config
from reactmcp.mcp.models import ToolAnnotationsInfo, ToolSpec, make_model_tool_name


def deep_merge(base: dict[str, Any], overrides: Mapping[str, Any]) -> dict[str, Any]:
    result = deepcopy(base)
    for key, value in overrides.items():
        if isinstance(value, Mapping) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def base_config_data() -> dict[str, Any]:
    return {
        "version": 2,
        "models": {
            "default": {
                "provider": "openai",
                "model": "test-model",
                "api_key_env": "TEST_API_KEY",
            }
        },
        "default_model": "default",
        "servers": {},
        "execution": {
            "profile": "hybrid",
            "max_usd": 1.0,
            "max_tool_output_chars": 2000,
        },
        "decisions": {"enabled": False},
        "observability": {"enabled": False},
    }


def write_config(
    directory: Path,
    overrides: Mapping[str, Any] | None = None,
    *,
    name: str = "reactmcp.yaml",
    base: Mapping[str, Any] | None = None,
) -> Path:
    data = deep_merge(base_config_data() if base is None else dict(base), overrides or {})
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def load_test_config(
    directory: Path,
    overrides: Mapping[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    base: Mapping[str, Any] | None = None,
) -> ReActMCPConfig:
    path = write_config(directory, overrides, base=base)
    return load_config(path, env={} if env is None else env, load_env_file=False)


def make_tool(
    *,
    server: str = "srv",
    name: str = "echo",
    description: str = "Echo text back",
    input_schema: dict[str, Any] | None = None,
    read_only: bool = True,
    destructive: bool = False,
    title: str | None = None,
) -> ToolSpec:
    return ToolSpec(
        server=server,
        name=name,
        model_name=make_model_tool_name(server, name),
        description=description,
        input_schema=input_schema
        or {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        annotations=ToolAnnotationsInfo(
            title=title,
            read_only=read_only,
            destructive=destructive,
        ),
    )
