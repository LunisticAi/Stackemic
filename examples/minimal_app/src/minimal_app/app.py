"""The application: one stack, one SQLite file, one HTTP adapter."""

from __future__ import annotations

from stackemic import Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite

from minimal_app.domains.items.stack import Item

api = Stackemic(
    "minimal-app",
    stacks=[Item],
    database=SQLite("minimal_app.db"),
    adapters=[StarletteAdapter()],
    prefix="/api",
    mode="dev",
    runtime_tools="dev",
)

app = api.app
