"""Command-line interface for ReActMCP.

Subcommands:
    run            Run a goal with configured MCP tools
    tools          Discover MCP tools and show the selected profile
    doctor         Check configuration, credentials and optional extras
    migrate-config Convert a legacy v1 mcp_config.json to reactmcp.yaml
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.util
import json
import os
import platform
import sys
from pathlib import Path
from typing import Any

import yaml

from reactmcp import __version__
from reactmcp.core.config import (
    ReActMCPConfig,
    is_legacy_config,
    load_config,
    migrate_legacy_config,
)
from reactmcp.core.errors import ConfigurationError, ReActMCPError
from reactmcp.core.security import redact_text


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def _load(args: argparse.Namespace) -> ReActMCPConfig:
    return load_config(getattr(args, "config", None))


def _module_available(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


async def _run_goal(args: argparse.Namespace) -> int:
    try:
        from reactmcp.agents.runtime import AgentRuntime
    except ImportError:  # pragma: no cover - depends on optional extras
        print(
            "The agent runtime is not installed. Install it with: pip install 'reactmcp[agent]'",
            file=sys.stderr,
        )
        return 2

    config = _load(args)
    approval_handler = None

    if args.interactive:
        from reactmcp.agents.invoker import ApprovalRequest

        async def approval_handler(request: ApprovalRequest) -> bool:
            print("\nApproval required for a tool call:", file=sys.stderr)
            print(f"  Tool: {request.tool_id}", file=sys.stderr)
            print(f"  Reason: {request.reason}", file=sys.stderr)
            if request.risk_score is not None:
                print(f"  Risk score: {request.risk_score}", file=sys.stderr)
            print(
                f"  Arguments: {json.dumps(request.arguments, ensure_ascii=False)}",
                file=sys.stderr,
            )
            try:
                answer = await asyncio.to_thread(input, "Approve this call? [y/N] ")
            except EOFError:
                return False
            return answer.strip().lower() in {"y", "yes"}

    runtime = AgentRuntime(config)
    result = await runtime.run(
        args.goal,
        profile=args.profile,
        model_override=args.model,
        max_usd=args.max_usd,
        approval_handler=approval_handler,
    )
    if args.json:
        _print_json(result.model_dump(mode="json"))
    else:
        print(result.answer if result.answer else "(no answer)")
        print("", file=sys.stderr)
        print(f"Run ID: {result.run_id}", file=sys.stderr)
        print(f"Status: {result.status}", file=sys.stderr)
        print(
            f"Model: {result.model_config_name} ({result.model}) | "
            f"tools {result.tools_available} available, {result.tools_used} used",
            file=sys.stderr,
        )
        print(
            f"Cost: ${result.budget.get('spent_usd', 0):.6f} / "
            f"${result.budget.get('max_usd', 0):.2f}"
            + (
                f" ({result.budget.get('unpriced_model_calls', 0)} unpriced model call(s))"
                if result.budget.get("unpriced_model_calls")
                else ""
            ),
            file=sys.stderr,
        )
        if result.trace_path:
            print(f"Trace: {result.trace_path}", file=sys.stderr)
        if result.needs_review:
            print("Needs review: yes", file=sys.stderr)
        if result.server_failures:
            print("Server failures:", file=sys.stderr)
            for failure in result.server_failures:
                print(
                    f"  - {failure.get('server')}: {failure.get('code')}: {failure.get('message')}",
                    file=sys.stderr,
                )
        if result.error:
            print(f"Error: {result.error}", file=sys.stderr)
    return 0 if result.status in {"ok", "needs_review"} else 1


async def _discover_tools(args: argparse.Namespace) -> int:
    from reactmcp.mcp.manager import MCPManager
    from reactmcp.mcp.registry import ToolRegistry

    config = _load(args)
    manager = MCPManager(config.enabled_servers)
    try:
        tools, failures = await manager.discover_all()
        connected_servers = list(manager.connected_servers)
    finally:
        await manager.aclose()
    registry = ToolRegistry(tools)
    profile = args.profile or config.execution.profile
    server_allowlists = {
        name: list(server.tool_allowlist)
        for name, server in config.servers.items()
        if server.tool_allowlist
    }
    server_profiles = {name: list(server.profiles) for name, server in config.servers.items()}
    try:
        selection = registry.filter(
            profile,
            overrides=config.tool_profiles,
            server_profiles=server_profiles,
            server_allowlists=server_allowlists,
            max_tools=config.execution.max_tools,
        )
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    payload = {
        "profile": profile,
        "selected": [
            {
                "id": spec.id,
                "model_name": spec.model_name,
                "description": spec.description,
                "read_only": spec.annotations.read_only,
                "destructive": spec.annotations.destructive,
            }
            for spec in selection.tools
        ],
        "dropped": selection.dropped,
        "discovered": len(tools),
        "servers_connected": connected_servers,
        "failures": [failure.model_dump() for failure in failures],
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"Profile: {profile} ({len(selection.tools)} of {len(tools)} discovered tool(s))")
        for spec in selection.tools:
            flags = []
            if spec.annotations.read_only:
                flags.append("read-only")
            if spec.annotations.destructive:
                flags.append("destructive")
            suffix = f" [{', '.join(flags)}]" if flags else ""
            print(f"  - {spec.id} -> {spec.model_name}{suffix}")
        if selection.dropped:
            print(f"  ({selection.dropped} tool(s) dropped by max_tools)")
        if failures:
            print("Server failures:")
            for failure in failures:
                print(f"  - {failure.server}: {failure.code}: {failure.message}")
    return 0 if selection.tools or not failures else 1


def _diagnose(config: ReActMCPConfig) -> dict[str, Any]:
    env = os.environ
    models_report: dict[str, Any] = {}
    for name, settings in config.models.items():
        env_name = settings.resolved_api_key_env
        key_present = bool(env.get(env_name)) if env_name else None
        models_report[name] = {
            "provider": settings.provider.value,
            "model": settings.model,
            "base_url": settings.resolved_base_url,
            "api_key_env": env_name,
            "api_key_present": key_present,
            "default": name == config.default_model,
        }

    servers_report: dict[str, Any] = {}
    for name, server in config.servers.items():
        missing = [env_name for env_name in server.required_env if not env.get(env_name)]
        servers_report[name] = {
            "transport": server.transport,
            "enabled": server.enabled,
            "trusted": server.trusted,
            "required_env_missing": missing,
            "ready": server.enabled and not missing,
        }

    decisions: dict[str, Any] = {
        "enabled": config.decisions.enabled,
        "provider": config.decisions.provider,
        "fallback_provider": config.decisions.fallback_provider,
        "on_low_confidence": config.decisions.on_low_confidence,
        "tasks": config.decisions.tasks.model_dump(),
        "env": {},
    }
    if config.decisions.provider == "jev":
        key_name = config.decisions.jev.api_key_env
        decisions["env"][key_name] = bool(env.get(key_name))
    if config.decisions.provider in {"llm", "local"}:
        env_name = config.decisions.llm.api_key_env
        if env_name is None and config.decisions.provider == "llm":
            env_name = "OPENAI_API_KEY"
        if env_name:
            decisions["env"][env_name] = bool(env.get(env_name))

    extras = {
        "agent": all(
            _module_available(mod) for mod in ("langchain", "langchain_openai", "langgraph")
        ),
        "exa": _module_available("exa_py"),
        "firecrawl": _module_available("firecrawl"),
        "jev_http": _module_available("httpx"),
    }
    warnings: list[str] = []
    if not extras["agent"]:
        warnings.append("Agent extra is not installed; 'reactmcp run' is unavailable.")
    for name, report in servers_report.items():
        if report["enabled"] and report["required_env_missing"]:
            warnings.append(
                f"Server {name!r} is missing environment variables: "
                + ", ".join(report["required_env_missing"])
            )
    if config.decisions.enabled and config.decisions.provider == "jev":
        key_name = config.decisions.jev.api_key_env
        if not env.get(key_name):
            warnings.append(
                f"Decisions use Jev but {key_name} is not set; "
                f"the engine will fall back to {config.decisions.fallback_provider!r}."
            )
    return {
        "reactmcp_version": __version__,
        "python": platform.python_version(),
        "config_path": str(config.config_path) if config.config_path else None,
        "models": models_report,
        "servers": servers_report,
        "decisions": decisions,
        "extras": extras,
        "execution": {
            "profile": config.execution.profile,
            "max_steps": config.execution.max_steps,
            "max_usd": config.execution.max_usd,
        },
        "warnings": warnings,
    }


def _doctor(args: argparse.Namespace) -> int:
    _check_mcp_version()
    try:
        config = _load(args)
        report = _diagnose(config)
    except ConfigurationError as exc:
        if args.json:
            _print_json({"ok": False, "error": str(exc)})
        else:
            print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    report["ok"] = True
    if args.json:
        _print_json(report)
    else:
        print(f"ReActMCP {report['reactmcp_version']} on Python {report['python']}")
        print(f"Config: {report['config_path']}")
        print("Models:")
        for name, entry in report["models"].items():
            marker = "*" if entry["default"] else " "
            key_state = (
                "no key needed"
                if entry["api_key_env"] is None
                else ("key present" if entry["api_key_present"] else "KEY MISSING")
            )
            print(
                f"  {marker} {name}: {entry['provider']}/{entry['model']} "
                f"[{entry['api_key_env'] or '-'}: {key_state}]"
            )
        print("Servers:")
        for name, entry in report["servers"].items():
            state = "ready" if entry["ready"] else "not ready"
            print(
                f"  - {name} ({entry['transport']}): {state}"
                + (
                    f" (missing: {', '.join(entry['required_env_missing'])})"
                    if entry["required_env_missing"]
                    else ""
                )
            )
        print("Extras:")
        for name, present in report["extras"].items():
            print(f"  - {name}: {'installed' if present else 'missing'}")
        if report["warnings"]:
            print("Warnings:")
            for warning in report["warnings"]:
                print(f"  - {warning}")
    return 0


def _check_mcp_version() -> None:
    from importlib.metadata import PackageNotFoundError, version

    try:
        import mcp  # noqa: F401
        from mcp.server.mcpserver import MCPServer  # noqa: F401
    except ImportError:
        print(
            "The installed MCP SDK is incompatible (mcp>=2.4 with MCPServer is required).",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    with contextlib.suppress(PackageNotFoundError):
        _ = version("mcp")


def _migrate_config(args: argparse.Namespace) -> int:
    source = Path(args.input)
    if not source.is_file():
        print(f"Input file not found: {source}", file=sys.stderr)
        return 2
    try:
        raw = json.loads(source.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        print(f"Cannot read legacy config {source}: {exc}", file=sys.stderr)
        return 2
    if not isinstance(raw, dict) or not is_legacy_config(raw):
        print(f"{source} does not look like a legacy mcp_config.json", file=sys.stderr)
        return 2
    try:
        migrated = migrate_legacy_config(raw)
        validated = ReActMCPConfig.model_validate(migrated)
    except Exception as exc:
        message = (
            str(exc) if isinstance(exc, ConfigurationError) else f"{type(exc).__name__}: {exc}"
        )
        print(f"Migration failed: {redact_text(message)}", file=sys.stderr)
        return 2

    # Make relative script paths independent of the current working directory.
    base_dir = source.resolve().parent
    for server in validated.servers.values():
        if server.transport == "stdio":
            resolved: list[str] = []
            for arg in server.args:
                candidate = Path(arg)
                if not candidate.is_absolute():
                    candidate = (base_dir / candidate).resolve()
                resolved.append(str(candidate))
            server.args = resolved

    output = Path(args.output) if args.output else source.with_name("reactmcp.yaml")
    if output.exists() and not args.force:
        print(f"Refusing to overwrite {output} (use --force)", file=sys.stderr)
        return 2
    payload = validated.model_dump_safe()
    payload.pop("config_path", None)
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            "# Migrated from legacy mcp_config.json by `reactmcp migrate-config`.\n"
            "# Review commands, arguments and model settings before running.\n"
            + yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
            newline="\n",
        )
    except OSError as exc:
        print(f"Cannot write {output}: {exc}", file=sys.stderr)
        return 2
    print(f"Wrote {output}")
    print("Review the generated model provider and server commands before running `reactmcp run`.")
    return 0


def _product_name() -> str:
    """Use `reactor` when invoked through the consumer alias, else `reactmcp`."""
    executable = Path(sys.argv[0]).name.lower()
    return "reactor" if executable.startswith("reactor") else "reactmcp"


def build_parser() -> argparse.ArgumentParser:
    product = _product_name()
    parser = argparse.ArgumentParser(
        prog=product, description=f"{product} — a local-first personal AI assistant"
    )
    parser.add_argument("--version", action="version", version=f"{product} {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Run a goal with configured MCP tools")
    run_parser.add_argument("goal", help="The task for the agent")
    run_parser.add_argument("--config", help="Path to reactmcp.yaml / .yml / mcp_config.json")
    run_parser.add_argument(
        "--profile", help="Tool profile (web, research, scraping, b2b, hybrid, or custom)"
    )
    run_parser.add_argument("--model", help="Use a configured model by name instead of routing")
    run_parser.add_argument("--max-usd", type=float, help="Override execution.max_usd for this run")
    run_parser.add_argument(
        "--interactive", action="store_true", help="Prompt for approval when required"
    )
    run_parser.add_argument("--json", action="store_true", help="Print the result as JSON")
    run_parser.set_defaults(func=_run_goal)

    tools_parser = subparsers.add_parser(
        "tools", help="Discover MCP tools and show the active profile"
    )
    tools_parser.add_argument("--config", help="Path to configuration file")
    tools_parser.add_argument("--profile", help="Profile to filter by")
    tools_parser.add_argument("--json", action="store_true", help="Print tool information as JSON")
    tools_parser.set_defaults(func=_discover_tools)

    doctor_parser = subparsers.add_parser(
        "doctor", help="Check configuration, credentials and extras"
    )
    doctor_parser.add_argument("--config", help="Path to configuration file")
    doctor_parser.add_argument("--json", action="store_true", help="Print diagnostics as JSON")
    doctor_parser.set_defaults(func=_doctor)

    migrate_parser = subparsers.add_parser(
        "migrate-config", help="Convert legacy mcp_config.json to reactmcp.yaml"
    )
    migrate_parser.add_argument("--input", default="mcp_config.json", help="Legacy config file")
    migrate_parser.add_argument(
        "--output", help="Output YAML file (default: reactmcp.yaml beside input)"
    )
    migrate_parser.add_argument(
        "--force", action="store_true", help="Overwrite an existing output file"
    )
    migrate_parser.set_defaults(func=_migrate_config)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if asyncio.iscoroutinefunction(args.func):
            return int(asyncio.run(args.func(args)))
        return int(args.func(args))
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130
    except ReActMCPError as exc:
        print(f"Error: {redact_text(str(exc))}", file=sys.stderr)
        return 2
    except ConfigurationError as exc:
        print(f"Configuration error: {redact_text(str(exc))}", file=sys.stderr)
        return 2


__all__ = ["build_parser", "main"]
