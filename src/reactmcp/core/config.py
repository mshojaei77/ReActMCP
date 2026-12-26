"""Validated, provider-independent configuration.

The configuration model is intentionally strict: unknown keys fail, credentials
are referenced by environment variable name rather than stored inline, and the
legacy v1 ``mcp_config.json`` format is migrated through an explicit adapter.

Environment expansion supports ``${NAME}`` and ``${NAME:-default}``. A missing
variable without a default is a configuration error, not an empty string.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import yaml
from dotenv import load_dotenv
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from reactmcp.core.errors import ConfigurationError, MissingCredentialError

DEFAULT_CONFIG_FILENAMES = ("reactmcp.yaml", "reactmcp.yml", "mcp_config.json")
BUILTIN_TOOL_PROFILES = ("web", "research", "scraping", "b2b", "hybrid")
MAX_FALLBACK_CHAIN = 3

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_SERVER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


class ModelProvider(StrEnum):
    OPENAI = "openai"
    OPENROUTER = "openrouter"
    VLLM = "vllm"
    OLLAMA = "ollama"
    CUSTOM = "custom"


PROVIDER_PRESETS: dict[ModelProvider, tuple[str | None, str | None]] = {
    # provider -> (default base_url, default api_key_env)
    ModelProvider.OPENAI: (None, "OPENAI_API_KEY"),
    ModelProvider.OPENROUTER: ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    ModelProvider.VLLM: ("http://localhost:8000/v1", None),
    ModelProvider.OLLAMA: ("http://localhost:11434/v1", None),
    ModelProvider.CUSTOM: (None, None),
}


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


def expand_env(value: str, env: Mapping[str, str]) -> str:
    """Expand ``${VAR}`` / ``${VAR:-default}`` in a single string."""

    def replace(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        current = env.get(name)
        if current:
            return current
        if default is not None:
            return default
        raise ConfigurationError(
            f"Environment variable {name!r} is not set but is referenced by the configuration"
        )

    return _ENV_PATTERN.sub(replace, value)


def _expand_tree(value: Any, env: Mapping[str, str]) -> Any:
    if isinstance(value, str):
        return expand_env(value, env)
    if isinstance(value, list):
        return [_expand_tree(item, env) for item in value]
    if isinstance(value, dict):
        return {key: _expand_tree(item, env) for key, item in value.items()}
    return value


def _apply_ai_environment(data: dict[str, Any], env: Mapping[str, str]) -> dict[str, Any]:
    """Apply the documented AI_* profile while keeping credentials in the environment."""
    raw_provider = (env.get("AI_PROVIDER") or "").strip().lower()
    if not raw_provider:
        return data

    providers = {
        "compatible": ModelProvider.CUSTOM.value,
        "custom": ModelProvider.CUSTOM.value,
        "openai": ModelProvider.OPENAI.value,
        "openrouter": ModelProvider.OPENROUTER.value,
        "ollama": ModelProvider.OLLAMA.value,
        "vllm": ModelProvider.VLLM.value,
    }
    provider = providers.get(raw_provider)
    if provider is None:
        raise ConfigurationError(
            "Unsupported AI_PROVIDER. Choose compatible, openai, openrouter, ollama or vllm."
        )

    source_models = data.get("models")
    if not isinstance(source_models, dict):
        raise ConfigurationError("AI_PROVIDER requires a configured models object")
    profile_name = str(data.get("default_model") or "default")
    existing = source_models.get(profile_name, {})
    if not isinstance(existing, dict):
        raise ConfigurationError("AI_PROVIDER requires the default model to be an object")

    model_settings = dict(existing)
    model_settings["provider"] = provider
    model_settings["api_key_env"] = (
        "AI_API_KEY"
        if provider
        in {ModelProvider.CUSTOM.value, ModelProvider.OPENAI.value, ModelProvider.OPENROUTER.value}
        else None
    )
    if env.get("AI_DEFAULT_MODEL"):
        model_settings["model"] = env["AI_DEFAULT_MODEL"]
    if env.get("AI_BASE_URL"):
        model_settings["base_url"] = env["AI_BASE_URL"]
    if provider == ModelProvider.CUSTOM.value and not model_settings.get("base_url"):
        raise ConfigurationError("AI_PROVIDER=compatible requires AI_BASE_URL")

    result = dict(data)
    models = dict(source_models)
    models[profile_name] = model_settings
    result["models"] = models
    result["default_model"] = profile_name
    return result


class ModelCapabilities(_StrictModel):
    """Explicit capabilities. Never assume every OpenAI-compatible server has all of them."""

    tool_calling: bool = True
    structured_output: bool = False
    vision: bool = False
    streaming: bool = True
    context_window: int | None = Field(default=None, ge=1)


class ModelSettings(_StrictModel):
    provider: ModelProvider = ModelProvider.OPENAI
    model: str = Field(min_length=1)
    base_url: str | None = None
    api_key_env: str | None = None
    timeout_seconds: float = Field(default=60.0, gt=0)
    max_retries: int = Field(default=2, ge=0, le=10)
    temperature: float | None = Field(default=None, ge=0, le=2)
    capabilities: ModelCapabilities = Field(default_factory=ModelCapabilities)
    fallbacks: list[str] = Field(default_factory=list)
    # Optional pricing used only for *estimates*; provider-reported usage is tracked separately.
    input_usd_per_mtok: float | None = Field(default=None, ge=0)
    output_usd_per_mtok: float | None = Field(default=None, ge=0)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError("base_url must be an absolute http(s) URL")
        if parts.username or parts.password:
            raise ValueError("base_url must not embed credentials")
        return value.rstrip("/")

    @field_validator("api_key_env")
    @classmethod
    def _empty_key_env_is_none(cls, value: str | None) -> str | None:
        return value or None

    @property
    def resolved_base_url(self) -> str | None:
        if self.base_url is not None:
            return self.base_url
        return PROVIDER_PRESETS[self.provider][0]

    @property
    def resolved_api_key_env(self) -> str | None:
        if self.api_key_env is not None:
            return self.api_key_env
        return PROVIDER_PRESETS[self.provider][1]

    def resolve_api_key(self, env: Mapping[str, str] | None = None) -> str | None:
        """Return the API key or raise a clear error if the required env var is absent."""
        source = os.environ if env is None else env
        env_name = self.resolved_api_key_env
        if env_name is None:
            return None
        key = source.get(env_name)
        if not key:
            raise MissingCredentialError(
                f"Missing API key: set {env_name} for model provider {self.provider.value!r}",
                env_var=env_name,
                provider=self.provider.value,
            )
        return key

    @model_validator(mode="after")
    def _validate_provider_requirements(self) -> ModelSettings:
        if self.provider is ModelProvider.CUSTOM and self.resolved_base_url is None:
            raise ValueError("provider 'custom' requires an explicit base_url")
        return self


class ServerConfigBase(_StrictModel):
    enabled: bool = True
    required_env: list[str] = Field(default_factory=list)
    profiles: list[str] = Field(default_factory=list)
    description: str | None = None
    trusted: bool = False
    timeout_seconds: float = Field(default=60.0, gt=0)
    max_retries: int = Field(default=1, ge=0, le=5)
    cost_per_call_usd: float = Field(default=0.0, ge=0)
    # Optional dotted path to a provider-confirmed cost in structured_content.
    # Only enable after verifying the provider's response schema.
    cost_field: str | None = None
    tool_allowlist: list[str] = Field(default_factory=list)

    @field_validator("profiles", "tool_allowlist")
    @classmethod
    def _clean_names(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values if value and value.strip()]
        if any(
            not _SERVER_NAME_PATTERN.match(value.replace(".", "_").replace("*", "x"))
            for value in cleaned
        ):
            raise ValueError(
                "profile and tool names may only contain letters, digits, '_', '-', '.' and '*'"
            )
        return cleaned

    @field_validator("required_env")
    @classmethod
    def _clean_env_names(cls, values: list[str]) -> list[str]:
        for value in values:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
                raise ValueError(f"invalid environment variable name: {value!r}")
        return values

    @field_validator("cost_field")
    @classmethod
    def _clean_cost_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_.]+", value):
            raise ValueError("cost_field must be a dotted path such as 'meta.charged_usd'")
        return value


class StdioServerConfig(ServerConfigBase):
    transport: Literal["stdio"] = "stdio"
    command: str = Field(min_length=1)
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    encoding: str = "utf-8"
    encoding_error_handler: Literal["strict", "ignore", "replace"] = "strict"

    @field_validator("env")
    @classmethod
    def _validate_env(cls, values: dict[str, str]) -> dict[str, str]:
        for key, value in values.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                raise ValueError(f"invalid environment variable name: {key!r}")
            if "\x00" in value:
                raise ValueError(f"environment value for {key!r} contains a NUL byte")
        return values


class HttpServerConfig(ServerConfigBase):
    transport: Literal["streamable_http"] = "streamable_http"
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    headers_env: dict[str, str] = Field(default_factory=dict)
    verify_tls: bool = True

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError("url must be an absolute http(s) URL")
        if parts.username or parts.password:
            raise ValueError("url must not embed credentials; use headers or headers_env")
        if any(ch in value for ch in "\r\n\x00"):
            raise ValueError("url contains control characters")
        return value

    @field_validator("headers", "headers_env")
    @classmethod
    def _validate_headers(cls, values: dict[str, str]) -> dict[str, str]:
        for name, value in values.items():
            if not re.fullmatch(r"[A-Za-z0-9-]+", name):
                raise ValueError(f"invalid HTTP header name: {name!r}")
            if "\r" in value or "\n" in value or "\x00" in value:
                raise ValueError(f"header {name!r} contains control characters")
        return values

    @model_validator(mode="after")
    def _no_duplicate_header_sources(self) -> HttpServerConfig:
        overlap = set(self.headers) & set(self.headers_env)
        if overlap:
            raise ValueError(
                f"headers and headers_env define the same header(s): {sorted(overlap)}"
            )
        return self


ServerConfig = Annotated[StdioServerConfig | HttpServerConfig, Field(discriminator="transport")]


class ToolProfileConfig(_StrictModel):
    """A deterministic tool filter.

    Patterns use shell-style matching (``fnmatch``) against tool ids such as
    ``exa.search_web`` and against server names.
    """

    include_servers: list[str] = Field(default_factory=lambda: ["*"])
    include_tools: list[str] = Field(default_factory=lambda: ["*"])
    exclude_tools: list[str] = Field(default_factory=list)
    description: str | None = None


class ExecutionConfig(_StrictModel):
    max_steps: int = Field(default=8, ge=1, le=64)
    max_repeated_tool_calls: int = Field(default=2, ge=1, le=10)
    max_usd: float = Field(default=0.25, gt=0)
    timeout_seconds: float = Field(default=300.0, gt=0)
    profile: str = "web"
    max_tools: int = Field(default=16, ge=1, le=128)
    max_tool_output_chars: int = Field(default=20_000, ge=500, le=500_000)
    max_synthesis_retries: int = Field(default=0, ge=0, le=2)
    approval_required_above_usd: float | None = Field(default=None, ge=0)
    # Permit the recovery decision to propose a mutating retry. ToolInvoker
    # still requires a fresh human approval before dispatching that retry.
    retry_mutating_tools: bool = False


class AgentConfig(_StrictModel):
    runtime: Literal["langgraph"] = "langgraph"
    system_prompt_path: str | None = None


class PolicyConfig(_StrictModel):
    allowed_tools: list[str] | None = None
    denied_tools: list[str] = Field(default_factory=list)
    read_only_tools: list[str] = Field(default_factory=list)
    require_approval_for: list[str] = Field(default_factory=list)
    auto_approve_read_only: bool = True
    trust_remote_servers: bool = False
    allow_private_network: bool = False
    tool_costs: dict[str, float] = Field(default_factory=dict)

    @field_validator("tool_costs")
    @classmethod
    def _validate_costs(cls, values: dict[str, float]) -> dict[str, float]:
        for name, cost in values.items():
            if cost < 0:
                raise ValueError(f"tool cost for {name!r} must be >= 0")
        return values


class JevConfig(_StrictModel):
    base_url: str = "https://api.typesafe.ai"
    model: str = "jev-latest"
    api_key_env: str = "TYPESAFE_API_KEY"
    timeout_seconds: float = Field(default=10.0, gt=0)
    max_retries: int = Field(default=2, ge=0, le=5)
    # Documented TypeSafe price: $42 per billion input tokens == $0.042 per million.
    # Output tokens are free of charge. Used only for local estimates.
    input_usd_per_mtok: float | None = Field(default=0.042, ge=0)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError("jev.base_url must be an absolute http(s) URL")
        return value.rstrip("/")

    @field_validator("api_key_env")
    @classmethod
    def _validate_key_env(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
            raise ValueError("jev.api_key_env must be an environment variable name")
        return value


class LLMDecisionConfig(_StrictModel):
    base_url: str | None = None
    model: str = ""
    api_key_env: str | None = None
    timeout_seconds: float = Field(default=20.0, gt=0)
    max_retries: int = Field(default=1, ge=0, le=5)
    structured_outputs: bool = True
    input_usd_per_mtok: float | None = Field(default=None, ge=0)
    output_usd_per_mtok: float | None = Field(default=None, ge=0)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError("decisions.llm.base_url must be an absolute http(s) URL")
        return value.rstrip("/")


class DecisionTaskFlags(_StrictModel):
    model_routing: bool = True
    tool_selection: bool = False
    risk_assessment: bool = True
    result_evaluation: bool = True
    recovery: bool = False
    loop_control: bool = False

    def enabled(self, task: str) -> bool:
        return bool(getattr(self, task, False))


class DecisionsConfig(_StrictModel):
    enabled: bool = True
    provider: Literal["deterministic", "jev", "llm", "local"] = "deterministic"
    fallback_provider: Literal["deterministic", "llm", "local"] | None = "deterministic"
    min_confidence: float = Field(default=0.7, ge=0, le=1)
    on_low_confidence: Literal["fallback", "escalate", "deny"] = "escalate"
    tasks: DecisionTaskFlags = Field(default_factory=DecisionTaskFlags)
    jev: JevConfig = Field(default_factory=JevConfig)
    llm: LLMDecisionConfig = Field(default_factory=LLMDecisionConfig)

    @model_validator(mode="after")
    def _validate_provider_config(self) -> DecisionsConfig:
        if self.provider in {"llm", "local"}:
            if not self.llm.model:
                raise ValueError(
                    "decisions.llm.model is required when provider is 'llm' or 'local'"
                )
            if self.provider == "local" and self.llm.base_url is None:
                raise ValueError("provider 'local' requires decisions.llm.base_url")
        return self


class ObservabilityConfig(_StrictModel):
    enabled: bool = True
    trace_dir: str = "traces"
    max_field_chars: int = Field(default=2_000, ge=100, le=100_000)
    redact_keys: list[str] = Field(
        default_factory=lambda: [
            "api_key",
            "apikey",
            "authorization",
            "token",
            "secret",
            "password",
            "cookie",
            "set-cookie",
        ]
    )


class ReActMCPConfig(_StrictModel):
    version: Literal[2] = 2
    models: dict[str, ModelSettings] = Field(min_length=1)
    default_model: str = "default"
    agent: AgentConfig = Field(default_factory=AgentConfig)
    servers: dict[str, ServerConfig] = Field(default_factory=dict)
    tool_profiles: dict[str, ToolProfileConfig] = Field(default_factory=dict)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    policies: PolicyConfig = Field(default_factory=PolicyConfig)
    decisions: DecisionsConfig = Field(default_factory=DecisionsConfig)
    observability: ObservabilityConfig = Field(default_factory=ObservabilityConfig)
    config_path: Path | None = Field(default=None, exclude=True)

    @field_validator("servers")
    @classmethod
    def _validate_server_names(cls, values: dict[str, ServerConfig]) -> dict[str, ServerConfig]:
        for name in values:
            if not _SERVER_NAME_PATTERN.match(name):
                raise ValueError(f"invalid server name: {name!r}")
        return values

    @field_validator("tool_profiles")
    @classmethod
    def _validate_profile_names(
        cls, values: dict[str, ToolProfileConfig]
    ) -> dict[str, ToolProfileConfig]:
        for name in values:
            if not _SERVER_NAME_PATTERN.match(name):
                raise ValueError(f"invalid tool profile name: {name!r}")
        return values

    @model_validator(mode="after")
    def _validate_references(self) -> ReActMCPConfig:
        if self.default_model not in self.models:
            raise ValueError(f"default_model {self.default_model!r} is not defined in models")
        for name, model in self.models.items():
            for fallback in model.fallbacks:
                if fallback not in self.models:
                    raise ValueError(f"model {name!r} references unknown fallback {fallback!r}")
                if fallback == name:
                    raise ValueError(f"model {name!r} cannot fall back to itself")
            if len(model.fallbacks) > MAX_FALLBACK_CHAIN:
                raise ValueError(
                    f"model {name!r} declares {len(model.fallbacks)} fallbacks; "
                    f"at most {MAX_FALLBACK_CHAIN} are allowed"
                )
        _assert_no_fallback_cycles(self.models)
        return self

    @property
    def enabled_servers(self) -> dict[str, ServerConfig]:
        return {name: server for name, server in self.servers.items() if server.enabled}

    @property
    def base_dir(self) -> Path:
        return self.config_path.parent if self.config_path is not None else Path.cwd()

    def resolve_path(self, value: str | Path) -> Path:
        path = Path(value)
        return path if path.is_absolute() else (self.base_dir / path).resolve()

    def model_dump_safe(self) -> dict[str, Any]:
        """Dump configuration for logs/CLI without the config path."""
        return self.model_dump(mode="json", exclude={"config_path"})


def _assert_no_fallback_cycles(models: Mapping[str, ModelSettings]) -> None:
    for start in models:
        seen: list[str] = []
        current: str | None = start
        while current is not None:
            if current in seen:
                raise ValueError(f"fallback cycle detected: {' -> '.join([*seen, current])}")
            seen.append(current)
            current = models[current].fallbacks[0] if models[current].fallbacks else None


def is_legacy_config(data: Mapping[str, Any]) -> bool:
    """Return True for the v1 ``mcp_config.json`` shape."""
    if "settings" in data:
        return True
    for key, value in data.items():
        if key in {"version", "models", "servers", "execution"}:
            continue
        if isinstance(value, dict) and "script" in value:
            return True
    return False


def migrate_legacy_config(data: Mapping[str, Any]) -> dict[str, Any]:
    """Convert the v1 configuration shape into a v2 configuration dict.

    The migration is intentionally conservative: it preserves server names,
    environment requirements, enable/disable state and the configured model. It
    does not invent a model if the legacy file has none.
    """
    settings = data.get("settings") or {}
    if not isinstance(settings, dict):
        raise ConfigurationError("legacy config 'settings' must be an object")

    model_name = settings.get("model")
    if not model_name:
        raise ConfigurationError(
            "legacy config does not define settings.model; add a model before migrating"
        )

    servers: dict[str, Any] = {}
    for name, value in data.items():
        if name == "settings" or not isinstance(value, dict) or "script" not in value:
            continue
        script = value.get("script")
        if not isinstance(script, str) or not script:
            raise ConfigurationError(f"legacy server {name!r} has an invalid script")
        servers[name] = {
            "transport": "stdio",
            "command": sys.executable,
            "args": [script],
            "enabled": bool(value.get("active", False)),
            "required_env": list(value.get("required_env_vars", [])),
            "description": value.get("description"),
            "encoding_error_handler": value.get("encoding_error_handler", "strict"),
        }

    return {
        "version": 2,
        "default_model": "default",
        "models": {
            "default": {
                "provider": "openai",
                "model": str(model_name),
                "api_key_env": "OPENAI_API_KEY",
            }
        },
        "agent": {"system_prompt_path": settings.get("system_prompt_path")},
        "servers": servers,
        "execution": {"profile": "hybrid"},
    }


def discover_config_path(start: Path | None = None) -> Path:
    directory = Path.cwd() if start is None else Path(start)
    for name in DEFAULT_CONFIG_FILENAMES:
        candidate = directory / name
        if candidate.is_file():
            return candidate
    raise ConfigurationError(
        "No configuration file found. Looked for: " + ", ".join(DEFAULT_CONFIG_FILENAMES)
    )


def _read_config_file(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise ConfigurationError(f"Configuration file not found: {path}") from exc
    except OSError as exc:
        raise ConfigurationError(f"Cannot read configuration file {path}: {exc}") from exc

    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"Invalid YAML/JSON in {path}: {exc}") from exc
    if data is None:
        raise ConfigurationError(f"Configuration file is empty: {path}")
    if not isinstance(data, dict):
        raise ConfigurationError(f"Configuration root must be a mapping: {path}")
    return data


def _format_validation_error(exc: ValidationError) -> str:
    lines = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error["loc"])
        lines.append(f"  - {location or '<root>'}: {error['msg']}")
    return "Invalid ReActMCP configuration:\n" + "\n".join(lines)


def load_config(
    path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    load_env_file: bool = True,
    dotenv_path: str | Path | None = None,
) -> ReActMCPConfig:
    """Load and validate configuration.

    ``.env`` values never override variables already present in the process
    environment (``override=False``).
    """
    if load_env_file:
        env_path = Path(dotenv_path) if dotenv_path is not None else Path.cwd() / ".env"
        if env_path.is_file():
            load_dotenv(dotenv_path=env_path, override=False)

    config_path = Path(path) if path is not None else discover_config_path()
    data = _read_config_file(config_path)
    source_env = os.environ if env is None else env
    expanded = _expand_tree(data, source_env)

    if is_legacy_config(expanded):
        expanded = migrate_legacy_config(expanded)

    expanded = _apply_ai_environment(expanded, source_env)

    try:
        config = ReActMCPConfig.model_validate(expanded)
    except ValidationError as exc:
        raise ConfigurationError(_format_validation_error(exc)) from exc

    config.config_path = config_path.resolve()
    return config


def config_to_json(config: ReActMCPConfig) -> str:
    return json.dumps(config.model_dump_safe(), indent=2, sort_keys=True)
