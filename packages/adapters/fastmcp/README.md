# Stackemic FastMCP adapter

`stackemic-fastmcp` maps Stackemic routes to FastMCP tools, resources, and
prompts. It is a transport adapter inside a Stackemic application; it does not
own application lifecycle or persistence.

The core application runtime owns application lifecycle and the assembled
application object. FastMCP only owns MCP transport registration and request
translation.

Install it with `python -m pip install stackemic-fastmcp` and activate it with
`FastMCPAdapter()`. Export the native server with
`app.fastmcp.server()`.

The adapter follows `app.factories.refresh` and notifies connected sessions with
`list_changed`.

FastMCP 3.4.4 is the minimum supported release. Older 3.x releases are not
supported.

## Configure the server

```python
from stackemic import Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter, MCPToolContentPolicy

api = Stackemic(
    "shop",
    stacks=[User],
    adapters=[FastMCPAdapter()],
)

mcp = api.fastmcp.server(mount="/mcp", tool_content=MCPToolContentPolicy())
```

In a FastMCP-only installation, this adapter list uses Stackemic's internal
runtime ASGI host. It needs `stackemic` and `stackemic-fastmcp`, not
`stackemic-starlette`. The host owns lifespan and MCP HTTP mounts; model HTTP
routes remain unavailable until the app adds Starlette or FastAPI explicitly.

`api.fastmcp.server()` accepts per-server settings. An unnamed server uses its
owning `Stackemic.name`. Named servers each own independent transport settings:

- `name`: optional path-safe server identifier.
- `access`: `inherit` (the default) keeps the access rule of each route, `required` asks every
  caller to sign in, and `public` opens every selected endpoint to anonymous callers.
- `mount`: non-root absolute base path, default `/mcp`.
- `transports`: any unique non-empty subset of `in-process`,
  `streamable-http`, `sse`, and `stdio`.
- `host`, `port`, and `show_banner`: native launch defaults.
- `http_options`: native FastMCP HTTP launch options.
- `http_app_options`: native mounted HTTP application options.
- `stdio_options`: native stdio options such as `log_level` and `stateless`.
- `session_state_store`: optional native FastMCP `AsyncKeyValue` store. Default
  uses FastMCP process-local memory.
- `tool_content`: an `MCPToolContentPolicy` or mapping. Defaults use TOON
  encoding, adaptive decomposition, a 32768-byte threshold, 50-item object
  and array pages, 600-second snapshot TTL, 128 snapshots, 16 MiB per
  snapshot, and 64 MiB total. Snapshot pages use the infrastructure resource
  template `stackemic://tool-results/{snapshot_id}{?path,page,page_size}`.

### Endpoint role mapping

Omitted membership includes every managed route as a tool. `endpoints="*"` expands all graph routes; `endpoints="Ticket.*"` expands
routes in the named graph Stack. Exact route overrides win over expansion:
`endpoints=["*", {"Ticket.search": {"name": "tickets.search"}}]`. Explicit
`endpoints={}` is an empty surface. Expansion selectors accept only empty
option dictionaries. Unknown, ambiguous, or repeated selectors fail before
publication. Stack expansion reads the assembled graph, including inherited
and composed routes. WebSocket routes cannot become request/response MCP components and
fail before publication. Each selected endpoint becomes a tool by default.
`{"resource": "tracker://tasks/{id}"}` publishes a resource template in
place of that tool; a URI without placeholders publishes a fixed resource.
`{"prompt": True}` selects a prompt. `tool=True` retains a tool alongside
another active component. Shared endpoint and `arguments` overrides continue
to apply; `role`, `roles`, `uri`, and `uri_template` endpoint keys are not accepted.

The shared `arguments` contract owns public argument projection:

```python
support = api.fastmcp.server(
    "support",
    endpoints=[
        "Customer.*", "Ticket.*",
        {"Ticket.search": {
            "name": "tickets.search",
            "arguments": {
                "query": {"name": "text", "description": "Search text"},
                "internal_scope": {"hidden": True, "default": "customer"},
                "tenant_id": {"hidden": True, "default_factory": current_tenant_id},
            },
        }},
    ],
    access="public",
)
```

Hidden values do not appear in MCP tool input schemas, cannot be supplied by
clients — not under their original names and not under any alias — and pass
managed validation under their original endpoint parameter names. Invalid
static defaults and unknown parameters or options fail before publication.
Factory results fail before endpoint invocation. There is no transform or
exclusion side path.

Resource-template URI placeholders reference public projected argument names
and must cover every required exposed argument; optional exposed arguments
keep their defaults.

An unnamed server uses its owning `Stackemic.name`. Select named servers
explicitly for native launch and installed client operations.

There is deliberately no adapter-level `singleton` option. Application
singleton ownership belongs to the core application runtime.

## Persistent installed application

Export native servers from one declarative package module:

```python
# mcp.py
from app import api

support = api.fastmcp.server("support", endpoints=["Customer.*", "Ticket.*"], transports=("in-process", "streamable-http"))
admin = api.fastmcp.server("admin", endpoints="AdminJob.*", access="required", transports=("stdio",))
```

The root-level `mcp.py` is the module native FastMCP expects. FastMCP's own
commands load it by file identity, and Stackemic's installed loader executes
it under a private module name, so the installed MCP SDK keeps the public
`mcp` package name in both modes.

An installed application publishes its owner and exact native export through
the canonical file-export resolver:

```toml
[project.entry-points."stackemic.apps"]
shop = "stackemic.runtime.application_service.file_exports:application"

[project.entry-points."stackemic.adapter-applications"]
"4-shop.mcp.support" = "stackemic.runtime.application_service.file_exports:adapter_application"
"4-shop.mcp.admin" = "stackemic.runtime.application_service.file_exports:adapter_application"

[tool.hatch.build.targets.wheel]
include = ["/*.py"]
dev-mode-dirs = ["_stackemic_applications"]

[tool.hatch.build.targets.wheel.sources]
"" = "_stackemic_applications/8c48416d404eb81b0942c28e4092f418d790631d8e78f79aae5f642d98778929"

[project.scripts]
shop-mcp = "stackemic.adapters.fastmcp.launcher:main"
```

`4-shop` encodes owner-name length and exact owner. This makes dotted or
overlapping installed app names unambiguous. The runtime loads the
declared export once by private file identity from the owning distribution,
verifies that each export is the exact native target
registered for `shop` and FastMCP, and completes
registration before lifespan starts. Missing or duplicate exports, owner or
adapter mismatches, and unavailable surfaces fail atomically. Export modules do
not define process or lifecycle code.

`shop-mcp` asks the core application-runtime service to start `shop` if
necessary, discovers the
service-owned streamable HTTP MCP mount, and hands the session to the native
`stackemic-fastmcp` relay of the `stackemic-fastmcp-relay` package. The relay
holds no Python interpreter, so each MCP process stays small. Repeated and concurrent MCP launcher processes therefore execute
against the same assembled `Stackemic(...)` instance across every repository
running as the same OS account. The private service URL is stable across
runtime generations, so an already configured proxy keeps the same
destination after an upgrade or restart. A connection interrupted by the
process restart must reconnect through the normal MCP transport lifecycle.
The same relay process resolves a new runtime target only when the runtime
refuses its current one, and replaces only its private runtime-control token.
After a runtime restart it replays the client's `initialize` handshake to the new
runtime. It keeps one backend MCP session per stdio session, so native
FastMCP session state persists across calls and remains isolated by client.
The backend request budget follows the owning Stackemic application's
`request_timeout_seconds`, with five seconds reserved for MCP response
finalization.
Caller-supplied application credentials, client identity, roots, workspace,
and request ID remain fixed for the relay session. If the server disappears or
its authentication contract changes, each request fails with a JSON-RPC error
that contains no secret material.

When an app exposes multiple MCP servers, select one explicitly:

```bash
shop-mcp --server support
stackemic mcp serve shop --server support
```

Native FastMCP mode selects the exact file export instead:

```bash
fastmcp inspect mcp.py:support
fastmcp run mcp.py:support
fastmcp install mcp-json mcp.py:support --with-editable .
```

Native mode creates its own process and object graph. FastMCP flags own its
transport settings, and the server lifespan leases the Stackemic application.
Installed mode joins the persistent Stackemic runtime and uses configured
server-local transport settings. The two processes call the same managed endpoints
but do not share Python objects or process-local state.

The returned object is a real `FastMCP` server. Native decorators, providers,
mounts, transforms, clients, `run`, `run_async`, and `http_app` remain
available. Native-only components can be added before startup:

```python
@support.tool(name="local.health")
def local_health() -> dict[str, bool]:
    return {"ok": True}
```

Native inspection is authoritative for these additions. Stackemic output
metadata marks each server catalog with `catalog_scope="managed"`; its route
and DevTools projection describes only managed components and never implies
Stackemic policies for native-only components. Native collisions with an
existing managed or native identity fail without replacing the original
component. FastMCP owns dynamic native registration behavior after startup;
Stackemic-managed server definitions remain frozen after lifespan starts.

Generated stdio host configuration uses the same relay:

```json
{
  "mcpServers": {
    "shop-public": {
      "command": ["stackemic-fastmcp", "--app", "shop", "--server", "public"]
    }
  }
}
```

## Request isolation and session state

Each MCP call creates a fresh `ExecutionRequest`, transport context, policy
run, database session boundary, and endpoint context. MCP roots are exposed through
`self.plugins.mcp.roots`, `self.plugins.mcp.session.workspace_path`, and the
request-local `self.plugins.mcp.workspaces` view. File roots preserve platform paths, including
Windows drive and UNC roots. An MCP root takes precedence over the stdio launcher's fallback
workspace.

Tools that need continuity across calls use FastMCP's native session store:

```python
await self.plugins.mcp.session.state.set("cursor", {"offset": 20})
cursor = await self.plugins.mcp.session.state.get("cursor")
await self.plugins.mcp.session.state.delete("cursor")
```

Values must be JSON-compatible. They are isolated by MCP session ID. Pass an
external FastMCP `AsyncKeyValue` store as
`api.fastmcp.server(session_state_store=store)` when process-local memory is not
enough. Stackemic keeps only the request-bound facade and does not maintain a
second state registry.

Explicit request workspace metadata has highest priority, followed by MCP
roots. The stdio launcher's working directory is forwarded only as a final
fallback. Those values remain request-local and never participate in runtime
identity.

## In-process API

For tests and embedded integrations, the already assembled runtime still
offers `app.mcp`:

```python
async with api.mcp.client("default") as client:
    result = await client.call_tool("user.list", {})
```

### Structured and compacted tool results

Inline JSON-compatible tools return native MCP `structuredContent` and one
model-facing text block. FastMCP exposes inline objects through
`result.structured_content` and `result.data`, including untyped endpoints that
do not declare an output schema. Typed endpoints also publish their inferred
output schema. Inline non-object results use FastMCP's `{"result": ...}`
structured wrapper. Resources, prompts, and errors keep their existing response
contracts.

```python
async with api.mcp.client("default") as client:
    result = await client.call_tool("health.ready", {})
    status = result.structured_content["status"]
    text = result.content[0].text
```

TOON is the default compact encoding. If TOON cannot encode a value, Stackemic
falls back to compact JSON. Set `encoding="json"` for JSON only.

When adaptive decomposition sees text output larger than `threshold_bytes`,
Stackemic stores the canonical JSON-data-model result in a bounded, immutable,
server-local snapshot and returns an initial text view plus an MCP
`ResourceLink`. The text view keeps small selected-level scalar values,
summarizes scalar roots and oversized scalar values with type/path metadata,
and replaces nested objects and arrays with summaries and paths. Read the link through `resources/read`;
use an RFC 6901 JSON Pointer `path` and bounded `page`/`page_size` query values
for selective reads.

Snapshot support is enabled by default without adding a public tool.
The MCP tool catalog contains only enabled application tools. A server with at
least one enabled `adaptive` or `always` tool registers one stable infrastructure
resource template. Empty, resource-only, prompt-only, fully disabled, and
`never` servers register none. Projection and DevTools metadata classify the
template as Stackemic infrastructure with purpose
`tool-result-snapshot-reader`.

For a decomposed result, native `structuredContent` contains the compact
`stackemic.tool_result_snapshot` envelope instead of the full canonical value.
The initial text carries the same envelope. The full value stays in the bounded
server-local snapshot and crosses the transport only through requested
`resources/read` pages, which reduces default transport and model-context size.
Snapshot-capable typed tools publish a union output schema that accepts either
the inline application value or the envelope. Generated clients can therefore
expose `result.data` as a dictionary or union rather than the original model,
even for a small inline call. Consumers that require the exact original output
schema and value in `structuredContent` must set `decomposition="never"`;
snapshot-aware consumers must detect the envelope and follow its resource URI.

The threshold triggers decomposition; it is not a hard byte limit for the
initial view because field names and bounded selected-level scalar values still
add bytes.
Snapshots are not FastMCP session state. They can expire after the configured
TTL, be evicted by the snapshot or byte caps, or disappear when the server
restarts. Snapshot reads are confined to the MCP session or authenticated
authorization principal that produced them. Protocols older than `2025-06-18`
and requests without stable identity keep the complete result inline. A
mapping is also accepted:

```python
api.fastmcp.server(tool_content={
    "encoding": "toon",
    "decomposition": "adaptive",
    "threshold_bytes": 32768,
})
```

Per-tool overrides live in the endpoint's flat `tool_content` option (the
default role is `tool`):

```python
api.fastmcp.server(
    "default",
    endpoints={
        "Health.health": {
            "tool_content": {
                "encoding": "json",
                "decomposition": "always",
                "threshold_bytes": 8192,
                "object_page_size": 25,
                "array_page_size": 25,
                "snapshot_ttl_seconds": 120,
            },
        },
    },
    access="public",
)
```

The endpoint still uses request-scoped `self` context. Use `Session` from
`stackemic` inside endpoint bodies for persistence.

Use `api.mcp.url(...)` and `api.mcp.config(...)` for URLs/config derived from
that in-process object. Installed stdio launchers always use the persistent
core runtime.
