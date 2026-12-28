"""Launch command handler for the Stackemic CLI."""

from __future__ import annotations

import sys
from argparse import Namespace

_SURFACES = ("cli", "mcp", "asgi")


def handle_launch(args: Namespace) -> int:
    surface = getattr(args, "surface", None)
    if surface not in _SURFACES:
        print(f"Error: Unknown surface '{surface}'.")
        return 1

    handed_off = _hand_off_to_running_installation(args)
    if handed_off is not None:
        return handed_off
    if surface == "cli":
        return _launch_cli(args)
    if surface == "mcp":
        return _launch_mcp(args)
    return _launch_asgi(args)


def _hand_off_to_running_installation(args: Namespace) -> int | None:
    """Run this launch with the installation that runs the shared runtime, if it must."""

    from stackemic.runtime.application_service import handoff

    target = handoff.running_installation_handoff(args.app)
    if target is None:
        return None
    print(
        f"Another installation of app '{args.app}' runs the shared runtime from "
        f"{target.running_prefix} (version {target.running_version or 'unknown'}). "
        f"This launcher runs from {target.local_prefix}, so it hands off to {target.cli} "
        "and uses that runtime.",
        file=sys.stderr,
    )
    return handoff.run_handoff(target.cli, _launch_argv(args))


def _launch_argv(args: Namespace) -> list[str]:
    """Rebuild the ``stackemic launch`` arguments of ``args``."""

    argv = ["launch", args.app, args.surface]
    if args.surface == "cli":
        command_args = list(getattr(args, "command_args", ()) or ())
        if command_args and command_args[0] != "--":
            command_args.insert(0, "--")
        return [*argv, *command_args]
    if args.surface == "mcp":
        server = getattr(args, "server", None)
        return [*argv, "--server", server] if server else argv
    return [
        *argv,
        "--host",
        str(getattr(args, "host", "127.0.0.1")),
        "--port",
        str(getattr(args, "port", 8000)),
    ]


def _launch_cli(args: Namespace) -> int:
    from stackemic.adapters.cli.launcher import main

    argv = list(getattr(args, "command_args", ()) or ())
    if argv[:1] == ["--"]:
        argv = argv[1:]
    return int(main(app_name=args.app, argv=argv))


def _launch_mcp(args: Namespace) -> int:
    from stackemic.adapters.fastmcp.launcher import main

    argv = ["--app", args.app]
    server = getattr(args, "server", None)
    if server:
        argv.extend(["--server", server])
    return int(main(argv))


def _launch_asgi(args: Namespace) -> int:
    from stackemic.adapters.asgi.launcher import main

    host = getattr(args, "host", "127.0.0.1")
    port = getattr(args, "port", 8000)
    return int(main(["--app", args.app, "--host", str(host), "--port", str(port)]))


__all__ = ["handle_launch"]
