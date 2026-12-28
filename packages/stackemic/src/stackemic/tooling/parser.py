"""Argparse wiring for the Stackemic CLI."""

from __future__ import annotations

import argparse
import math
from collections.abc import Callable
from pathlib import Path


def _finite_nonnegative_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("must be a finite nonnegative number")
    return value


def _finite_positive_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("must be a finite number greater than zero")
    return value


def _id_list(allowed: tuple[str, ...]) -> Callable[[str], list[str]]:
    def parse(raw: str) -> list[str]:
        values = list(dict.fromkeys(part.strip() for part in raw.split(",") if part.strip()))
        unknown = [value for value in values if value not in allowed]
        if unknown:
            raise argparse.ArgumentTypeError(
                f"unknown value {', '.join(unknown)}; choose from {', '.join(allowed)}"
            )
        return values

    return parse


_UNINSTALL_HELP = (
    "Reverse stackemic setup and update: remove the global tools they installed and "
    "restore the versions they replaced. To remove an installed app, use "
    "stackemic tool uninstall."
)


def _add_setup_commands(sub: argparse._SubParsersAction) -> None:
    from .setup.components import COMPONENT_IDS

    components = _id_list(COMPONENT_IDS)
    for name, help_text in (
        (
            "setup",
            "Install the Stackemic CLI, the developer tools, and the VS Code extension",
        ),
        ("update", "Update every installed Stackemic tool to the newest release"),
        ("uninstall", _UNINSTALL_HELP),
    ):
        command = sub.add_parser(name, help=help_text, description=help_text)
        command.add_argument(
            "--yes", action="store_true", help="Apply the selected plan without prompts"
        )
        command.add_argument(
            "--dry-run", action="store_true", help="Show the plan and change nothing"
        )
        command.add_argument(
            "--json", action="store_true", help="Print one JSON result object, no other output"
        )
        command.add_argument(
            "--only",
            type=components,
            metavar="IDS",
            help=f"Comma-separated components to select ({', '.join(COMPONENT_IDS)})",
        )
        command.add_argument(
            "--skip", type=components, metavar="IDS", help="Comma-separated components to clear"
        )
        if name == "uninstall":
            continue
        command.add_argument(
            "--source",
            metavar="CHECKOUT",
            help="Install from a Stackemic source checkout instead of the public release",
        )
        command.add_argument("--vsix", metavar="PATH", help="Install this VSIX file")
        if name == "setup":
            from .agents import HOST_IDS

            agents_group = command.add_mutually_exclusive_group()
            agents_group.add_argument(
                "--agents",
                type=_id_list(HOST_IDS),
                metavar="IDS",
                help=(
                    "Comma-separated coding agents that get the developer MCP server and the "
                    f"skills ({', '.join(HOST_IDS)}); default: the installed agents"
                ),
            )
            agents_group.add_argument(
                "--no-agents",
                action="store_true",
                help="Configure no coding agent and remove the entries that setup wrote",
            )
            from .agents import available_skills

            skill_ids = tuple(skill.id for skill in available_skills())
            skills_group = command.add_mutually_exclusive_group()
            skills_group.add_argument(
                "--skills",
                type=_id_list(skill_ids),
                metavar="IDS",
                help=(
                    "Comma-separated agent skills to install in the chosen agents "
                    "(default: every skill)"
                ),
            )
            skills_group.add_argument(
                "--no-skills",
                action="store_true",
                help="Install no skill and remove the skills that setup installed",
            )
            apps_group = command.add_mutually_exclusive_group()
            apps_group.add_argument(
                "--apps",
                type=_installed_apps,
                metavar="NAMES",
                help=(
                    "Comma-separated installed apps whose MCP servers the agents get "
                    "(default: the apps that are set up)"
                ),
            )
            apps_group.add_argument(
                "--no-apps",
                action="store_true",
                help="Remove the MCP entries of every installed app",
            )


def _installed_apps(raw: str) -> list[str]:
    from .toolbox import management

    return _id_list(management.installed_applications("mcp"))(raw)


def _add_mcp_app_commands(sub_mcp: argparse._SubParsersAction) -> None:
    from .agents import HOST_IDS

    app_help = "Installed application name; without it, the checkout in this folder"
    setup_help = "Register the MCP servers of an application in your coding agents"
    setup = sub_mcp.add_parser("setup", help=setup_help, description=setup_help)
    remove_help = "Remove the MCP entries and credentials of an application"
    remove = sub_mcp.add_parser("remove", help=remove_help, description=remove_help)
    config_help = "Print the MCP entries of an application for one coding agent"
    config = sub_mcp.add_parser("config", help=config_help, description=config_help)
    for command in (setup, remove, config):
        command.add_argument("app_ref", metavar="APP", nargs="?", default=None, help=app_help)
    config.add_argument(
        "--host", required=True, choices=HOST_IDS, help="Coding agent whose entry shape to print"
    )
    setup.add_argument(
        "--agents",
        type=_id_list(HOST_IDS),
        metavar="IDS",
        help=f"Comma-separated coding agents ({', '.join(HOST_IDS)})",
    )
    setup.add_argument(
        "--user", metavar="ACCOUNT", help="Account of the application that the agents act as"
    )
    setup.add_argument("--renew", action="store_true", help="Replace each credential")
    for command in (setup, config):
        command.add_argument(
            "--url", metavar="BASE_URL", help="Write HTTP entries of a deployed application"
        )
        command.add_argument(
            "--profile", metavar="NAME", help="Supervised runtime profile of the installed app"
        )
    environment = setup.add_mutually_exclusive_group()
    environment.add_argument(
        "--environment-file",
        type=Path,
        metavar="PATH",
        help="Set a private KEY=VALUE file that the app reads at each start",
    )
    environment.add_argument(
        "--no-environment-file", action="store_true", help="Forget the environment file"
    )
    for command in (setup, remove):
        command.add_argument("--yes", action="store_true", help="Apply without questions")
        command.add_argument(
            "--dry-run", action="store_true", help="Show the plan and change nothing"
        )
        command.add_argument(
            "--json", action="store_true", help="Print one JSON result object, no other output"
        )


def build_parser() -> argparse.ArgumentParser:
    from stackemic.version import __version__

    parser = argparse.ArgumentParser(
        prog="stackemic",
        description="Stackemic CLI for runtime, schema, and tooling workflows.",
    )
    parser.add_argument("--version", action="version", version=f"stackemic {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_endpoints = sub.add_parser(
        "endpoints", help="Generate endpoints .md from a stack factory + models"
    )
    p_endpoints.add_argument(
        "--module",
        required=True,
        help="Python module path containing the Stack factory and models",
    )
    p_endpoints.add_argument(
        "--stack-factory",
        default="Stack",
        help="Name of the Stack factory in the module (default: Stack)",
    )
    p_endpoints.add_argument(
        "--models",
        nargs="*",
        help="List of model/class names (primary StackemicModel first, then plugins). If omitted, auto-detects one StackemicModel + one plugin if present.",
    )
    p_endpoints.add_argument("--base-url", default="", help="Base URL prefix like /api")
    p_endpoints.add_argument(
        "--output",
        default="ENDPOINTS.md",
        help="Output Markdown path or JSON when --json is set",
    )
    p_endpoints.add_argument("--json", action="store_true", help="Output JSON instead of Markdown")

    # Offline freeze and validation tooling.
    p_freeze = sub.add_parser(
        "freeze",
        help="Generate an offline model and endpoint artifact",
        description="Generate an offline model and endpoint artifact for validation tooling.",
    )
    p_freeze.add_argument(
        "--module",
        required=True,
        help="Python module path containing the Stack factory and models",
    )
    p_freeze.add_argument(
        "--stack-factory",
        default="Stack",
        help="Name of the Stack factory in the module (default: Stack)",
    )
    p_freeze.add_argument(
        "--models",
        nargs="*",
        help="List of model/class names (primary StackemicModel first, then plugins). If omitted, auto-detects one StackemicModel + one plugin if present.",
    )
    p_freeze.add_argument(
        "--output",
        default="stackemic.freeze.json",
        help="Output path for freeze artifact",
    )

    p_validate = sub.add_parser(
        "validate", help="Validate a database against an offline freeze artifact"
    )
    p_validate.add_argument(
        "--db-url", required=True, help="SQLAlchemy DB URL, e.g., sqlite:///app.db"
    )
    p_validate.add_argument("--freeze", required=True, help="Path to stackemic.freeze.json")
    p_validate.add_argument(
        "--loose",
        action="store_true",
        help="Skip index and foreign key validation (default is strict)",
    )

    p_network = sub.add_parser("network", help="Manage the peer-to-peer node network")
    sub_n = p_network.add_subparsers(dest="network_cmd", required=True)

    def add_network_command(name: str, help_text: str) -> argparse.ArgumentParser:
        command = sub_n.add_parser(name, help=help_text)
        command.add_argument("--app", required=True, help="Application reference, module:attr")
        return command

    p_network_key = sub_n.add_parser(
        "key", help="Create, import, or show the node key, without an application"
    )
    sub_key = p_network_key.add_subparsers(dest="network_key_cmd", required=True)
    for key_command, key_help in (
        ("create", "Create the node key when it is missing"),
        ("import", "Store a private key file as the node key"),
        ("show", "Print the node ID of the node key"),
    ):
        p_key = sub_key.add_parser(key_command, help=key_help)
        p_key.add_argument(
            "--key-dir", required=True, help="Key directory that Network(key_dir=...) will use"
        )
        if key_command == "import":
            p_key.add_argument("source", help="Private file holding the 32-byte node key")

    add_network_command("init", "Create the network signing key and the admin certificate")
    p_network_invite = add_network_command("invite", "Create a one-time invite ticket")
    p_network_invite.add_argument(
        "--roles",
        required=True,
        help="Comma-separated role or permission names of the application, for example editor,reports.read",
    )
    p_network_invite.add_argument(
        "--label",
        action="append",
        default=None,
        metavar="LABEL",
        help="Display label of the member that joins, for example name.phone. "
        "Repeat it for more labels",
    )
    p_network_invite.add_argument("--tenant", default=None, help="Bind the certificate to a tenant")
    p_network_invite.add_argument(
        "--ttl", type=float, default=None, help="Invite lifetime in seconds"
    )
    p_network_invite.add_argument(
        "--application",
        default=None,
        metavar="NAME",
        help="Application that the invite admits (default: the application of this node)",
    )
    p_network_join = add_network_command("join", "Join a network with an invite ticket")
    p_network_join.add_argument("ticket", help="Invite ticket from `stackemic network invite`")
    p_network_leave = add_network_command(
        "leave", "Remove the membership of this stopped node and keep its node key"
    )
    p_network_leave.add_argument(
        "--discard-data",
        action="store_true",
        help="Delete the shared rows, files, vectors, and blobs of this node. "
        "The database is backed up first; the files and blobs are not",
    )
    add_network_command("members", "List known members and their revocation state")
    p_network_revoke = add_network_command("revoke", "Revoke a node")
    p_network_revoke.add_argument("node_id", help="Node ID to revoke")
    p_network_revoke.add_argument(
        "--reason", default=None, help="Reason recorded with the revocation"
    )
    p_network_revoke.add_argument(
        "--force",
        action="store_true",
        help="Revoke a node ID that this admin has never met",
    )
    p_network_grant = add_network_command("grant", "Change the roles of a member (admin node only)")
    p_network_grant.add_argument("node_id", help="Node ID of the member")
    for option, option_help in (
        ("--roles", "Names that replace the full grant, for example editor,reports.read"),
        ("--add", "Comma-separated role or permission names to add to the grant"),
        ("--remove", "Comma-separated names to remove from the grant"),
    ):
        p_network_grant.add_argument(option, default=None, metavar="NAMES", help=option_help)
    add_network_command(
        "roles", "Issue the admin certificate again with the configured roles (admin node only)"
    )
    add_network_command("status", "Show this node, its certificate, and stored peer state")
    p_network_quarantine = add_network_command(
        "quarantine", "List or discard the replicated changes that wait on this node"
    )
    p_network_quarantine.add_argument("action", choices=("list", "discard"))
    p_network_quarantine.add_argument("--origin", default=None, help="Node ID of the origin")
    p_network_quarantine.add_argument("--table", default=None, help="Replicated table name")
    p_network_quarantine.add_argument(
        "--reason", default=None, help="Reason, for example schema_mismatch or blocked"
    )
    p_network_quarantine.add_argument(
        "--fingerprint", default=None, help="Schema fingerprint of the change"
    )
    p_network_quarantine.add_argument(
        "--limit", type=int, default=100, help="Most changes to list (default: 100)"
    )
    p_network_quarantine.add_argument(
        "--all",
        action="store_true",
        dest="everything",
        help="Discard every waiting change when no other selection is given",
    )
    p_network_leases = add_network_command("leases", "List the network leases and their holders")
    p_network_leases.add_argument(
        "--prefix", default="", help="List only the leases whose name starts with this prefix"
    )
    p_network_release = add_network_command(
        "release-lease", "Free a network lease and raise its token (admin node only)"
    )
    p_network_release.add_argument("name", help="Lease name, for example network.reports.rollup")

    p_migrate = sub.add_parser(
        "migrate",
        help="Write the Alembic project files, upgrade production, or reset development",
    )
    sub_m = p_migrate.add_subparsers(dest="migrate_cmd", required=True)

    def add_app_argument(command: argparse.ArgumentParser, *, required: bool = False) -> None:
        command.add_argument(
            "--app",
            required=required,
            default=None if required else "app:app",
            help="Application target as module:attribute"
            + ("" if required else " (default: app:app)"),
        )

    p_migrate_init = sub_m.add_parser(
        "init",
        help="Write alembic.ini and migrations/env.py for the application, then use the alembic command",
    )
    add_app_argument(p_migrate_init, required=True)

    p_migrate_upgrade = sub_m.add_parser(
        "upgrade",
        help=(
            "Stop the runtime under the maintenance lease, back up the database, "
            "and run alembic upgrade heads"
        ),
    )
    add_app_argument(p_migrate_upgrade)
    p_migrate_upgrade.add_argument(
        "--lock-timeout",
        type=_finite_nonnegative_float,
        default=0.0,
        help="Seconds to wait for the application maintenance lease",
    )
    p_migrate_upgrade.add_argument(
        "--stop-timeout",
        type=_finite_positive_float,
        default=30.0,
        help="Seconds to stop a running runtime of the application (default: 30)",
    )
    p_migrate_upgrade.add_argument(
        "--backup-directory",
        type=Path,
        default=None,
        help="Directory for the verified backup (default: <database>.backups next to the database)",
    )
    p_migrate_upgrade.add_argument(
        "--json", action="store_true", help="Print the receipt as JSON instead of text"
    )

    p_migrate_reset = sub_m.add_parser(
        "reset",
        help="Delete the development database and run the development start (alembic upgrade heads and the models)",
    )
    add_app_argument(p_migrate_reset)
    p_migrate_reset.add_argument(
        "--lock-timeout",
        type=_finite_nonnegative_float,
        default=0.0,
        help="Seconds to wait for the application maintenance lease",
    )
    p_migrate_reset.add_argument(
        "--stop-timeout",
        type=_finite_positive_float,
        default=30.0,
        help="Seconds to stop a running runtime of the application (default: 30)",
    )
    p_migrate_reset.add_argument(
        "--yes", action="store_true", help="Confirm that the development database is deleted"
    )
    p_migrate_reset.add_argument(
        "--json", action="store_true", help="Print the receipt as JSON instead of text"
    )

    p_runtime = sub.add_parser(
        "runtime",
        help="Start, inspect, stop, or disable a persistent application runtime",
    )
    sub_runtime = p_runtime.add_subparsers(dest="runtime_cmd", required=True)

    def add_runtime_profile(command: argparse.ArgumentParser) -> None:
        command.add_argument(
            "--profile",
            default=None,
            help="Runtime profile; defaults to the STACKEMIC_RUNTIME_PROFILE environment variable",
        )

    for operation, summary in (
        ("start", "Start an application runtime"),
        ("status", "Show the state of an application runtime"),
        ("stop", "Stop an application runtime"),
        ("disable", "Stop an application runtime and keep it stopped until it is enabled"),
        ("enable", "Let a disabled application runtime start again, without starting it"),
    ):
        command = sub_runtime.add_parser(operation, help=summary)
        command.add_argument(
            "application",
            help="Exact application identity",
        )
        add_runtime_profile(command)
        if operation == "disable":
            command.add_argument(
                "--reason",
                default=None,
                help="Why the application is disabled; every refused start shows it",
            )
        if operation in {"stop", "disable"}:
            command.add_argument(
                "--timeout",
                type=_finite_nonnegative_float,
                default=30.0,
                help="Seconds to wait for the exact observed runtime to stop",
            )
    p_runtime_stack = sub_runtime.add_parser(
        "stack",
        help="Print the asyncio task and thread stacks of a running application runtime",
    )
    p_runtime_stack.add_argument("application", help="Exact application identity")
    add_runtime_profile(p_runtime_stack)
    p_runtime_stack.add_argument(
        "--timeout",
        type=_finite_nonnegative_float,
        default=10.0,
        help="Seconds to wait for the runtime to answer",
    )
    p_runtime_service = sub_runtime.add_parser(
        "service",
        help="Install, inspect, or remove the login/boot supervisor of an application runtime",
    )
    sub_service = p_runtime_service.add_subparsers(dest="service_cmd", required=True)
    p_service_install = sub_service.add_parser(
        "install",
        help="Register the runtime with the account's login/boot supervisor",
    )
    p_service_install.add_argument("application", help="Exact application identity")
    add_runtime_profile(p_service_install)
    p_service_install.add_argument(
        "--environment-file",
        type=Path,
        default=None,
        help="Absolute private KEY=VALUE file applied to the supervised runtime",
    )
    p_service_install.add_argument(
        "--starts-at",
        choices=("login", "boot"),
        default="login",
        help=(
            "Start the runtime when the account signs in (default), or at boot without a "
            "signed-in session (Windows; systemd with lingering on)"
        ),
    )
    p_service_install.add_argument(
        "--timeout",
        type=_finite_nonnegative_float,
        default=60.0,
        help="Seconds to stop the current runtime and wait for supervised readiness",
    )
    p_service_uninstall = sub_service.add_parser(
        "uninstall",
        help="Stop the runtime and remove its login/boot supervisor",
    )
    p_service_uninstall.add_argument("application", help="Exact application identity")
    add_runtime_profile(p_service_uninstall)
    p_service_uninstall.add_argument(
        "--timeout",
        type=_finite_nonnegative_float,
        default=30.0,
        help="Seconds to wait for the exact observed runtime to stop",
    )
    p_service_status = sub_service.add_parser(
        "status",
        help="Report the login/boot supervisor and runtime state",
    )
    p_service_status.add_argument("application", help="Exact application identity")
    add_runtime_profile(p_service_status)

    p_router = sub.add_parser("router", help="Router utilities")
    sub_r = p_router.add_subparsers(dest="router_cmd", required=True)
    p_router_build = sub_r.add_parser("build", help="Build a router cache JSON artifact")
    p_router_build.add_argument("--module", required=True)
    p_router_build.add_argument("--stack-factory", default="Stack")
    p_router_build.add_argument("--models", nargs="*")
    p_router_build.add_argument("--base-url", default="/api")
    p_router_build.add_argument("--out", default="router.cache.json")

    p_router_diff = sub_r.add_parser(
        "diff", help="Diff live router config against a cached artifact"
    )
    p_router_diff.add_argument("--module", required=True)
    p_router_diff.add_argument("--stack-factory", default="Stack")
    p_router_diff.add_argument("--models", nargs="*")
    p_router_diff.add_argument("--base-url", default="/api")
    p_router_diff.add_argument("--cache", required=True)

    p_openapi = sub.add_parser("openapi", help="OpenAPI utilities")
    sub_o = p_openapi.add_subparsers(dest="openapi_cmd", required=True)
    p_openapi_emit = sub_o.add_parser("emit", help="Emit OpenAPI JSON for provided module/models")
    p_openapi_emit.add_argument("--module", required=True)
    p_openapi_emit.add_argument("--stack-factory", default="Stack")
    p_openapi_emit.add_argument("--models", nargs="*")
    p_openapi_emit.add_argument("--base-url", default="/api")
    p_openapi_emit.add_argument("--out", default="openapi.json")
    p_openapi_emit.add_argument(
        "--strict-query",
        action="store_true",
        help="Reject extra query parameters (422)",
    )
    p_openapi_emit.add_argument(
        "--strict-body", action="store_true", help="Reject extra JSON body keys (422)"
    )

    p_stats = sub.add_parser("stats", help="Inspect Stackemic runtime statistics")
    sub_stats = p_stats.add_subparsers(dest="stats_cmd", required=True)
    sub_stats.add_parser("mapper", help="Show mapper counters")

    sub.add_parser("report", help="Display Stackemic runtime configuration summary")

    p_sync = sub.add_parser(
        "sync",
        help="Sync runtime artifacts from a Stackemic app instance",
    )
    p_sync.add_argument(
        "app_ref",
        help="Application path in format 'module:attribute'",
    )
    p_sync.add_argument("--mode", help="Runtime mode (e.g., dev, prod)")
    p_sync.add_argument("--project-root", help="Project root directory")
    p_sync.add_argument("--workspace-path", help="Workspace path")
    p_sync.add_argument("--database-path", help="Database path")
    p_sync.add_argument("--cache-dir", help="Cache directory")
    p_sync.add_argument("--service-home", help="Service home directory")
    p_sync.add_argument("--runtime-origin", help="Runtime origin URL")

    p_doctor = sub.add_parser(
        "doctor",
        help="Check Stackemic installation and configuration",
    )
    p_doctor.add_argument("--verbose", "-v", action="store_true", help="Show detailed output")
    p_doctor.add_argument(
        "--distributions",
        action="store_true",
        help="Inspect official Stackemic package version compatibility",
    )

    p_init = sub.add_parser(
        "init",
        help="Create and optionally install a new Stackemic project",
    )
    p_init.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Project directory (default: current directory)",
    )
    p_init.add_argument("--name", help="Project name (default: directory name)")
    p_init.add_argument(
        "--adapter",
        choices=("starlette", "fastapi"),
        help="Primary HTTP adapter (default: starlette)",
    )
    p_init.add_argument(
        "--layout",
        choices=("flat", "src"),
        default="flat",
        help="Project layout: flat root modules (default) or one package under src/ that holds "
        "app.py, cli.py, and mcp.py",
    )
    from .setup.catalog import ADAPTERS, PACKS, PLUGINS

    p_init.add_argument(
        "--packs",
        nargs="*",
        choices=tuple(pack.id for pack in PACKS),
        help="Packs of adapters and plugins for the project. Any of --packs, --adapters, and "
        "--plugins gives the project exactly their union; without them, --yes uses the "
        "recommended packs",
    )
    p_init.add_argument(
        "--adapters",
        nargs="*",
        choices=tuple(item.id for item in ADAPTERS),
        help="More adapters for the project, besides the primary --adapter",
    )
    p_init.add_argument(
        "--plugins",
        nargs="*",
        choices=tuple(item.id for item in PLUGINS),
        help="Plugins for the project; the plugins of the base stackemic package are always "
        "included",
    )
    p_init.add_argument(
        "--typescript",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Add the TypeScript client (@stackemic/typescript) to the project (default: no). "
        "Global tools such as the DevTools come from stackemic setup",
    )
    p_init.add_argument(
        "--package-manager",
        choices=("uv", "pip"),
        help="Dependency installer (default: uv when available, otherwise pip)",
    )
    p_init.add_argument(
        "--no-install",
        action="store_true",
        help="Create files without installing dependencies",
    )
    p_init.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned files and commands without changing the filesystem",
    )
    p_init.add_argument(
        "--yes",
        action="store_true",
        help="Use supplied or default choices without prompts",
    )
    p_init.add_argument(
        "--upgrade-typescript",
        action="store_true",
        help="Approve the update of an outdated TypeScript client dependency",
    )

    p_generate = sub.add_parser(
        "generate",
        help="Generate model scaffolds and boilerplate",
    )
    p_generate.add_argument(
        "name",
        help="Name of the model to generate (e.g., 'User', 'Article')",
    )
    p_generate.add_argument(
        "--output",
        "-o",
        help="Output file path (default: models/<name>.py)",
    )
    p_generate.add_argument(
        "--force", action="store_true", help="Replace a file that has other content"
    )
    p_generate.add_argument(
        "--tablename",
        help="Database table name (default: lowercase plural of name)",
    )
    p_generate.add_argument("--timestamps", action="store_true", help="Enable Timestamps")
    p_generate.add_argument("--soft-delete", action="store_true", help="Enable SoftDelete")
    p_generate.add_argument(
        "--fields",
        nargs="+",
        help="Field definitions in format name:type (e.g., 'email:str' 'age:int')",
    )

    p_mcp = sub.add_parser(
        "mcp",
        help="MCP client and transport helpers",
    )
    sub_mcp = p_mcp.add_subparsers(dest="mcp_cmd", required=True)

    p_mcp_serve = sub_mcp.add_parser(
        "serve",
        help="Run a generated MCP client over stdio",
    )
    p_mcp_serve.add_argument(
        "app_ref",
        help="Installed application name",
    )
    p_mcp_serve.add_argument(
        "--server",
        required=True,
        help="Generated MCP client name to serve",
    )
    p_mcp_serve.add_argument(
        "--transport",
        default="stdio",
        help="Transport to run (stdio only)",
    )
    _add_mcp_app_commands(sub_mcp)
    p_cli = sub.add_parser(
        "cli",
        help="Generated application CLI launcher",
    )
    sub_cli = p_cli.add_subparsers(dest="cli_cmd", required=True)

    p_cli_run = sub_cli.add_parser(
        "run",
        help="Run a generated CLI command through the app facade",
    )
    p_cli_run.add_argument(
        "app_ref",
        help="Installed application name",
    )
    p_cli_run.add_argument(
        "command_args",
        nargs=argparse.REMAINDER,
        help="Generated CLI command tokens and arguments after --",
    )

    p_cli_commands = sub_cli.add_parser(
        "commands",
        help="List generated CLI commands",
    )
    p_cli_commands.add_argument(
        "app_ref",
        help="Installed application name",
    )
    p_cli_commands.add_argument(
        "--json",
        action="store_true",
        help="Output JSON instead of text",
    )

    # Run command - starts the development server
    p_run = sub.add_parser(
        "run",
        help="Run the Stackemic application with uvicorn",
    )
    p_run.add_argument(
        "app",
        nargs="?",
        default="app:app",
        help="Application path in format 'module:attribute' (default: app:app)",
    )
    p_run.add_argument(
        "--host",
        "-H",
        default="127.0.0.1",
        help="Host to bind to (default: 127.0.0.1)",
    )
    p_run.add_argument(
        "--port",
        "-p",
        type=int,
        default=8000,
        help="Port to bind to (default: 8000)",
    )
    p_run.add_argument(
        "--reload",
        "-r",
        action="store_true",
        help="Enable auto-reload on code changes",
    )
    p_run.add_argument(
        "--processes",
        "-w",
        type=int,
        default=1,
        help="Number of complete server processes (default: 1)",
    )
    p_run.add_argument(
        "--log-level",
        default="info",
        choices=["debug", "info", "warning", "error", "critical"],
        help="Log level (default: info)",
    )

    p_trust = sub.add_parser(
        "trust", help="Manage workspaces whose code Stackemic tools may import or run"
    )
    sub_trust = p_trust.add_subparsers(dest="trust_cmd", required=True)
    for trust_name, trust_help in (
        ("add", "Trust a workspace"),
        ("remove", "Remove trust from a workspace"),
    ):
        p_trust_verb = sub_trust.add_parser(trust_name, help=trust_help)
        p_trust_verb.add_argument("path", help="Workspace directory")
    sub_trust.add_parser("list", help="List trusted workspaces")

    p_tool = sub.add_parser("tool", help="Manage installed apps and adapter-owned operations")
    p_tool.add_argument(
        "tool_command", help="plan, install, upgrade, uninstall, list, doctor, or adapter group"
    )
    p_tool.add_argument(
        "tool_args",
        nargs=argparse.REMAINDER,
        help="Project/app, or adapter command followed by project/app and arguments",
    )

    # Launch command - launches app surfaces (CLI, MCP, ASGI)
    p_launch = sub.add_parser(
        "launch",
        help="Launch an app surface (CLI, MCP, or ASGI)",
    )
    p_launch.add_argument(
        "app",
        help="Application name to resolve and launch",
    )
    launch_surfaces = p_launch.add_subparsers(dest="surface", required=True)

    p_launch_cli = launch_surfaces.add_parser(
        "cli",
        help="Launch the generated CLI surface",
    )
    p_launch_cli.add_argument(
        "command_args",
        nargs=argparse.REMAINDER,
        help="Arguments forwarded to the CLI surface",
    )

    p_launch_mcp = launch_surfaces.add_parser(
        "mcp",
        help="Launch the generated MCP surface",
    )
    p_launch_mcp.set_defaults(command_args=())
    p_launch_mcp.add_argument(
        "--server",
        default=None,
        help="Generated MCP server name (required when multiple are exposed)",
    )

    p_launch_asgi = launch_surfaces.add_parser(
        "asgi",
        help="Launch the primary ASGI surface",
    )
    p_launch_asgi.set_defaults(command_args=())
    p_launch_asgi.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host to bind the ASGI surface to (default: 127.0.0.1)",
    )
    p_launch_asgi.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port to bind the ASGI surface to (default: 8000)",
    )
    _add_setup_commands(sub)
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    return build_parser().parse_args(argv)
