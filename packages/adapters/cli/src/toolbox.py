"""CLI adapter commands for an installed application's native Typer surface."""

from __future__ import annotations

import json
from pathlib import Path

from stackemic.tooling.toolbox.install import InstallContext

SCRIPT_TARGET = "stackemic.adapters.cli.launcher:main"


def install(project: Path, *, context: InstallContext) -> int:
    """Install or verify the declared application CLI in one uv tool."""
    context.install(project, interface="cli", surface=None, script_target=SCRIPT_TARGET)
    return 0


def commands(app: str, *, context: InstallContext) -> int:
    """List the installed application's projected CLI commands."""
    runtime = context.runtime(app, "cli")
    data = runtime.cli_commands()
    print(json.dumps(data, sort_keys=True, indent=2))
    return 0


def run(app: str, args: list[str], *, context: InstallContext) -> int:
    """Run native CLI tokens after -- through the installed app."""
    context.require(app, "cli")
    from stackemic.adapters.cli.launcher import main

    return int(main(app_name=app, argv=args))


def help(app: str, path: str | None = None, *, context: InstallContext) -> int:
    """Show native Typer help for the app or a command path."""
    tokens = path.split() if path else []
    return run(app, [*tokens, "--help"], context=context)


COMMANDS = {"install": install, "commands": commands, "run": run, "help": help}
