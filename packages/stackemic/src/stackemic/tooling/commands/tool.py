"""Outer tool CLI: optional providers and app source stay in isolated interpreters."""

from __future__ import annotations

import sys
from argparse import Namespace
from pathlib import Path

from stackemic.tooling import agents, app_mcp
from stackemic.tooling.toolbox import management, mcp_credentials
from stackemic.tooling.toolbox.bootstrap import bootstrap_project_command

_SHARED_WITH_TARGET = {"plan", "install", "upgrade", "uninstall", "doctor"}


def _take_extras(tokens: list[str]) -> tuple[list[str], tuple[str, ...]]:
    """Split ``--extra NAME`` out of ``tokens``."""

    remaining: list[str] = []
    extras: list[str] = []
    values = iter(tokens)
    for token in values:
        if token == "--extra":
            value = next(values, "")
            if not value or value.startswith("-"):
                raise ValueError("--extra requires a name.")
            extras.append(value)
        elif token.startswith("--extra="):
            extras.append(token.removeprefix("--extra="))
        else:
            remaining.append(token)
    return remaining, tuple(extras)


def _mcp_apps() -> tuple[str, ...]:
    """The installed apps with MCP servers; none when they cannot be listed."""
    try:
        return management.installed_applications("mcp")
    except (OSError, RuntimeError):
        return ()


def _hint_mcp_setup(app: str) -> None:
    print(f"Give its MCP servers to your agents: stackemic mcp setup {app}")


def _install(project: Path, extras: tuple[str, ...]) -> int:
    before = set(_mcp_apps())
    code = management.install(project, extras=extras)
    if code == 0:
        for app in sorted(set(_mcp_apps()) - before):
            _hint_mcp_setup(app)
    return code


def _upgrade(app: str) -> int:
    code = management.upgrade(app)
    owner = agents.owner_for(app, development=False)
    if code == 0 and app in _mcp_apps():
        try:
            if agents.owned_hosts(owner):
                _hint_mcp_setup(app)
        except (agents.AgentsUnavailable, agents.AgentConfigError):
            pass  # Without setmyvibe no agent has entries of this app.
    return code


def _uninstall(app: str) -> int:
    """Uninstall the app, then remove its entries and credentials: a removed app leaves
    nothing in the agents."""
    code = management.uninstall(app)
    if code:
        return code
    target = app_mcp.Target(app, None)
    notes = app_mcp.removal_notes(target)
    try:
        result = app_mcp.apply_removal(target)
    except agents.AgentsUnavailable as exc:
        print(f"Note: the coding agents were not changed. {exc}")
        mcp_credentials.remove_credentials(agents.owner_for(app, development=False))
        return 0
    if result.error:
        print(f"Error: {result.error}", file=sys.stderr)
        return 1
    for note in notes:
        print(note)
    return 0


def handle_tool(args: Namespace) -> int:
    verb = args.tool_command
    tokens = list(args.tool_args)
    extras: tuple[str, ...] = ()
    try:
        if verb in {"plan", "install"} or tokens[:1] == ["install"]:
            tokens, extras = _take_extras(tokens)
        if verb in _SHARED_WITH_TARGET:
            if len(tokens) != 1 or not tokens[0] or tokens[0].startswith("-"):
                raise ValueError(f"tool {verb} requires exactly one project or app name.")
            if verb == "plan":
                return management.plan(Path(tokens[0]), extras=extras)
            if verb == "install":
                return _install(Path(tokens[0]), extras)
            if verb == "upgrade":
                return _upgrade(tokens[0])
            if verb == "uninstall":
                return _uninstall(tokens[0])
            return management.doctor(tokens[0])
        if verb == "list":
            if tokens:
                raise ValueError("tool list takes no arguments.")
            return management.list_installed()
        if verb == "core":
            raise ValueError("'core' is not a public adapter tool group.")
        if (
            len(tokens) < 2
            or not tokens[0]
            or not tokens[1]
            or any(token.startswith("-") for token in tokens[:2])
        ):
            raise ValueError("Adapter tool requires a command and a project or installed app.")
        operation, target, *forwarded = tokens
        if operation == "install":
            return bootstrap_project_command(
                Path(target), (verb, operation, *forwarded), extras=extras
            )
        if verb == "cli" and operation == "run":
            if forwarded[:1] == ["--"]:
                forwarded.pop(0)
            forwarded.insert(0, "--")
        return management.run_installed(target, verb, operation, forwarded)
    except (ValueError, LookupError, RuntimeError, OSError) as exc:
        print(f"Tool error: {exc}", file=sys.stderr)
        return 1
