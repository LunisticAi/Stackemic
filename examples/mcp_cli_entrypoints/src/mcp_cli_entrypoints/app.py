"""The application that the CLI and MCP modules import."""

from __future__ import annotations

from stackemic import Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite

from mcp_cli_entrypoints.domains.users.stack import User

api = Stackemic(
    "mcp-cli-entrypoints",
    stacks=[User],
    database=SQLite("mcp_cli_entrypoints.db"),
    adapters=[StarletteAdapter(), TyperAdapter(), FastMCPAdapter()],
    prefix="/api",
    mode="dev",
    # Local demonstration without user accounts.
    policy_defaults={"auth": {"enabled": False, "required": False}},
)

app = api.app
