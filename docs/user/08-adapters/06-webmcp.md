# WebMCP

`WebMCPAdapter` turns selected endpoints into tools that an AI agent in the browser can call. You choose
the tools in Python. Each tool call is an HTTP request to your application.

## Purpose and ownership

```text
webmcp.py ─▶ client artifact ─▶ @lunisticai/stackemic-webmcp ─▶ document.modelContext
                                                             │ agent calls
                                                             ▼
                                                   HTTP routes of app.py
```

`stackemic-webmcp` publishes the list of tools in the client artifact, a JSON file that describes your
endpoints. The npm package `@lunisticai/stackemic-webmcp` registers them in
the browser.

## Install

In the Python project, then in the frontend project:

```bash
uv add 'stackemic[starlette]' stackemic-webmcp
npm add @lunisticai/stackemic-webmcp @lunisticai/stackemic
```

## Configure

Add `WebMCPAdapter()` beside an HTTP adapter:

```python title="app.py"
from stackemic import BaseModel, GET, POST, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.webmcp import WebMCPAdapter
from stackemic.databases import SQLite

class Product(Stack(BaseModel)):
    @GET
    async def list(self):
        """List the products."""
        return [{"name": "Lamp"}]

    @POST
    async def create(self, name: str):
        """Create a product."""
        return {"name": name}

api = Stackemic(
    "webmcp-demo",
    stacks=[Product],
    database=SQLite(":memory:"),
    prefix="/api",
    adapters=[StarletteAdapter(), WebMCPAdapter()],
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

Name the tools in `webmcp.py`, beside `app.py`. A *surface* is a named list of tools:

```python title="webmcp.py"
from app import api

webmcp = api.webmcp.surface("public", endpoints=["Product.list"])
```

The application loads this file when it starts and when `api.sync()` runs. It finds the file only beside
`app.py`, and only if the application is the variable `api`. Do not import it from `app.py`.

The surface `public` then holds:

```json
{
  "tools": [
    {
      "description": "List the products.",
      "endpoint_id": "Product_list",
      "name": "Product.list",
      "title": "List the products."
    }
  ]
}
```

### Choose and rename tools

Change `webmcp.py`:

```python
webmcp = api.webmcp.surface(
    "public",
    endpoints="*",
    namespace="shop",
    extend={"Product.create": {"name": "add_product"}},
)
```

The surface then holds the tools `shop.Product.list` and `add_product`. An explicit `name` gets no
namespace.

### Surface options



| `api.webmcp.surface` argument | Default | Effect |
| --- | --- | --- |
| `name` | `"default"` | Surface name: letters, digits, `.`, `_`, `-` |
| `endpoints` | `None`: no tools | `"Product.list"`, `"Product.*"`, `"*"` or `"<Factory>.*"`, alone or in a list |
| `extend` | `None` | Per selected endpoint: `name`, `summary` (tool title), `description`, `enabled` |
| `namespace` | `None` | Prefix of the default tool names |



The default tool name is `Stack.method`. An explicit `name` has 1 to 128 of the characters `A-Z a-z 0-9
_ . -`. The description comes from `extend`, else from the docstring,
else it is `Invoke Stack.method.`.

Server-sent event streams, binary responses, `204 No Content` and WebSocket endpoints never become tools.
A `"<Factory>.*"` surface follows each Factory refresh. All selector forms:
[Endpoint projections](../10-reference/13-endpoint-projections.md).

### Register the tools in the browser

```ts title="vite.config.ts"
import { defineConfig } from "vite";
import { webmcp } from "@lunisticai/stackemic-webmcp";
import { stackemic } from "@lunisticai/stackemic/vite";

export default defineConfig({
  plugins: [
    stackemic({ projectKey: "webmcp-demo", plugins: [webmcp({ surface: "public" })] }),
  ],
});
```

Import the generated module to register the tools:

```ts title="src/main.ts"
import { webmcp } from "stackemic";

await webmcp.ready; // rejects if the browser refuses a tool
```



| Browser name | Value |
| --- | --- |
| `webmcp({ surface })` | Surface to register; default `"default"` |
| `webmcp({ exposedTo })` | Passed to `registerTool` |
| `StackemicWebMCP` | The plugin for the default surface |
| Controller `surface`, `toolNames` | What the surface holds |
| Controller `supported` | `false` when the browser has no `document.modelContext.registerTool` |
| Controller `ready`, `dispose()` | Wait for registration; unregister the tools |



The full frontend setup, with type generation and authorization headers, is in
[Expose client methods to browser agents](../03-guides/04-browser-agents.md).

## Verify

Save `verify.py` beside `app.py` and `webmcp.py`, with the first `webmcp.py` above. Run
`uv run python verify.py`:

```python title="verify.py"
import json
from pathlib import Path

from app import api

written = api.sync()  # writes the client artifacts; loads webmcp.py
artifact = json.loads(Path(written["artifacts"]).read_text(encoding="utf-8"))
public = artifact["client_surfaces"]["webmcp"]["surfaces"]["public"]
names = [tool["name"] for tool in public["tools"]]
print(names)

assert names == ["Product.list"]
assert "Product_create" in artifact["endpoints"]  # an endpoint, but not a tool
print("webmcp surface selects only Product.list verified")
```

It prints these lines after its log lines:

```text
['Product.list']
webmcp surface selects only Product.list verified
```

This checks what Python publishes. It does not check that a browser registers or calls the tool.

## Limits and failure behavior

A tool call uses the HTTP route, so its authentication, permissions and origin rules apply. Leaving a
tool out of a surface does not protect its route.



| You see | Why | Do this |
| --- | --- | --- |
| `WebMCP browser tools require an HTTP adapter with model routes.` | No HTTP adapter | Add `StarletteAdapter()` or `FastAPIAdapter()` |
| `WebMCP surfaces must be defined before serving starts.` | `surface` called in a running app | Define it in `webmcp.py` |
| `... webmcp.py contains no registered surfaces.` | `webmcp.py` defines none | Call `api.webmcp.surface` in it |
| `WebMCP surface name must be a non-empty WebMCP-safe identifier.` | Bad `name` or `namespace` | Use letters, digits, `.`, `_`, `-` |
| `WebMCP surface 'default' is already defined.` | Two surfaces with one name | Use another name |
| `Unknown webmcp endpoint selector 'Product.nope' in surface 'public'.` | No such endpoint | Use `Stack.method` |
| `webmcp surface 'public' extend selector 'Product.create' is not selected.` | `extend` names an unselected endpoint | Add it to `endpoints` |
| `TypeError` `... has unsupported option 'access'.` | Other key in `extend` | Use the four keys above |
| `ValueError` `... has invalid tool name.` | Forbidden character or length | Change `name` |
| `Duplicate WebMCP tool name: ...` | Two tools with one name | Rename one |
