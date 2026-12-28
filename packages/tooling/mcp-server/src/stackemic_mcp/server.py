"""Stdio entry point for the Stackemic developer MCP server."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from stackemic.version import __version__

from .app import create_app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="stackemic-mcp")
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--project-root",
        default=".",
        help="Fixed project root exposed to developer tools (default: current directory)",
    )
    parser.add_argument(
        "--projects-root",
        action="append",
        default=[],
        help="Additional trusted root to scan for Stackemic projects (repeatable)",
    )
    parser.add_argument(
        "--enable-runtime-control",
        action="store_true",
        help="Enable application runtime start, stop, and restart tools for trusted projects",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        runtime = create_app(
            args.project_root,
            project_roots=tuple(args.projects_root),
            enable_runtime_control=args.enable_runtime_control,
        )
        facade = getattr(runtime, "mcp", None)
        if facade is None:
            raise RuntimeError("Stackemic developer MCP output was not built.")
        # Standard error is the log that the coding agent keeps for this server.
        facade.server("developer").run(show_banner=False)
    except (RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
