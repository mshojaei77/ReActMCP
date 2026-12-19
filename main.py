"""Deprecated compatibility shim for ``python main.py "your question"``.

ReActMCP v2 replaces the legacy script with the ``reactmcp`` CLI::

    reactmcp run "your question"
    # or
    python -m reactmcp run "your question"

This shim forwards ``python main.py "<goal>" [--config PATH]`` to the new
runtime so existing invocations keep working. It requires the optional
``agent`` extra and a valid ``reactmcp.yaml`` (a legacy ``mcp_config.json`` is
migrated automatically on load).
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    print(
        "WARNING: main.py is deprecated and will be removed in a future release. "
        'Use `reactmcp run "<goal>"` instead.',
        file=sys.stderr,
    )
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        print('Usage: python main.py "<goal>" [--config PATH] [--profile NAME] [--max-usd N]')
        return 0 if args else 2
    goal = args[0]
    from reactmcp.cli import main as cli_main

    return cli_main(["run", goal, *args[1:]])


if __name__ == "__main__":
    raise SystemExit(main())
