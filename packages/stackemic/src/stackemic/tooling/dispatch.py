"""Command dispatch for the Stackemic CLI."""

from __future__ import annotations

from argparse import Namespace

from .commands import (
    cli,
    doctor,
    freeze,
    init,
    mcp,
    migrate,
    network,
    openapi,
    report,
    router,
    runtime,
    setup,
    sync,
    tool,
    trust,
    validate,
)
from .commands.generate import _simple_generate
from .commands.launch import handle_launch
from .commands.run import _run_server


def dispatch(args: Namespace) -> int:
    """Dispatch parsed CLI args to command handlers."""
    if args.command == "endpoints":
        return router.handle_endpoints(args)

    if args.command == "router":
        return router.handle_router(args)

    if args.command == "openapi":
        return openapi.handle_openapi(args)

    if args.command == "stats":
        return report.handle_stats(args)

    if args.command == "report":
        return report.handle_report(args)

    if args.command == "sync":
        return sync.handle_sync(args)

    if args.command == "freeze":
        return freeze.handle_freeze(args)

    if args.command == "validate":
        return validate.handle_validate(args)

    if args.command == "network":
        return network.handle_network(args)

    if args.command == "migrate":
        return migrate.handle_migrate(args)

    if args.command == "runtime":
        return runtime.handle_runtime(args)

    if args.command == "doctor":
        return doctor.handle_doctor(args)

    if args.command == "init":
        return init.handle_init(args)

    if args.command == "setup":
        return setup.handle_setup(args)

    if args.command == "update":
        return setup.handle_update(args)

    if args.command == "uninstall":
        return setup.handle_uninstall(args)

    if args.command == "generate":
        return _simple_generate(args)

    if args.command == "cli":
        return cli.handle_cli(args)

    if args.command == "mcp":
        return mcp.handle_mcp(args)

    if args.command == "run":
        return _run_server(args)

    if args.command == "launch":
        return handle_launch(args)

    if args.command == "tool":
        return tool.handle_tool(args)

    if args.command == "trust":
        return trust.handle_trust(args)

    return 1
