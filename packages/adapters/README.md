# Stackemic adapter packages

Adapter packages translate one core `ConfigGraph` into a transport or another
runtime surface. Core owns route discovery, payload coercion, `Session`
binding, policies, endpoint execution, transactions, streaming, and error
mapping. An adapter owns only transport input/output and its framework
registration.

## Current packages

| Distribution | Public import | Entry point or profile | Activation |
|---|---|---|---|
| `stackemic-starlette` | `stackemic.adapters.starlette` | `stackemic.adapters:starlette`; default ASGI entry point | Omit `adapters` or pass `StarletteAdapter()` |
| `stackemic-fastapi` | `stackemic.adapters.fastapi` | `stackemic.adapters:fastapi` | Pass `FastAPIAdapter()` |
| `stackemic-fastmcp` | `stackemic.adapters.fastmcp` | `stackemic.adapters:fastmcp` | Pass `FastMCPAdapter()` and bind `app.fastmcp.server(...)` |
| `stackemic-cli` | `stackemic.adapters.cli` | `stackemic.adapters:cli` | Pass `TyperAdapter()` and bind `app.typer.application(...)` |
| `stackemic-swagger` | `stackemic.adapters.swagger` | `stackemic.adapters:swagger` | Pass `SwaggerAdapter()` with an ASGI adapter |
| `stackemic-lancedb` | `stackemic.adapters.lancedb` | `vector-provider` profile | Pass `LanceDB(...)` as `vectors=` |
| `stackemic-sqlite-vectors` | `stackemic.adapters.sqlite_vectors` | `vector-provider` profile | Pass `SQLiteVectors(...)` as `vectors=` |
| `stackemic-iroh` | `stackemic.adapters.iroh` | `peer-transport` profile | Pass `Iroh(...)` as `Network(transport=...)` |
| `stackemic-webmcp` | `stackemic.adapters.webmcp` | `client-adapter` profile, artifact version 3 | Pass `WebMCPAdapter()` and define `api.webmcp.surface(...)`; install `@lunisticai/stackemic-webmcp` for the browser |

Install only packages used by an application. Installed packages are not
activated until the application configuration selects them.

```bash
python -m pip install stackemic stackemic-starlette
python -m pip install stackemic-fastapi stackemic-fastmcp stackemic-cli stackemic-swagger
python -m pip install stackemic-lancedb stackemic-sqlite-vectors stackemic-iroh stackemic-webmcp
```

## Application activation

Omit `adapters` for the installed default Starlette output:

```python
from stackemic import BaseModel, Stack, Stackemic
from stackemic.databases import SQLite


class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str


api = Stackemic(
    "users-api",
    stacks=[User],
    database=SQLite("users.db"),
    mode="dev",
)
```

Select a primary transport and optional secondary outputs explicitly:

```python
from stackemic.adapters.fastapi import FastAPIAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.swagger import SwaggerAdapter


api = Stackemic(
    "users-api",
    stacks=[User],
    database=SQLite("users.db"),
    adapters=[FastAPIAdapter(), FastMCPAdapter(), SwaggerAdapter()],
    mode="dev",
)
api.fastmcp.server("public", endpoints={"User.list": {}}, access="public")
```

FastAPI-only activation is also explicit:

```python
api = Stackemic("users-api", adapters=[FastAPIAdapter()])
```

The configured list has exactly one primary ASGI adapter. A FastMCP-only list falls back to core's internal ASGI host for lifecycle and mounts when no primary HTTP adapter is selected. `FastMCPAdapter` is a server output; it does not create a second primary ASGI app.

Other public surfaces use their owning package:

```python
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.lancedb import LanceDB
from stackemic.adapters.webmcp import WebMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter


cli_api = Stackemic(
    "users-cli",
    stacks=[User],
    database=SQLite("users.db"),
    adapters=[TyperAdapter()],
)
cli_api.typer.application("default", endpoints={"User.list": {}})

vector_api = Stackemic("documents", vectors=LanceDB())
browser_api = Stackemic(
    "users-browser",
    stacks=[User],
    database=SQLite("users.db"),
    adapters=[StarletteAdapter(), WebMCPAdapter()],
)
# Define in webmcp.py, and export this surface for installed applications.
browser = browser_api.webmcp.surface("public", endpoints=["User.list"])
```

WebMCP is a client adapter, not a server transport. Python selects the
backend-resolved allowlist. The matching browser plugin is explicit:

```bash
npm add @lunisticai/stackemic @lunisticai/stackemic-webmcp
```

```ts
import { webmcp } from "@lunisticai/stackemic-webmcp";
import { stackemic } from "@lunisticai/stackemic/vite";

stackemic({
  projectKey: "users-browser",
  plugins: [webmcp({ surface: "public" })],
});
```

TanStack Query is independent of adapter ownership:

```bash
npm add @lunisticai/stackemic @lunisticai/stackemic-tanstack @tanstack/react-query
```

```ts
import { StackemicTanstack } from "@lunisticai/stackemic-tanstack";
import { stackemic } from "@lunisticai/stackemic/vite";

stackemic({ projectKey: "users-api", plugins: [StackemicTanstack] });
```

## Adapter SDK contract

Transport packages subclass the core SDK `Adapter` and return one
`AdapterBuildResult` from `build(ctx)`:

```python
from stackemic.adapters.sdk import Adapter, AdapterBuildResult, AdapterContext


class ExampleAdapter(Adapter):
    name = "example"
    output_kind = "asgi"

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        return AdapterBuildResult(
            target=build_framework_target(ctx),
            projection=build_projection(ctx),
        )
```

`AdapterBuildResult` can declare `mounts`, authenticated `runtime_mounts`,
`runtime_exports`, serializable `metadata`, `surfaces`, and an immutable
`AdapterProjection`. Core stores these values in `AdapterOutput` and exposes
runtime exports by name after all outputs are built.

`AdapterContext` is frozen. It includes the canonical routes and config, the
shared executor, runtime bindings, internal-surface service, runtime tools,
project identity, adapter extensions, lifespan, optional WebSocket executor,
and vector metadata. Adapters must not mutate it.

HTTP adapters convert framework requests to `HTTPTransportInput`, call
`build_http_execution_request(...)`, invoke `ctx.executor.execute(...)`, and
convert `ExecutionResult` or `ExecutionStream` to framework responses. They do
not open database sessions, call endpoint handlers, or run policies.

The shared `build_http_projection(...)` helper creates route exposures and
DevTools cards. Adapter-specific projection modules may add transport details,
but route identity and selector behavior come from SDK route helpers.

## Canonical package grammar

Each transport distribution follows one package grammar:

```text
<distribution>/
  pyproject.toml
  src/
    __init__.py
    adapter.py
    projection.py or projection/__init__.py
    runtime.py or runtime/__init__.py
    py.typed
```

Transport manifests map one fully qualified package name to `src/` and declare
one `stackemic.adapters` entry point targeting `<namespace>.adapter:<AdapterClass>`.
Starlette additionally declares the single default-adapter entry point. Adapter
runtime role directories may own framework registration and transport services;
generic route metadata stays in `projection.py` or the `projection/` package.

Linked Python plugins live below the adapter owner in `plugins/`. A linked
client package is declared by its owner manifest and imports only public base
client or SDK entry points. WebMCP publishes a `client` adapter output, owns
Python projection and validation, and links `client/typescript` to
`@lunisticai/stackemic-webmcp`. LanceDB uses the `vector-provider`
profile and is never an HTTP or server entry point.

Adapter package roots export only approved user-facing classes and configuration
types. They do not export implementation helpers or names beginning with
`build_`, `register_`, `map_`, `render_`, or `invoke_`. Core `stackemic.adapters`
imports no optional framework.

## Resolution and ownership

- `adapters=None` resolves the installed default adapter entry point.
- An explicit list resolves exactly the requested adapters and rejects an empty
  list.
- One explicit primary ASGI adapter is required when a route-serving HTTP app
  is desired.
- Server-only or mount-only lists use core's internal ASGI host for lifecycle
  and mounts. That host does not publish model HTTP routes.
- Every output receives one `AdapterContext`; runtime topology stores the
  projection produced by that output.
- Core and adapter packages share the same runtime execution and error
  contracts. No second execution path is allowed in an adapter.

See `packages/stackemic/src/stackemic/adapters/sdk/README.md` for the complete
SDK records and `docs/user/10-reference/14-adapter-outputs.md` for runtime composition
details.
