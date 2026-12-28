"""Installed ``<app>-mcp`` command: hands the stdio session to the native relay."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import sysconfig
from pathlib import Path
from typing import NoReturn, Sequence

from stackemic.runtime.application_service import infer_app_name

RELAY_NAME = "stackemic-fastmcp"
_APP_SUFFIXES = ("-mcp", "-fastmcp", "_mcp", "_fastmcp")


def relay_executable() -> Path:
    suffix = ".exe" if os.name == "nt" else ""
    return Path(sysconfig.get_path("scripts")) / f"{RELAY_NAME}{suffix}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stackemic-fastmcp")
    parser.add_argument(
        "--app",
        dest="app_name",
        default=None,
        help="Installed app name (defaults to the console script name)",
    )
    parser.add_argument(
        "--server",
        default=None,
        help="Bridge this MCP server (optional when the app exposes exactly one)",
    )
    args = parser.parse_args(argv)
    app_name = args.app_name or infer_app_name(suffixes=_APP_SUFFIXES)
    relay = relay_executable()
    if not relay.is_file():
        print(
            f"Error: The native MCP relay '{relay}' is not installed. "
            "Install stackemic-fastmcp-relay for this platform.",
            file=sys.stderr,
        )
        return 1
    # The relay outlives an upgrade that removes this environment. The path of this command
    # then leads to the environment that replaced it.
    command = [str(relay), "--app", app_name, "--python", sys.executable]
    command += ["--launcher", os.path.abspath(sys.argv[0])]
    if args.server is not None:
        command += ["--server", args.server]
    return _exec_relay(command)


def _exec_relay(command: list[str]) -> int:
    sys.stdout.flush()
    sys.stderr.flush()
    if os.name == "nt":
        # Windows has no exec that keeps the process identity the MCP client waits on.
        return subprocess.run(command, check=False).returncode
    _replace_process(command)


def _replace_process(command: list[str]) -> NoReturn:
    os.execv(command[0], command)
    raise AssertionError("os.execv returned")


if __name__ == "__main__":
    raise SystemExit(main())
