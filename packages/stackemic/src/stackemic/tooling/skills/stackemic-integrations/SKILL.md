---
name: stackemic-integrations
description: Publish one Stackemic route graph through HTTP, MCP, CLI, Swagger, generated clients, or runtime tools without creating a second runtime.
---

<!-- docsdoc:managed-skill -->

<!-- docsdoc:skill-dependencies {"references":["stackemic-cli","stackemic-extension-authoring","stackemic-mcp"],"skill":"stackemic-integrations","version":1} -->

# Stackemic Integrations

## Overview

Publish one application over HTTP, MCP, a CLI, OpenAPI, or a generated client. An
adapter publishes the endpoints that `app.py` already declares. A plugin adds behavior instead.

```text
                        ┌─▶ app.py      HTTP, OpenAPI
app.py: api (one graph) ├─▶ mcp.py      MCP tools
                        ├─▶ cli.py      terminal commands
                        └─▶ clients.py  frontend code
```

## Workflow

Create a project with the adapters. `init` writes `pyproject.toml` with the launchers and entry
points, plus `app.py`, `cli.py`, `mcp.py`, and Alembic files:

```bash
uvx --from stackemic stackemic init integration-demo \
  --adapters cli fastmcp swagger --package-manager uv --yes
cd integration-demo
```

`init` installs the packages. Replace `app.py`, `mcp.py`, and `cli.py`.

```python title="app.py"
from stackemic import BaseModel, POST, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.swagger import SwaggerAdapter
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column


class User(Stack(BaseModel)):
    """Manage saved users."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, doc="Display name.")

    @POST
    def create(self, name):
        """Create one user."""
        user = User(name=name)
        Session.add(user)
        Session.commit()
        return user

    def get(self):
        """List users."""
        return Session.query(User).order_by(User.id).all()


api = Stackemic(
    "integration-demo",
    stacks=[User],
    database=SQLite("integration-demo.db"),
    adapters=[StarletteAdapter(), TyperAdapter(), FastMCPAdapter(), SwaggerAdapter()],
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
```

`mcp.py` renames the create tool for agents:

```python title="mcp.py"
from app import api

mcp = api.fastmcp.server(
    endpoints=[
        "User.get",
        {"User.create": {"name": "user.add"}},
    ],
)
```

Each tool keeps the access rule of its route.

`cli.py` adds a short `-n` flag:

```python title="cli.py"
from app import api

cli = api.typer.application(
    endpoints=[
        "User.*",
        {"User.create": {"arguments": {"name": {"flags": ["--name", "-n"]}}}},
    ],
)
```

## Checks

1. In `app.py`, set `adapters=[...]`: one primary (`StarletteAdapter()`, the default, or
   `FastAPIAdapter()`), then `FastMCPAdapter()`, `TyperAdapter()`, `SwaggerAdapter()` as needed.
2. Export `app = api.app`. Do not build a second application.
3. In `mcp.py` and `cli.py`, import `api` from `app` and export one native object each.
4. For a frontend subset, add `clients.py` with `api.clients.client(...)`; it needs no adapter.
   Then use Vite's `stackemic` module, or `stackemic-client sync --emit-module esm|cjs`.
5. Register each export module under `[project.entry-points."stackemic.adapter-applications"]`
   in `pyproject.toml`, then run `uv sync`. `stackemic init` writes the CLI and MCP entries.

| File (in the application root) | Exports |
| --- | --- |
| `app.py` | `api`, and `app = api.app` |
| `mcp.py` | `mcp = api.fastmcp.server(...)` |
| `cli.py` | `cli = api.typer.application(...)` |
| `clients.py` (you write it) | `browser = api.clients.client(...)` |
| `workers.py` (you write it, experimental) | Nothing; it calls `api.workers.pool(...)` |

```mermaid
flowchart LR
    A["app.py: api"] --> M["mcp.py: MCP servers"]
    A --> C["cli.py: terminal commands"]
    A --> L["clients.py: generated clients"]
    A --> W["workers.py: worker processes"]
```

`mcp.py`, `cli.py`, and `clients.py` decide who can call an endpoint. `workers.py` decides only
which endpoints run in separate worker processes: see
[Worker pools](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/06-capabilities/23-worker-pools.md).

The root is the project folder (flat layout) or `src/<package>/`. See
[Adapter output contracts](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/10-reference/14-adapter-outputs.md) for layouts and entry-point names.

### Choose a caller surface

| Caller | Surface | Where it is | Adapter page |
| --- | --- | --- | --- |
| Browser, service, script | HTTP (one primary adapter) | `api.app` | [Starlette](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/08-adapters/01-starlette.md) or [FastAPI](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/08-adapters/02-fastapi.md) |
| AI application | MCP servers | `api.outputs["fastmcp"]` | [FastMCP](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/08-adapters/03-fastmcp.md) |
| Terminal | CLI (`TyperAdapter`) | `api.outputs["cli"]` | [Typer](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/08-adapters/04-typer.md) |
| Developer with an OpenAPI tool | OpenAPI document (`SwaggerAdapter`) | `api.outputs["swagger"]` | [Swagger](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/08-adapters/05-swagger.md) |
| Agent in the browser | WebMCP (needs HTTP routes) | `api.webmcp.surface(...)`, with `WebMCPAdapter()` | [WebMCP](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/08-adapters/06-webmcp.md) |
| Frontend code | Generated client | `api.clients.client(...)` | [Generated JavaScript and TypeScript clients](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/06-capabilities/10-generated-clients.md) |
| Python code | In process or over HTTP | `api.stack(User)`, `over_http` | [Python Client](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/06-capabilities/12-python-client.md) |

An MCP-only application (`adapters=[FastMCPAdapter()]`) has no model HTTP routes. For health and
DevTools endpoints, see [Runtime Tools and DevTools](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/09-operate/09-runtime-tools.md). For calls between nodes,
see [Node Network](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/06-capabilities/15-node-network.md).

### Select endpoints

`api.fastmcp.server(...)` and `api.typer.application(...)` take `endpoints`:

| `endpoints` | Publishes |
| --- | --- |
| omitted | Every managed endpoint |
| `[]` | Nothing |
| `"User.get"`, `"User.*"`, `"*"` | That endpoint, one Stack, everything, with names and schema from the graph |
| `{"User.create": {"name": "user.add"}}` | One endpoint, with only these fields changed on this surface |

A `common` dictionary can feed both builders. See
[Endpoint projections](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/10-reference/13-endpoint-projections.md) for every field,
[stackemic-cli](../stackemic-cli/SKILL.md) for CLI options, and [stackemic-mcp](../stackemic-mcp/SKILL.md) for MCP options.

### How integrations fail



| You see | Do this |
| --- | --- |
| `Only one ASGI adapter is supported; ...` | Keep one of Starlette or FastAPI |
| `Unknown cli endpoint selector 'User.nope' in surface ...` | Use a declared `Stack.method` |
| `Duplicate cli endpoint selector 'User.get' in surface ...` | List each endpoint once |
| `... cannot select WebSocket route ...` | Publish WebSocket routes over HTTP only |
| `...; DownloadFile responses are served over HTTP only.` | Publish file downloads over HTTP only |
| `WebMCP browser tools require an HTTP adapter with model routes.` | Add an HTTP adapter |



Before you publish, check:

- Each export module imports `api` from `app.py`, exports a native object, and has an entry point.
- No handwritten route or tool registries, and no `createStackemicClient(artifacts)` in application code.
- `auth=True` is used only with a configured auth capability.
- A WebMCP allowlist cannot widen what the server allows.
- MCP calls with missing auth or an unknown tool fail.
- Request state for MCP stays under `self.plugins.mcp`.

## Examples

Call it over HTTP. Run the server in one terminal and `curl` in another:

```bash
uv run stackemic run app:app --reload
curl --fail --json '{"name":"Ada"}' http://127.0.0.1:8000/users/create
```

```json
{"id":1,"name":"Ada","created_at":"2026-12-23T15:16:45.357342","updated_at":"2026-12-23T15:16:45.357349"}
```

The route is `POST /users/create` because there is no `prefix`. The OpenAPI document is at
`/_stackemic/swagger/openapi.json`. The Swagger dashboard page is blank.

Call the same endpoints over MCP:

```bash
uv run fastmcp list mcp.py
uv run fastmcp call mcp.py user_add name=Linus
```

```text
Tools (2)

  user_get()
    List users.

  user_add(name: str)
    Create one user.

{
  "id": 2,
  "name": "Linus",
  "created_at": "2026-12-23T15:17:07.436414",
  "updated_at": "2026-12-23T15:17:07.436421"
}
```

And from the terminal:

```bash
uv run integration-demo user create -n Grace
```

```json
{
  "id": 3,
  "name": "Grace",
  "created_at": "2026-12-23T15:15:49.130150",
  "updated_at": "2026-12-23T15:15:49.130158"
}
```

Use the installed launcher, not `python -m cli`: the Stackemic loader runs `cli.py` and `mcp.py`.
`bootstrap` builds tables for development; before you keep data, see
[Schema Lifecycle](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/09-operate/05-schema-lifecycle.md).

## Body

See [Use developer tools](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/06-capabilities/13-developer-tools.md) for editor setup. To write a new adapter,
use [stackemic-extension-authoring](../stackemic-extension-authoring/SKILL.md).
