"""Tool registry and deterministic profile filtering."""

from __future__ import annotations

import hashlib
from fnmatch import fnmatchcase

from pydantic import BaseModel, ConfigDict

from reactmcp.core.config import ToolProfileConfig
from reactmcp.core.errors import ConfigurationError, ToolNotFoundError
from reactmcp.mcp.models import MAX_TOOL_NAME_LENGTH, ToolSpec, make_model_tool_name

# Profiles are pattern sets matched against ``server.tool``, the bare tool name
# and the model-facing name, case-insensitively. They can be overridden or
# extended under ``tool_profiles`` in the configuration file.
BUILTIN_PROFILES: dict[str, ToolProfileConfig] = {
    "web": ToolProfileConfig(
        include_tools=[
            "*search*",
            "*fetch*",
            "*browse*",
            "*scrape*",
            "*crawl*",
            "*map*",
            "*extract*",
        ],
        description="Web search and page access tools",
    ),
    "research": ToolProfileConfig(
        include_tools=[
            "*search*",
            "*research*",
            "*answer*",
            "*extract*",
            "*scrape*",
            "*map*",
            "*crawl*",
            "*contents*",
        ],
        description="Search, extraction and crawling tools for research tasks",
    ),
    "scraping": ToolProfileConfig(
        include_tools=["*scrape*", "*crawl*", "*map*", "*extract*"],
        description="Scraping, crawling, mapping and structured extraction",
    ),
    "b2b": ToolProfileConfig(
        include_tools=[
            "*search*",
            "*scrape*",
            "*extract*",
            "*map*",
            "*crawl*",
            "*company*",
            "*contact*",
            "*people*",
        ],
        description="Company and contact research tools",
    ),
    "hybrid": ToolProfileConfig(
        include_tools=["*"],
        description="Every discovered tool",
    ),
}


class ToolSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: str
    tools: list[ToolSpec]
    dropped: int = 0


def _match_any(patterns: list[str] | tuple[str, ...], values: tuple[str, ...]) -> str | None:
    for pattern in patterns:
        lowered = pattern.lower()
        for value in values:
            if fnmatchcase(value.lower(), lowered):
                return pattern
    return None


class ToolRegistry:
    """An immutable-by-convention index of discovered tools."""

    def __init__(self, specs: list[ToolSpec]) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._by_model_name: dict[str, ToolSpec] = {}
        for spec in sorted(specs, key=lambda item: item.id):
            if spec.id in self._specs:
                raise ConfigurationError(f"Duplicate tool id {spec.id!r}")
            model_name = spec.model_name
            if not model_name or len(model_name) > MAX_TOOL_NAME_LENGTH:
                model_name = make_model_tool_name(spec.server, spec.name)
            if model_name in self._by_model_name:
                digest = hashlib.sha256(spec.id.encode("utf-8")).hexdigest()[:8]
                model_name = make_model_tool_name(spec.server, f"{spec.name}_{digest}")
            normalized = spec.model_copy(update={"model_name": model_name})
            self._specs[normalized.id] = normalized
            self._by_model_name[model_name] = normalized

    def __len__(self) -> int:
        return len(self._specs)

    def all(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def get(self, model_name: str) -> ToolSpec:
        try:
            return self._by_model_name[model_name]
        except KeyError as exc:
            raise ToolNotFoundError("Unknown tool", tool=model_name) from exc

    def get_by_id(self, tool_id: str) -> ToolSpec:
        try:
            return self._specs[tool_id]
        except KeyError as exc:
            raise ToolNotFoundError("Unknown tool", tool=tool_id) from exc

    def has_model_name(self, model_name: str) -> bool:
        return model_name in self._by_model_name

    def profiles(
        self, overrides: dict[str, ToolProfileConfig] | None = None
    ) -> dict[str, ToolProfileConfig]:
        merged = dict(BUILTIN_PROFILES)
        if overrides:
            merged.update(overrides)
        return merged

    def filter(
        self,
        profile: str,
        *,
        overrides: dict[str, ToolProfileConfig] | None = None,
        server_profiles: dict[str, list[str]] | None = None,
        server_allowlists: dict[str, list[str]] | None = None,
        max_tools: int | None = None,
    ) -> ToolSelection:
        profiles = self.profiles(overrides)
        if profile not in profiles:
            raise ConfigurationError(
                f"Unknown tool profile {profile!r}; "
                f"available profiles: {', '.join(sorted(profiles))}"
            )
        profile_cfg = profiles[profile]
        selected: list[ToolSpec] = []
        for spec in self.all():
            if server_profiles is not None:
                declared = server_profiles.get(spec.server)
                if declared and profile not in declared:
                    continue
            allowlist = (server_allowlists or {}).get(spec.server, [])
            values = (spec.id, spec.name, spec.model_name)
            if allowlist and _match_any(allowlist, values) is None:
                continue
            if _match_any(profile_cfg.include_servers, (spec.server,)) is None:
                continue
            if _match_any(profile_cfg.include_tools, values) is None:
                continue
            if _match_any(profile_cfg.exclude_tools, values) is not None:
                continue
            selected.append(spec)

        dropped = 0
        if max_tools is not None and len(selected) > max_tools:
            dropped = len(selected) - max_tools
            selected = selected[:max_tools]
        return ToolSelection(profile=profile, tools=selected, dropped=dropped)
