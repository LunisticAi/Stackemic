"""CLI command handlers backed by the persistent installed application runtime."""

from __future__ import annotations

import json
import sys
from argparse import Namespace

from stackemic.console.encoding import write_console_text
from stackemic.runtime.application_service import ApplicationRuntimeClient


def _run(args: Namespace) -> int:
    argv = list(getattr(args, "command_args", ()) or ())
    if argv[:1] == ["--"]:
        argv = argv[1:]
    try:
        runtime = ApplicationRuntimeClient(app_name=args.app_ref)
        runtime.ensure_running()
        result = runtime.invoke_cli(argv)
    except RuntimeError as exc:
        write_console_text(sys.stderr, f"Error: {exc}\n")
        return 1
    if result.stdout:
        write_console_text(sys.stdout, result.stdout)
    if result.stderr:
        write_console_text(sys.stderr, result.stderr)
    return result.exit_code


def _commands(args: Namespace) -> int:
    try:
        runtime = ApplicationRuntimeClient(app_name=args.app_ref)
        runtime.ensure_running()
        data = runtime.cli_commands()
    except RuntimeError as exc:
        write_console_text(sys.stderr, f"Error: {exc}\n")
        return 1

    if getattr(args, "json", False):
        write_console_text(sys.stdout, f"{json.dumps(data, indent=2, sort_keys=True)}\n")
    else:
        commands = data.get("names") or data.get("commands") or ()
        for entry in commands:
            rendered = " ".join(entry) if isinstance(entry, (tuple, list)) else entry
            write_console_text(sys.stdout, f"{rendered}\n")
    return 0


def handle_cli(args: Namespace) -> int:
    if args.cli_cmd == "run":
        return _run(args)
    if args.cli_cmd == "commands":
        return _commands(args)
    write_console_text(
        sys.stdout,
        f"Error: Unknown cli subcommand '{getattr(args, 'cli_cmd', None)}'.\n",
    )
    return 1


__all__ = ["handle_cli"]
