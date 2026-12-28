"""FastMCP adapter commands for an installed application."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from stackemic.adapters.sdk import APPLICATION_CONTEXT_ENVIRONMENT_KEYS
from stackemic.tooling import agents
from stackemic.tooling.toolbox import mcp_credentials, runtime_profiles
from stackemic.tooling.toolbox.install import InstallContext, _tool_paths
from stackemic.tooling.toolbox.management import _state

from .launcher import relay_executable

SCRIPT_TARGET = "stackemic.adapters.fastmcp.launcher:main"


def install(project: Path, *, context: InstallContext, server: str | None = None) -> int:
    """Install or verify the declared MCP server in one uv tool."""
    context.install(project, interface="mcp", surface=server, script_target=SCRIPT_TARGET)
    return 0


def _runtime(app: str, context: InstallContext) -> Any:
    return context.runtime(app, "mcp")


def _names(app: str, context: InstallContext) -> tuple[str, ...]:
    owner = context.require(app, "mcp")
    return tuple(owner.mcp.names())


def _server(app: str, server: str, context: InstallContext) -> None:
    if server not in _names(app, context):
        raise LookupError(f"Installed app '{app}' has no MCP server '{server}'.")


def _installed_auth(app: str, server: str, context: InstallContext) -> str:
    """Return the installed authentication contract of one server, without a runtime."""
    owner = context.require(app, "mcp")
    client = owner.mcp.generated_clients().get(server)
    if client is None:
        raise LookupError(f"Installed app '{app}' has no MCP server '{server}'.")
    return str(client.installed_auth)


def _executable(app: str) -> Path:
    from importlib.metadata import distribution

    record = _state(app)
    scripts = [
        entry.name
        for entry in distribution(record["distribution"]).entry_points
        if entry.group == "console_scripts" and entry.value == SCRIPT_TARGET
    ]
    if len(scripts) != 1:
        raise LookupError("Installed MCP executable is missing or ambiguous.")
    tool_dir, bin_dir = _tool_paths()
    executable = bin_dir / (scripts[0] + (".exe" if os.name == "nt" else ""))
    own = (
        tool_dir
        / record["distribution"]
        / ("Scripts" if os.name == "nt" else "bin")
        / executable.name
    )
    if (
        not executable.is_file()
        or not own.is_file()
        or (executable.resolve() != own.resolve() and executable.read_bytes() != own.read_bytes())
    ):
        raise LookupError("Installed MCP executable is missing or belongs to another tool.")
    return executable


def servers(app: str, *, context: InstallContext) -> int:
    """List registered MCP servers in the installed application."""
    for name in _names(app, context):
        print(name)
    return 0


def _catalog(entries: list[Any]) -> list[dict[str, object]]:
    return [entry.model_dump(mode="json", exclude_none=True) for entry in entries]


def _private_runtime_http_client(
    headers: dict[str, str] | None = None,
    timeout: Any = None,
    auth: Any = None,
    **_transport_options: Any,
) -> Any:
    """Build the HTTP client for the private runtime endpoint: no redirects or proxies."""
    import httpx2

    if timeout is None:
        # Match MCP's recommended defaults. httpx otherwise applies a 5-second
        # read timeout, which aborts valid long-running installed tool calls.
        timeout = httpx2.Timeout(30.0, read=300.0)
    client_options: dict[str, Any] = {"timeout": timeout}
    if headers is not None:
        client_options["headers"] = headers
    if auth is not None:
        client_options["auth"] = auth
    return httpx2.AsyncClient(**client_options, follow_redirects=False, trust_env=False)


async def _inspect_runtime(runtime: Any, server: str) -> dict[str, object]:
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    target = runtime.mcp_runtime_targets()[server]
    transport = StreamableHttpTransport(
        target.url, headers=dict(target.headers), httpx_client_factory=_private_runtime_http_client
    )
    async with Client(transport) as client:
        tools = await client.list_tools()
        resources = await client.list_resources()
        prompts = await client.list_prompts()
    return {
        "server": server,
        "tools": _catalog(tools),
        "resources": _catalog(resources),
        "prompts": _catalog(prompts),
    }


def inspect(app: str, server: str, *, context: InstallContext) -> int:
    """List MCP tools, resources and prompts for one named server."""
    _server(app, server, context)
    print(
        json.dumps(
            asyncio.run(_inspect_runtime(_runtime(app, context), server)), indent=2, sort_keys=True
        )
    )
    return 0


def serve(app: str, server: str, *, context: InstallContext) -> int:
    """Serve one named MCP server over stdio."""
    _server(app, server, context)
    from stackemic.adapters.fastmcp.launcher import main

    return int(main(["--app", app, "--server", server]))


def _environment_values(app: str) -> str | None:
    path = runtime_profiles.environment_path(app)
    return None if path is None else str(path)


def entries(
    app: str,
    *,
    context: InstallContext,
    profile: str | None = None,
    environment_file: Path | None = None,
    ignore_environment: bool = False,
) -> int:
    """Print every MCP server of one application as JSON. Writes nothing and starts nothing.

    ``stackemic mcp`` runs in the outer CLI and reads this: the environment of the app knows
    the executables, the authentication contracts, and the paths; the outer CLI writes the
    coding agents.
    """
    development = runtime_profiles.is_checkout(app)
    with runtime_profiles.supervised_profile(app, profile) as profile_environment:
        # Standard output carries only the JSON: the application may print while it loads.
        with contextlib.redirect_stdout(sys.stderr):
            if not ignore_environment:
                runtime_profiles.apply_environment(app, environment_file)
            owner = context.require(app, "mcp")
        command = str(relay_executable() if development else _executable(app))
        folder = runtime_profiles.runtime_name(app)
        owner_name = agents.owner_for(app, development=development)
        found = []
        for name, client in owner.mcp.generated_clients().items():
            auth = str(client.installed_auth)
            path = None
            environment = dict(profile_environment)
            if auth == "application-context":
                path = mcp_credentials.credential_file(owner_name, folder, name)
                environment[APPLICATION_CONTEXT_ENVIRONMENT_KEYS[0]] = str(path)
            http = client.transports.get("streamable-http")
            expires = None if path is None else mcp_credentials.expires_at(path)
            found.append(
                {
                    "server": name,
                    "auth": auth,
                    "command": command,
                    "args": ["--app", app, "--server", name],
                    "env": environment,
                    "http_path": None if http is None else http.path,
                    "credential_file": None if path is None else str(path),
                    "credential_ready": path is None or mcp_credentials.is_ready(path),
                    "credential_expires": None if expires is None else expires.isoformat(),
                    "credential_days": (
                        None if path is None else runtime_profiles.credential_days(owner, name)
                    ),
                }
            )
        payload = {
            "app": app,
            "development": development,
            "environment_file": _environment_values(app),
            "login_service": runtime_profiles.has_login_service(app),
            "running": runtime_profiles.is_running(app),
            "servers": found,
        }
    print(json.dumps(payload, indent=2))
    return 0


def environment(
    app: str,
    *,
    context: InstallContext,
    file: Path | None = None,
    remove: bool = False,
    profile: str | None = None,
) -> int:
    """Store or remove the path of the environment file that each start of the app reads."""
    if (file is None) != remove:
        raise ValueError("Give either --file PATH or --remove.")
    with runtime_profiles.supervised_profile(app, profile):
        runtime_profiles.store_environment(app, file)
        print(json.dumps({"environment_file": _environment_values(app)}))
    return 0


def credential(
    app: str,
    server: str,
    *,
    context: InstallContext,
    user: str | None = None,
    profile: str | None = None,
) -> int:
    """Create the private credential file of one server. The credential is never printed."""
    with runtime_profiles.supervised_profile(app, profile):
        development = runtime_profiles.is_checkout(app)
        with contextlib.redirect_stdout(sys.stderr):
            runtime_profiles.apply_environment(app)
            auth = _installed_auth(app, server, context)
            if auth != "application-context":
                raise ValueError(
                    f"MCP server '{server}' of app '{app}' uses '{auth}' authentication and "
                    "needs no credential."
                )
            runtime = _runtime(app, context)
        try:
            headers = runtime.issue_mcp_credential(server, user)
        except RuntimeError as exc:
            if message := runtime_profiles.credential_conflict(exc):
                raise ValueError(message) from exc
            raise
        path = mcp_credentials.credential_file(
            agents.owner_for(app, development=development),
            runtime_profiles.runtime_name(app),
            server,
        )
        mcp_credentials.write_credential(path, headers)
    print(json.dumps({"server": server, "credential_file": str(path)}))
    return 0


COMMANDS = {
    "install": install,
    "servers": servers,
    "inspect": inspect,
    "serve": serve,
    "entries": entries,
    "environment": environment,
    "credential": credential,
}
