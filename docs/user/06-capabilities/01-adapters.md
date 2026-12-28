# Adapters

An adapter gives callers a way into your application: HTTP, MCP tools, terminal commands, or browser
tools. You write each endpoint once. Every adapter publishes the same endpoint, with the same
validation, policies and transaction.

## Publish one endpoint set four ways

```bash
uv add 'stackemic[starlette]' stackemic-fastmcp stackemic-swagger stackemic-cli
uv add --dev httpx  # test client
```

```python title="app.py"
from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.swagger import SwaggerAdapter
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column

class Task(Stack(BaseModel)):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)

    @POST
    def add(self, title: str):
        task = Task(title=title)
        Session.add(task)
        Session.flush()
        return {"id": task.id, "title": task.title}

    @GET
    def titles(self):
        return [task.title for task in Session.query(Task).order_by(Task.id)]

api = Stackemic(
    "tasks",
    stacks=[Task],
    database=SQLite("tasks.db"),
    adapters=[StarletteAdapter(), FastMCPAdapter(), SwaggerAdapter(), TyperAdapter()],
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
api.fastmcp.server("agents", endpoints=["Task.titles"], access="public")
app = api.app
```

```python title="cli.py"
from app import api

cli = api.typer.application()
```

`call.py` uses each interface in the same process, without a server:

```python title="call.py"
import asyncio

from app import api
from cli import cli
from typer.testing import CliRunner

from stackemic.tooling.testing.helpers import LifespanTestClient

print(list(api.outputs))

with LifespanTestClient(api.app) as client:
    print(client.post("/tasks/add", json={"title": "Ship"}).json())  # HTTP
    spec = client.get("/_stackemic/swagger/openapi.json").json()  # Swagger
    print(sorted(spec["paths"]))

async def agent():
    async with api.app.router.lifespan_context(api.app):
        async with api.mcp.client("agents") as client:  # MCP
            print([tool.name for tool in await client.list_tools()])
            result = await client.call_tool("task_titles", {})
            print(result.structured_content)

asyncio.run(agent())

print(CliRunner().invoke(cli, ["task", "titles"]).output)  # terminal
```

`python call.py` prints these lines between its log lines:

```text
['starlette', 'fastmcp', 'swagger', 'cli', 'clients']
{'id': 1, 'title': 'Ship'}
['/tasks/add', '/tasks/titles']
['task_titles']
{'result': ['Ship']}
[
  "Ship"
]
```

All three kinds of call reach the same Stacks:

```text
POST /tasks/add ──▶ starlette ─┐
tool task_titles ─▶ fastmcp ───┼──▶ your Stacks ──▶ database
task titles ──────▶ cli ───────┘

/_stackemic/swagger/ (swagger): a browser page that calls the HTTP routes
```

MCP got one tool because `endpoints=["Task.titles"]` selects it. HTTP got both routes.

## Pick an adapter

Import each class from `stackemic.adapters.<module>` and install its package with `uv add`.



| Output name | Class (module) | Package | Callers get |
| --- | --- | --- | --- |
| [Starlette](../08-adapters/01-starlette.md) | `StarletteAdapter` (`starlette`) | `stackemic-starlette` | HTTP and WebSocket. The default |
| [FastAPI](../08-adapters/02-fastapi.md) | `FastAPIAdapter` (`fastapi`) | `stackemic-fastapi` | HTTP, no WebSocket |
| [FastMCP](../08-adapters/03-fastmcp.md) | `FastMCPAdapter` (`fastmcp`) | `stackemic-fastmcp` | MCP tools for agents |
| [Typer](../08-adapters/04-typer.md) | `TyperAdapter` (`cli`) | `stackemic-cli` | Terminal commands |
| [Swagger](../08-adapters/05-swagger.md) | `SwaggerAdapter` (`swagger`) | `stackemic-swagger` | A browser page to try the HTTP routes |
| [WebMCP](../08-adapters/06-webmcp.md) | `WebMCPAdapter` (`webmcp`) | `stackemic-webmcp` | Browser tools for the endpoints you select |
| `clients` | Built in, always present | `stackemic` | [Generated JavaScript and TypeScript clients](10-generated-clients.md) |



`adapters=[...]` also accepts the installed names, such as `adapters=["fastapi"]`.

## Set the primary output

`api.app` is the web application that `uvicorn` runs. Starlette or FastAPI builds it, and a list
takes only one of the two. Change the `adapters=` line of
`app.py`:



| You pass | `list(api.outputs)` |
| --- | --- |
| Nothing | `['starlette', 'clients']` |
| `[FastAPIAdapter()]` | `['fastapi', 'clients']` |
| `[FastMCPAdapter()]` | `['runtime', 'fastmcp', 'clients']` |



`runtime` is a small internal host that Stackemic adds when the list has neither. It runs
startup and MCP mounts, but `GET /tasks/titles` answers `404`. Add `StarletteAdapter()` to keep the
HTTP routes; the exact rules are in [Adapter output contracts](../10-reference/14-adapter-outputs.md).

Plain `uv add stackemic` installs no HTTP adapter. Run `uv add 'stackemic[starlette]'` for the
default.

## Plug in storage and peer transport

These packages are also under `stackemic.adapters`, but they publish no endpoints. They do not go in
`adapters=` and do not appear in `api.outputs`.



| You need | Pass | Package |
| --- | --- | --- |
| [LanceDB](../08-adapters/07-lancedb.md) | `Stackemic(..., vectors=LanceDB(...))` | `stackemic-lancedb` |
| [SQLite vectors](../08-adapters/09-sqlite-vectors.md) | `Stackemic(..., vectors=SQLiteVectors(...))` | `stackemic-sqlite-vectors` |
| [iroh](../08-adapters/08-iroh.md) peer transport | `Network(transport=Iroh())` | `stackemic-iroh` |



## Fix a refused adapter list



| You see | Why | Do this |
| --- | --- | --- |
| `No default ASGI adapter is installed. ...` | You omitted `adapters` without Starlette | Install `stackemic[starlette]` |
| `Only one ASGI adapter is supported; ...` | Starlette and FastAPI in one list | Keep one |
| `Stackemic(..., adapters=[]) must not be empty; ...` | An empty list | Omit `adapters` |
| `Duplicate adapter name '...' in Stackemic(..., adapters=[...]).` | One adapter twice | Keep one |
| `Vector backends are not transport adapters; ...` | A vector backend in `adapters=` | Pass it as `vectors=` |



## Next steps

- [Publish endpoints through adapters](../03-guides/02-publish-endpoints.md): export the CLI and MCP servers of an installed app.
- [Endpoint projections](../10-reference/13-endpoint-projections.md): rename and select endpoints per interface.

To add behavior instead of callers, see [Plugins](00-plugins.md).
