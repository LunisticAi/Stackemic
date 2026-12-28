"""The tracker application that every surface shares."""

from __future__ import annotations

from stackemic import Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite

from tracker.domains.tasks.stack import Tracker
from tracker.plugins import TaskTools
from tracker.reporting import reporting

api = Stackemic(
    "tracker",
    stacks=[Tracker],
    orbits=[reporting],
    plugins=[TaskTools()],
    database=SQLite("tracker.db"),
    adapters=[StarletteAdapter(), FastMCPAdapter(), TyperAdapter()],
    prefix="/api",
    mode="dev",
    # Local demonstration without user accounts.
    policy_defaults={"auth": {"enabled": False, "required": False}},
)

app = api.app
