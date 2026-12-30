# FastMCP adapter

The adapter turns Stackemic routes into MCP tools, resources, and prompts. Read
this before you change it or its stdio relay. It requires
`fastmcp>=4.1.8,<5`; CI tests 4.1.8 and the latest release below 5.

This application defines one server and calls a tool in process:

```python title="app.py"
import asyncio

from fastmcp import Client

from stackemic import GET, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.databases import SQLite

class Item(Stack(BaseModel)):
    __tablename__ = "items"
    name: str

    @GET(auth=False)
    def items(self):
        return Session.query(Item).order_by(Item.id).all()

    @GET(auth=False)
    def find(self, name: str):
        """Find items by name."""
        return {"name": name, "found": Session.query(Item).filter_by(name=name).count()}

api = Stackemic("shop", stacks=[Item], database=SQLite("shop.db"),
                adapters=[FastMCPAdapter()], mode="dev")
mcp = api.fastmcp.server("support", endpoints="Item.*")

async def main():
    async with Client(mcp) as client:
        print([tool.name for tool in await client.list_tools()])
        result = await client.call_tool("item_find", {"name": "lamp"})
        print(result.structured_content)

if __name__ == "__main__":
    asyncio.run(main())
```

```bash
python app.py
```

```text
['item_find', 'item_items']
{'name': 'lamp', 'found': 0}
```

## Find the code

Paths are under `packages/adapters/fastmcp`.

```text
src/adapter.py             FastMCPAdapter: build, prepare_refresh, serve_merged
src/runtime/entrypoints.py api.fastmcp: server(), run(), refresh
src/runtime/merged.py      view of a merged application on the graph of its host
src/runtime/publication.py HTTP check of the caller before MCP starts
src/runtime/servers.py     native server and component assembly
src/runtime/tools.py       tool registration and invocation
src/runtime/server.py      FastMCP subclass, stdio shutdown
src/projection/            endpoint dictionaries -> MCP roles and names
src/request/               headers, roots, session state
src/content.py             result encoding and snapshots
src/documentation.py       documentation contribution
src/plugins/ingest.py      MCPIngestPlugin: MCP manifest -> adapter data
src/launcher.py            installed <app>-mcp command
src/resolve.py             runtime target resolver for the relay
src/saved_target.py        content of the saved target
relay/                     native stdio relay (Rust)
relay/src/saved.rs         location and checks of the saved target
```

| Public export (`stackemic.adapters.fastmcp`) | What it is |
| --- | --- |
| `FastMCPAdapter()` | Enables MCP. It takes no configuration. |
| `MCPToolContentPolicy` | [Result encoding and snapshots](#compact-tool-results). |
| `MCPSessionState` | The type of `self.plugins.mcp.session.state`. |
| `MCPNameWarning` | Warning for a tool or prompt name that some clients refuse. |
| `MCPIngestPlugin` | Reads an MCP manifest (`manifest` or `manifest_path`, exactly one) into `fastmcp` adapter data. It publishes no route or tool. |
| `MCPInvocationError` | `RuntimeError` with `status` and `payload`; the adapter never raises it. |

## Define a server

`api.fastmcp.server(name, endpoints=...)` returns a native `FastMCP` subclass.
Parameters, selectors, launch calls, and HTTP limits are in
[FastMCP](../../user/08-adapters/03-fastmcp.md). A change there must keep these rules:

- `on_duplicate`, `strict_input_validation`, and `tools` belong to the framework.
- `instructions` defaults to the docstrings of the selected Stacks.
- `api.fastmcp.names()` and `api.fastmcp.servers` list the servers.
- An explicit selection is exhaustive. HTTP method and path never make a resource.
- Native `@mcp.tool` decorators never define managed endpoints.
- Two components with one identity, a WebSocket route, and a file route
  (`-> DownloadFile`) stop the definition.

| You see | Do this |
| --- | --- |
| `FastMCP server option(s) are framework-owned and cannot be replaced: on_duplicate` | Remove the option. |
| `... is already a tool by default; omit tool=True.` | `tool=True` needs `resource` or `prompt`. |
| `FastMCP server name is required. Available: [...]` | Name the server to launch. |

See [Stackemic graph interface](../01-architecture/05-application-graph.md) for route
fields and [Endpoint projections](../../user/10-reference/13-endpoint-projections.md) for dictionary
fields.

## Compact tool results

The server keeps a large result, and the tool returns a summary with a link.
Fields, defaults, and per-tool overrides are in
[FastMCP](../../user/08-adapters/03-fastmcp.md).

What to keep when you change `src/content.py`:

- TOON falls back to compact JSON. `pydantic_core` is the only JSON codec, so
  integers above 64 bits stay exact. Non-finite floats fail.
- A server registers the snapshot resource template at startup, only if an
  enabled tool uses `adaptive` or `always`. It is infrastructure
  (`namespace="stackemic"`), not a route, and the tool list never changes.
- A read is limited to the MCP session or principal that made the result.
- Protocols older than `2025-06-18`, and callers with no stable identity, get
  the full result inline.
- A result above `max_snapshot_bytes` fails with the tool name, size, and limit.
- Snapshot-capable tools publish a union output schema (result or envelope).

## Follow one call

```text
build_tool(mapping)        typed signature -> input and output schemas
  |
tools/call                 untyped function: FastMCP validates nothing
  v
bind_endpoint_arguments(validate_inputs=True)
  |  error -> ExecutionRequest.input_error
  v
ctx.executor.execute(...)  identity first, then input error, then endpoint
  v
ToolResult                 or a structured tool error
```

Every tool, resource, and prompt call builds a fresh `ExecutionRequest` with a
new database session. It must preserve headers, request ID, state, path and
query separation, policy overrides, MCP roots, and structured errors.

| Rule | Detail |
| --- | --- |
| Input validation | Managed servers set `strict_input_validation=False`, so the MCP SDK never validates before Stackemic. |
| Binding errors | `request_validation_failed`, or `invalid_mcp_arguments` with the argument name. |
| Arguments | `arguments` owns aliases, hidden values, and docs. Static defaults are checked before publication, factory output before each call. |
| Access | Kept as authored (`"inherit"` stays). Each component resolves it against its route. |
| Request context | Only an object with `headers` is accepted, so client JSON can never supply it. |
| Idempotent endpoint | The tool gets a required, reserved `idempotency_key` argument. |
| Tool and prompt names | `<owner>_<method>`, no dots. A name over 32 characters, or not starting with a lowercase letter, warns `MCPNameWarning`. |

Retry rules: [FastMCP](../../user/08-adapters/03-fastmcp.md).

Managed calls run on the shared application loop with its startup and cleanup.
Native FastMCP request and session callbacks stay on FastMCP's transport loop.
On stdio EOF, SIGINT, or SIGTERM, the subclass exits the FastMCP lifespan once.
Unrelated errors still surface.

## Keep the request context

Endpoints read `self.plugins.mcp`; its values and the session scopes are in
[FastMCP](../../user/08-adapters/03-fastmcp.md).

| Subject | Rule |
| --- | --- |
| Handshake protocol | Uses FastMCP's per-session store. |
| 2026-07-28 protocol | A `Session` bucket in `session_state_store`, keyed by the caller principal and, over HTTP, `mcp-session-id` (`request/transport.py`). |
| Scope `none` | A state call raises `MCPSessionStateUnavailableError` (status `428`) and logs one warning for each cause. |
| Workspace source | Explicit MCP metadata, then roots, then the stdio launcher's working directory. It stays on the request. |
| Workspace over HTTP | Only values inside `workspace_roots` count. Calls from the installed relay are not limited. |

There is no other session or trust registry.

Workspace-scoped services are capped at `MAX_WORKSPACE_ACTIVATIONS = 64`. A new
workspace replaces the least recently used idle entry:

| Entry state | Open leases | At the cap |
| --- | --- | --- |
| `ready` or `dormant` | none | Idle: it can leave. Its service stops unless another live entry uses it. |
| `starting`, or any state with a lease | one or more | Busy: it stays. |
| `failed` | any | It stays, so the service never starts again. |

With no idle entry, the new workspace gets `ActivationLimitError` (status `429`).

## Change the build or refresh

`FastMCPAdapter.build(ctx)` calls `build_fastmcp_runtime(ctx, projection)`:

```text
empty output
  -> map server definitions to roles (after composition)
  -> one FastMCP server per logical server
  -> build_tool / build_resource / build_resource_template / build_prompt
  -> one snapshot template, if a tool can decompose
  -> publish mounts, client metadata, api.mcp
```

The `build_*` functions are pure. Only `add_managed_component` adds to a server.
`McpSessionRegistry` middleware records live sessions.

A Factory refresh resolves every stored server definition again:

```text
prepare: selectors, common, extend, access, instructions -> new components
commit:  swap the LocalProvider component map in one assignment
         replace client routes, bundle metadata, projection rows
announce: tools/resources/prompts list_changed to recorded sessions
```

The commit keeps native components. The relay forwards the notifications. A
failed refresh leaves the old components in place:

| Failure | Message |
| --- | --- |
| New component collides with a native one | `Component already exists: <key>` |
| Refreshable endpoint declares `task` | `refreshable Factory endpoints cannot be MCP tasks` |
| Exact selector for a removed route | selector error |

Server definitions freeze when the lifespan starts. Native registration stays
dynamic. Catalog entries say `catalog_scope="managed"`: components added by
decorators, providers, mounts, or transforms have no managed policy and no
DevTools route.

## Publish documentation

`src/documentation.py` builds JSON version 1 from the committed server bundle:
native tool, prompt, resource, and template descriptors of each server.

- It is checked against the output owner and `route_endpoint_ids`.
- Native registrations are left out. `$ref` values stay unchanged.
- A route with two roles or servers gets one entity for each.
- It is built after client artifacts, so WebMCP can use the final browser tools.
- A failed or invalid contribution fails materialization and keeps the last good
  view. No partial catalog is published.

`DevtoolsViewV5` publishes it with topology V2. See
[Extension SDK reference](02-sdk-reference.md) for the contract and
[Use developer tools](../../user/06-capabilities/13-developer-tools.md) for display.

## Installed launcher

An installed app declares its application and one export for each server:

```toml title="pyproject.toml"
[project.entry-points."stackemic.apps"]
shop = "stackemic.runtime.application_service.file_exports:application"

[project.entry-points."stackemic.adapter-applications"]
"4-shop.mcp.support" = "stackemic.runtime.application_service.file_exports:adapter_application"
"4-shop.mcp.admin" = "stackemic.runtime.application_service.file_exports:adapter_application"

[project.scripts]
shop-mcp = "stackemic.adapters.fastmcp.launcher:main"
```

The key is `<owner-length>-<owner>.<interface>[.<export>]`; `<export>` (default:
the interface name) is the module attribute that holds the server. The runtime loads each export once,
before startup. A missing, duplicate, or mismatched export fails startup.

```text
MCP client
  -> shop-mcp            picks the relay binary, then execv (Windows: waits);
  |                      passes --app, --python, --launcher, --server
  -> stackemic-fastmcp   native stdio relay; saved target or resolver
  -> Streamable HTTP
  -> application runtime (one per installed app and OS account)
  -> mounted FastMCP server -> shared RouteExecutor
```

The launcher and resolver never call `resolve_app`. Do not add adapter-local
process managers, session brokers, trust stores, or factory fallbacks.

`app.py` and `mcp.py` sit side by side, at the project root (flat layout) or in
`src/<package>/` (src layout):

| Mode | Command or effect |
| --- | --- |
| Native, flat layout | `fastmcp inspect mcp.py:support`, `fastmcp run mcp.py:support`, `fastmcp install mcp-json mcp.py:support --with-editable .` |
| Installed stdio | `stackemic-fastmcp --app <installed-name> --server <logical-server>` |

Native mode loads the file by identity, so the MCP SDK keeps the public `mcp`
name. Installed mode runs the same source in the runtime (flat: private payload;
src: `<package>.mcp`) with each server's transport settings.

## Native relay

The relay is the Cargo package `relay/`. maturin (`bindings = "bin"`) packages
it as `stackemic-fastmcp-relay`, with the binary `stackemic-fastmcp`. The adapter
depends on `>=2,<3` of it, only on platforms with a wheel. It has its own version
line and release workflow.

```text
stackemic-fastmcp --app <app> [--server <name>] [--python <path>] [--launcher <path>]
python -m stackemic.adapters.fastmcp.resolve --app <app> [--server <name>]
       [--expect-auth-contract <contract>] [--context-stdin] [--save-target <file>]
```

`--python` defaults to the interpreter next to the binary. When that interpreter
does not exist, `resolve::interpreter` takes the one beside the program that the
`--launcher` path leads to now. The relay starts the resolver with `python -P`,
so a file in the folder of the MCP client never shadows an installed module. Only
the resolver talks to `ApplicationRuntimeClient`. Its contract version 1 is:

| Case | Exit | Last stdout line, one JSON object |
| --- | --- | --- |
| Success | 0 | `version`, `server`, `auth_contract`, `target` (`url`, `runtime_id`, `artifact_identity`, `request_timeout_seconds`, `headers`), `context` |
| Failure | 1 | `{"version": 1, "error": "<message>"}`; the relay prints `Error: <message>` |

The first run reads the application context from the environment file or
descriptor. A descriptor is readable once, so later runs get the context on
stdin (`--context-stdin`, at most 128 KiB).

### Saved target

```text
relay start
  |
  |- saved.rs: location()  -- none (Windows, descriptor context) -----------+
  |- every recorded path has its recorded state? -- no ---------------------+
  |- service.json has the recorded runtime_id? -- no -----------------------+
  |- GET /_stackemic/runtime/ready confirms it? -- no ----------------------+
  |                                                                         v
  +- yes: connect, no resolver                   resolver --save-target <file>
```

The relay owns the location, `mcp-targets/<hash>.json` in the Stackemic cache of
the OS user or in `STACKEMIC_ISOLATED_RUNTIME_ROOT`. The hash covers the app, the
server, the interpreter, and every `STACKEMIC_*` and `PYTHON*` variable; with
`PYTHONPATH` it also covers the working directory. `saved_target.py` owns the
content:

| Field | Content |
| --- | --- |
| `states` | The `stat` state of each path from `application_installation_states(app)`, of the application context file, and of `service.json` |
| `service_file`, `context_file` | Where the relay reads the runtime token and the application credentials |
| `server`, `auth_contract`, `runtime_id`, `artifact_identity`, `request_timeout_seconds`, `endpoint_path`, `headers` | The target itself |

The file has mode `0600`. The resolver observes the states before it reads the
installation, so a change during a resolution makes the saved target stale. It
removes targets that no resolution wrote for 30 days.

Never write the runtime token, a context header, or an environment value to the
saved target. When a new input can change the resolved target, add it to the
recorded states or to the hash in `saved.rs`, else a relay keeps a wrong target.
`path_state` in `installation_state.py` and in `saved.rs` must give the same text
for the same file.

### Refresh

The relay keeps the target that it started with. It resolves a new runtime target
only when the runtime refuses the current one: connection refused, `401` (new token), `409` (new artifact identity), or
`404` for a known session. One refresh runs at a time. Then it:

1. replays `initialize` and `notifications/initialized`, and sends the message
   once more;
2. sends `notifications/tools/list_changed` if the artifact identity changed.

It replaces only the private runtime-control token. The caller-supplied
application credentials, client identity, roots, workspace, and request ID stay
fixed. It fails if the server disappears or its authentication contract changes.

Each forwarding failure is a JSON-RPC error without IDs, credentials, or tokens.
Server-initiated messages use the session's GET event stream.

A footprint test keeps FastMCP, MCP, httpx, Pydantic, SQLAlchemy, Starlette,
Uvicorn, and Stackemic model and session modules out of the launcher import. A
Linux test bounds relay memory.

```bash
cargo test --locked --manifest-path packages/adapters/fastmcp/relay/Cargo.toml
cargo clippy --locked --manifest-path packages/adapters/fastmcp/relay/Cargo.toml -- -D warnings
uv sync --extra dev --extra all   # rebuilds the installed binary
```

The build backend `relay/build_backend/relay_build.py` puts a working `cargo`
first on `PATH`. With none, it removes the broken ones, and maturin installs a
temporary toolchain (`test_relay_build_backend.py`).

## Core runtime contract

`stackemic.runtime.application_service` is keyed only by the installed app name.
Startup, identity conflicts, and stale clients are in
[Runtime](../01-architecture/03-runtime.md). The adapter also relies on:

| Area | Behavior |
| --- | --- |
| Assembly | One `resolve_app` call after the startup lock, from a neutral directory. |
| Runtime home | Only the private test variable `STACKEMIC_ISOLATED_RUNTIME_ROOT` moves it; supervisor registration is then refused. |
| Serving | Stable private loopback URL. Public sockets share its server and lifespan, with no proxy. |
| Control | Authenticated CLI, metadata, and shutdown calls, pinned to the fingerprint. |
| Readiness | Runtime ID, PID, app identity, fingerprint, MCP URLs, listeners. No workspace. |
| Caller environment | A CLI command gets the caller's environment plus the runtime `STACKEMIC_*` values. All other work sees the runtime environment. |
| Listeners | Leased and shared; reacquired after restarts, released on exit, reaped after crashes. |
| Stop | Cancelled requests get `503 application_runtime_stopping`; started streams end cleanly. The relay answers the rest with error `data` `{"code": "application_runtime_request_interrupted", "retryable": true}`. |
| Lifetime | Until shutdown, process end, or OS account shutdown. |

MCP routes are normal application mounts and use the app's policies.

## Test a change

The tests require one runtime and factory call per app, a relay that survives
restarts, isolated sessions, explicit failures, and public sockets that ignore
untrusted forwarded headers. For the saved target they also require:

- a relay that joins a running runtime starts no resolver, and a changed
  installation, context file, or runtime runs the resolver;
- the saved target holds no token and no application credential;
- a relay whose environment was replaced resolves with the new environment.

```bash
uv run pytest -q packages/adapters/fastmcp/tests
uv run pytest -q packages/stackemic/tests/unit/test_application_runtime_service.py
uv run pytest -q packages/stackemic/tests/integration/test_application_runtime_singleton.py
```
