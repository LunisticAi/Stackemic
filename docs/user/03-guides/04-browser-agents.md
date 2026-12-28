# Expose client methods to browser agents

Let an AI agent in the browser call selected endpoints of your application. WebMCP publishes them as tools on `document.modelContext`. You choose the tools in Python, so frontend code cannot add one.

The tool list travels in the client artifact, the JSON description of your API that the backend publishes.

```text
webmcp.py ─▶ client artifact ─▶ Vite plugin ─▶ document.modelContext
                                                        │ agent calls
                                                        ▼
                                     generated HTTP client ─▶ backend
```

## Select the tools

Start from the chapter 1 `tracker` application and its [Build the tracker frontend](../02-tutorial/02-frontend.md). In `tracker`, run `uv add stackemic-webmcp` (for a source checkout, see [Install from a source checkout](../01-start/03-install-from-source-checkout.md)). In `app.py`, keep the HTTP adapter and add `WebMCPAdapter`:

```python
from stackemic.adapters.webmcp import WebMCPAdapter

# adapters=[StarletteAdapter(), FastMCPAdapter(), TyperAdapter(), WebMCPAdapter()]
```

A surface is a named list of tools. Create `webmcp.py` beside `app.py`; the development server imports it at startup:

```python title="webmcp.py"
from app import api

webmcp = api.webmcp.surface("public", endpoints=["Task.get", "Task.post"])
```

Restart the backend; its client artifact holds these two:

```text
Task.get    List tasks, optionally filtered by completion state.
Task.post   Create one tracker task.
```

The descriptions come from the method docstrings.

## Register the tools in the browser

In `frontend`, run `npm install @lunisticai/stackemic-webmcp`. Then name the surface in Vite:

```ts title="vite.config.ts"
import { defineConfig } from "vite";
import { webmcp } from "@lunisticai/stackemic-webmcp";
import { stackemic } from "@lunisticai/stackemic/vite";

export default defineConfig({
  plugins: [
    stackemic({ projectKey: "tracker", plugins: [webmcp({ surface: "public" })] }),
  ],
});
```

Write the type declarations with the same plugin. Run `node sync-client.mjs` while the backend runs, and again when the surface changes:

```js title="sync-client.mjs"
import { sync } from "@lunisticai/stackemic/node";
import { webmcp } from "@lunisticai/stackemic-webmcp";

await sync({
  projectKey: "tracker",
  outDir: "src/stackemic",
  plugins: [webmcp({ surface: "public" })],
});
```

Importing `stackemic` registers the tools. Add to `src/main.ts`:

```ts
import { webmcp } from "stackemic";

await webmcp.ready; // rejects, and removes all tools, if the browser refuses one
console.log(webmcp.surface, webmcp.supported, webmcp.toolNames);

window.addEventListener("pagehide", () => webmcp.dispose(), { once: true });
```

In a browser with WebMCP, the console shows:

```text
public true ['Task.get', 'Task.post']
```

In another browser, or in server rendering, `supported` is `false`, nothing is registered, and your other calls work as usual. The permissions policy of the browser can also refuse registration. WebMCP is a Community Group draft and needs a secure context.

## What a tool call does

The input schema of a tool comes from the endpoint: path, query and body parameters in one object. For `Task.post`:

```json
{"properties":{"title":{"description":"Short title identifying the task.","type":"string"}},"required":["title"],"type":"object"}
```

A call runs the same HTTP request as `TaskStack.post(...)`, so backend authentication and permissions apply. The abort signal of the agent cancels the request.

## Send authorization with tool calls

The tools of the imported module use the default client, without your headers. A configured client registers the tools again, so dispose the live set first:

```ts
import { createStackemic, webmcp } from "stackemic";

let tools = webmcp; // the set that is registered

export function useToken(token: string) {
  tools.dispose();
  const headers = { Authorization: `Bearer ${token}` };
  tools = createStackemic({ defaultHeaders: headers }).webmcp;
  return tools.ready;
}
```

## Rename, describe or disable a tool

In `webmcp.py`:

```python
webmcp = api.webmcp.surface(
    "public",
    endpoints=["Task.get", "Task.post"],
    namespace="tracker",
    extend={"Task.post": {"name": "create_task", "description": "Add a task to my list."}},
)
```

```text
tracker.Task.get   List tasks, optionally filtered by completion state.
create_task        Add a task to my list.
```

An explicit `name` is used as is, without the namespace.

## Options



| `surface(...)` argument | Default | Effect |
| --- | --- | --- |
| `name` | `"default"` | Surface name: letters, digits, `.`, `_`, `-` |
| `endpoints` | none: no tools | `"Task.get"`, `"Task.*"` or `"*"`, alone or in a list |
| `extend` | none | Per selected endpoint: `name` (up to 128 characters), `summary` (the tool title), `description`, `enabled` |
| `namespace` | none | Prefix of the default tool names, `Stack.method` |

| `webmcp(...)` option | Default | Effect |
| --- | --- | --- |
| `surface` | `"default"` | The surface to register |
| `exposedTo` | not sent | Passed to `registerTool` |

| Member of `webmcp` | Value |
| --- | --- |
| `surface`, `toolNames` | The surface and its tool names, also when unsupported |
| `supported` | `true` when `document.modelContext.registerTool` exists |
| `ready` | Promise of the registration |
| `dispose()` | Unregisters the tools; safe to call twice |



`StackemicWebMCP` is the plugin `webmcp()` for the default surface. Streaming (SSE), binary, `204 No Content`, WebSocket and disabled endpoints never become tools.

## When it fails



| You see | Why | Do this |
| --- | --- | --- |
| `Unknown webmcp endpoint selector 'Task.delete' in surface 'public'.` | No such endpoint | Use `Stack.method` |
| `webmcp surface 'public' extend selector 'Task.post' is not selected.` | `extend` names an unselected endpoint | Add it to `endpoints` |
| `has unknown option 'title'` | `extend` takes four fields | Use `summary` for the title |
| `Duplicate WebMCP tool name: Task.get` | Two tools of a surface share a name | Change one `name` |
| `WebMCP browser tools require an HTTP adapter with model routes.` | No HTTP adapter | Keep `StarletteAdapter()` or `FastAPIAdapter()` |
| `WebMCP surfaces must be defined before serving starts.` | `surface` called in a running app | Define it in `webmcp.py` |
| `WebMCP surface is not present in artifacts: public` | The backend does not publish it | Restart the backend; check the name |
| `Invalid client_surfaces.webmcp` or `Unsupported artifact version: ...` | Backend and package versions differ | Use matching versions |



The client checks the artifact before it registers, so the browser never gets part of a surface. An installed application publishes surfaces through its declared adapter export, and `api.sync()` loads `webmcp.py` too. Request settings are in [Configure client requests and deployment](05-client-requests.md); artifact fields are in [Client Artifact Contracts](../10-reference/10-client-artifacts.md).
