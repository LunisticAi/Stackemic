# Extension SDK reference

Import adapter, plugin, and backend contracts from `stackemic.adapters.sdk` and `stackemic.plugins.sdk`.

## One adapter and one plugin

`AuditAdapter` lists the routes. `AuditPlugin` adds a table and watches it.

```python title="audit.py"
from sqlalchemy import Column, MetaData, String, Table
from stackemic.adapters.sdk import (
    Adapter,
    AdapterBuildResult,
    AdapterContext,
    AdapterDocumentationContext,
    AdapterDocumentationContribution,
    AdapterDocumentationResult,
)
from stackemic.plugins.sdk import ChangeHook, PluginContext, PluginContribution, PluginTable

events = Table("audit_events", MetaData(),
               Column("id", String, primary_key=True), Column("text", String))

class AuditPlugin:
    name = "audit_log"

    def build(self, ctx: PluginContext) -> PluginContribution:
        hook = ChangeHook(lambda c: print("hook:", c.operation, c.table, c.row_id))
        return PluginContribution(tables=(PluginTable(events),), on_change=(hook,))

def describe(ctx: AdapterContext) -> AdapterDocumentationContribution:
    def project(docs: AdapterDocumentationContext) -> AdapterDocumentationResult:
        return AdapterDocumentationResult(document={
            "version": 1, "output_name": ctx.output_name, "adapter_name": ctx.adapter_name,
            "title": "Audit", "description": "Route inventory.",
            "status": "unconfigured", "catalog_scope": "managed",
            "packages": [], "requirements": [], "surfaces": [], "entities": [],
        })

    return AdapterDocumentationContribution(project=project)

class AuditAdapter(Adapter):
    name = "audit"
    output_kind = "server"

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        paths = [f"{route.http_method} {route.path}" for route in ctx.routes]
        return AdapterBuildResult(target=paths, documentation=describe(ctx))
```

```python title="app.py"
from audit import AuditAdapter, AuditPlugin, events
from stackemic import POST, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.runtime.state_rows import insert_row

class Note(Stack(BaseModel)):
    __tablename__ = "notes"
    id: int

    @POST("log", auth=False)
    def log(self):
        insert_row(Session.get(), events, {"id": "e1", "text": "hello"})
        return {"ok": True}

api = Stackemic(
    "demo",
    database=SQLite(":memory:"),
    stacks=[Note],
    adapters=[StarletteAdapter(), AuditAdapter()],
    plugins=[AuditPlugin()],
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
)
```

```python title="call.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    print(api.outputs["audit"].target)
    print(client.post("/notes/log").json())
```

```text
['POST /notes/log']
hook: insert audit_events e1
{'ok': True}
```

## Write an adapter

Subclass `Adapter`; core accepts no look-alike.

| Member | Required | Effect |
| --- | --- | --- |
| `name` | Yes | Unique adapter name. `clients` is reserved. |
| `output_kind` | Yes | `asgi` (the one primary application), `server`, `mount`, or `client`. Without an `asgi` adapter, core adds a plain ASGI host. |
| `interface_name` | No, `None` | Interface name of the adapter. |
| `build(ctx)` | Yes | Returns `AdapterBuildResult`. |
| `prepare_response(result)` | No, returns `None` | On the primary adapter, turns a result into a native response. |
| `prepare_refresh(ctx, change)` | For refreshable Factories | See [Follow a Factory refresh](#follow-a-factory-refresh). |
| `server_names(output)`, `serve_merged(output, source, application=, names=)` | For `interface_name = "mcp"` with named servers | See [Serve a merged application](#serve-a-merged-application). |

`AdapterBuildResult` is the complete, frozen output record:



| Field | Default | Content |
| --- | --- | --- |
| `target` | required | The native handle. |
| `documentation` | required | `AdapterDocumentationContribution`. |
| `mounts` | `()` | `AdapterMount(path, app, metadata)`: named ASGI surfaces. |
| `runtime_mounts` | `()` | `AdapterRuntimeMount`, same fields, reachable only through the authenticated runtime control plane. |
| `runtime_exports` | `{}` | Handles that the adapter owns. |
| `metadata` | `{}` | Evidence of the output configuration. |
| `surfaces` | `()` | `AdapterSurface(target, kind="asgi", metadata, launcher)`. |
| `projection` | empty | `AdapterProjection(routes=(AdapterRouteExposure, ...))`. HTTP adapters use `build_http_projection(ctx)`. |
| `client_surfaces` | `None` | Function that returns `ClientSurfaceContribution` records. |



`AdapterRouteExposure` takes `route_id`, `output_name`, `adapter_name`, `surface_name`, `transport` (`http`, `websocket`, `mcp`, `server`, `browser`), `visible`, and optional `kind`, `name`, `tags`, `description`, and `metadata`. Do not hide routes in framework object state.

A `ClientSurfaceContribution(name, version, specs, project, validate, select=None)` is projected after the named surfaces exist; `project` gets a `ClientSurfaceContext(routes, endpoints)`. `select(payload, endpoint_ids)` narrows it for a named client, or returns `None` to drop it; without `select` the surface stays whole. Never read a surface by its plugin name in generic artifact code.

## Issue agent credentials

A runtime output can issue the credential that a local coding agent uses.
`AdapterRuntimeMount.credential` carries the issuer of one mount. It is a `CredentialIssuer`: a
function, sync or async, that receives the account (`None` means the only one) and returns the
headers that act as it.

```python
from stackemic.adapters.sdk import AdapterRuntimeMount

mount = AdapterRuntimeMount(
    path="/_stackemic/runtime/audit",
    app=audit_app,
    credential=lambda account: {"Authorization": f"Bearer {token_for(account)}"},
)
```

The function is not part of `metadata`, which stays plain data. Without a `credential`, the
runtime asks the auth runtime of the application for its optional method
`issue_headers(account)`. Without both, `stackemic mcp setup` refuses a closed server and names
the two fixes.

`stackemic mcp setup` and `stackemic mcp remove`, with the steps of `stackemic setup` and
`tool uninstall` that call them, are the only first-party actions that change coding agent
settings. They use `stackemic.tooling.agents`. Installation never does.

## Read the adapter context

| Field | Content |
| --- | --- |
| `app_name`, `adapter_name`, `output_name`, `is_primary` | Identity of the output. |
| `config`, `routes` | The canonical `ConfigGraph` and `RouteSpec` values. See [Stackemic graph interface](../01-architecture/05-application-graph.md). |
| `executor` | Runs every endpoint. |
| `bindings` | `RuntimeBindings`: shared runtime resources and handler wrappers. |
| `runtime_tools`, `runtime_project_ref`, `runtime_origin` (`None`), `mode` (`"dev"`) | Runtime identity. |
| `internal_surfaces` | Health, readiness, artifacts, and DevTools service. |
| `debug_errors`, `default_max_body_bytes` | Error detail and body size limit. |
| `adapter_extensions` | Plugin contributions for this adapter. |
| `interface_routes`, `interface_surfaces` | Resolved interface declarations, by name. |
| `lifespan`, `vectors`, `runtime_status`, `websocket_executor` | Set when the runtime has them. |
| `factories` | One `FactoryRoutes(key, name, refreshable, route_ids)` per declared Factory, ordered by `key` (`module.qualname`). `"<Factory>.*"` selectors expand from it. |
| `refreshable_factory_routes` | Property: route ids of each refreshable Factory, by key. |

## Execute a request

An adapter turns a framework request into an `ExecutionRequest` and calls `ctx.executor.execute(request)`. Core does the rest.

```text
framework request ─▶ build_http_execution_request(HTTPTransportInput, route, ctx)
                                        │ ExecutionRequest
                                        ▼
                             ctx.executor.execute(request)
     Session, coercion, policies, transaction, endpoint, error mapping
                                        │
                                        ▼
     ExecutionResult │ ExecutionStream │ ExecutionFile ─▶ framework response
```

```text
HTTPTransportInput(transport_request, headers, path_params, query_items,
                   body=b"", form=None)
ExecutionRequest(route_spec, payload, transport_request, headers,
                 request_id, path_params, query_params, body, ctx,
                 plugins, state, policy_overrides, input_error)
ExecutionResult(status, data, headers, error, prepared_response)
ExecutionStream(status, chunks, headers)
ExecutionFile(status, file, headers)          file: DownloadFile
```

Core reports `input_error` only after identity policies admit the caller. Raise `TransportInputError(status, code, message)` when no request can be built. `content_disposition`, `byte_range_parts`, and `send_bytes_file` answer downloads.

`chunks` yields the unserialized values of the handler. A failure after readiness raises `ExecutionStreamError` from `chunks`, with `error` (the redacted `StackemicError`), `payload` (body of the SSE error frame), `status`, and `code`. HTTP adapters write `encode_sse(chunks)` with `SSE_MEDIA_TYPE`; no other module writes SSE text.

`await run_application_operation(context, operation)` keeps a call, its stream, and result conversion under the application lifecycle. `await run_on_loop(operation, loop)` moves work to the application loop with the request context. Do not create an adapter-local loop or lifecycle.

An adapter whose commands run in a worker process can run one operation in the runtime service:

```python
from stackemic.adapters.sdk import service_operations
```

`service_operations()` returns the channel of the current worker process, or `None` when no
runtime service is behind it. The adapter then runs the operation locally. The runtime service
gives the request to `run_service_operation` of the adapter bundle.

WebSocket frames of the `stackemic.json.v1` subprotocol (other clients use the native format):

```text
client ─▶ {"type": "authenticate", "token": null}   token: a bearer token
server ─▶ {"type": "ready"}                  WebSocketConnection.ready()
server ─▶ {"type": "message", "data": ...}   send_json()
```

Policies read the token as a header. `RouteOptions.websocket_message_schema` types the outgoing messages in generated artifacts.

## Select and shape endpoints

Do not write your own endpoint parser.

| Helper | Returns |
| --- | --- |
| `resolve_endpoint_definitions(ctx, endpoints, common=, extend=, access=, interface=, surface_name=, extension_fields=, include_http_only_routes=)` | `ResolvedEndpointDefinition(route, definition)` per selected route. |
| `resolve_endpoint_metadata(definition, route, ...)` | `name`, `summary`, `description`, `tags`, `enabled` |
| `resolve_endpoint_access(builder_access, *layers, route=, ...)` | `access`, `policy_overrides`. A `required` or `public` `builder_access` wins, then the last layer that sets one, then the route policy. |
| `endpoint_policy_overrides(access)` | Override for `inherit`, `required`, `public`. |
| `resolve_endpoint_arguments(ctx, route, arguments=, ...)` | `ResolvedEndpointArgument` per parameter. |
| `build_endpoint_signature(arguments)` | Keyword-only `inspect.Signature`. |
| `bind_endpoint_arguments(arguments, inputs, ...)` | Payload with original names, or `EndpointBindingError`. |
| `render_endpoint_help(summary, description)` | Long help text. |

No `endpoints` means all routes. Selectors: exact route, `*`, `Stack.*`, `Factory.*`. Read docs from `RouteSpec.doc` and `TypeInfo.parameter_descriptions`, not from docstrings.

The `*Fields` types and `COMMON_ENDPOINT_FIELDS`, `COMMON_ARGUMENT_FIELDS`, `CLI_ENDPOINT_FIELDS`, `MCP_ENDPOINT_FIELDS` name the accepted keys. Core adds `ClientsAdapter` for `api.clients`, with one `ClientDefinition(name, route_ids, overrides={})` per named client; see [Generated JavaScript and TypeScript clients](../../user/06-capabilities/10-generated-clients.md).

## Document an adapter

Producers live in `documentation.py`. Stackemic calls `project(docs)` once per output for each materialization; it must only read.

| `AdapterDocumentationContext` field | Content |
| --- | --- |
| `artifacts`, `openapi` | Frozen strict artifacts and OpenAPI document. |
| `route_endpoint_ids` | Canonical route id to native endpoint id, HTTP and WebSocket. |
| `runtime_origin` | Origin of the runtime, or `None`. |
| `plugin_applications` | Per plugin application: only `id`, `name`, `scope`. |

`AdapterDocumentationResult(document, exposures=())` also carries exposures that depend on final artifacts. Each record needs exactly these keys.

```text
AdapterDocument    version=1, output_name, adapter_name, title, description,
                   status, catalog_scope="managed", packages, requirements,
                   surfaces, entities
PackageRequirement distribution, version_specifier
Requirement        id, kind, title, description, required, status, evidence,
                   remediation, plugin_ids
Surface            id, name, interface, description, status, transports,
                   requirements, entity_ids
Transport          kind, path, url_template, command_template
Entity             id, surface_id, route_id, kind, origin, name, title,
                   description, enabled, requirements, input_schema,
                   output_schema, schema_source, native_contract, examples
Example            title, language, code, placeholders
CliParameter       name, kind, opts, secondary_opts, required, nargs,
                   multiple, is_flag, type, choices, default,
                   default_is_dynamic, help

AdapterDocument.status   configured | unconfigured
Surface.status           configured | disabled
Requirement.status       satisfied | missing | disabled | unknown
Requirement.kind         package | configuration | capability | transport
                         | plugin
Transport.kind           http | websocket | streamable-http | sse | stdio
                         | in-process | cli | browser
Entity.origin            endpoint | infrastructure | native-local
Entity.schema_source     native | core | none
CliParameter.kind        argument | option
```

`native_contract` keeps the native protocol descriptor and gives the identity of the entity:

| Entity `kind` | Required `native_contract` keys | Identity |
| --- | --- | --- |
| `http.operation` | `method`, `path`, `operation`, `components` | `"METHOD path"` |
| `websocket.channel` | `path`, `direction` (`bidirectional`), `route` | `path` |
| `mcp.tool` | `name`, `inputSchema` | `name` |
| `mcp.resource` | `name`, `uri` | `uri` |
| `mcp.resource-template` | `name`, `uriTemplate` | `uriTemplate` |
| `mcp.prompt` | `name` | `name` |
| `cli.command` | `path`, `help`, `parameters`, `output_format` | `adapter_documentation_id(*path)` |
| `openapi.document` | `document_path`, `dashboard_path`, `title`, `target_base_url` | `document_path` |
| `webmcp.tool` | `name`, `endpoint_id`, `title`, `description` | `name` |

Ids are fixed: a surface is `adapter_documentation_id(output_name, surface_name)`, an entity is `adapter_documentation_id(output_name, surface_name, kind, identity)`. An `endpoint` entity needs a known `route_id`; the others need `None`. An `unconfigured` document has no surfaces or entities.

- `validate_adapter_documentation(document, output_name=, adapter_name=, route_endpoint_ids=, plugin_ids=)` returns a canonical copy.
- To link an exposure to an entity, set `metadata["documentation_entity_id"]` and keep its other fields.
- `referenced_adapter_components(components, *schemas)` keeps only the referenced schemas. Do not attach the whole registry to each entity.
- Keep local `$ref` values. `snapshot_adapter_json` copies finite JSON only.
- DevTools needs a strict artifact endpoint for each HTTP route. WebSocket routes stay outside the HTTP client registry.

A failure raises `AdapterDocumentationError`. Its message never holds the rejected value. Do not return a fallback document.

| `code` | Why |
| --- | --- |
| `ADAPTER_DOCUMENTATION_INVALID` | Wrong keys, types, or JSON. |
| `ADAPTER_DOCUMENTATION_OWNERSHIP` | An id or name does not match its owner. |
| `ADAPTER_DOCUMENTATION_REFERENCE` | Unknown route, surface, entity, or plugin. |
| `ADAPTER_DOCUMENTATION_PROJECTION_FAILED` | `project` raised. |

## Export a native application

A builder registers an external application before the lifespan starts:

```python
register_adapter_application(  # in an adapter's builder
    owner=app, output_name=ctx.output_name, adapter_name=ctx.adapter_name,
    interface_name="example", surface_name="operator",
    target=native_app, launcher=AdapterLauncher(kind="example"),
)
```

Duplicates, an unknown output, a wrong adapter, and late registration fail. An installed package also declares the target in the `stackemic.adapter-applications` entry-point group, named `<owner-length>-<owner>.<interface>[.<export>]`; `export` is the module attribute. `register_dynamic_adapter_mount(app, mount)` and `register_dynamic_adapter_mounts` publish late ASGI mounts with unique paths.

## Follow a Factory refresh

`prepare_refresh(ctx, change)` lets an output follow a refreshable Factory in a running application. `ctx` is the new context of the output.

`change` is a frozen `FactoryRefreshChange`: `factory`, `revision`, `fingerprint`, `config`, `routes`, `factory_route_ids`, `previous_factory_route_ids`, `added`, `removed`, `updated`, and `touched` (those three). Return a `PreparedAdapterRefresh`:

| Step | Rule |
| --- | --- |
| `prepare_refresh` | Build everything, publish nothing. An exception keeps the old revision; core calls `discard()` on the swaps already prepared. |
| `commit()` | Synchronous, must not fail: plain assignments. All commits run in one block with no `await`. |
| `announce()` | Runs after the commit, for notices such as MCP `list_changed`. Errors are logged and undo nothing. |
| `discard()` | Releases a swap that was not committed. |

Return `NO_ADAPTER_REFRESH` when nothing changes. Without the override, startup with a refreshable Factory raises `TypeError`.

HTTP adapters keep a Factory's routes in a `FactoryRouteGroup(factory, routes, match=, no_match=)`, before the internal ones.

| Helper | Effect |
| --- | --- |
| `RouteGroupRefresh(app, group, routes, ctx, projection)` | Ready-made swap; keeps the live `ctx` on the app as `CONTEXT_ATTRIBUTE`. |
| `factory_route_group`, `flatten_factory_route_groups` | Find a group; yield its routes. |

## Serve a merged application

A merged application declares its MCP servers on its own output. The host publishes them on its output.

```text
child output ── server_names(output) ─▶ App(mcp=...) selects and renames
                                              │
host output  ◀── serve_merged(output, source, application=, names=)
```

Core calls both methods after the outputs of the host exist and before the application starts. `names` gives each selected server its public name; it can be empty. Resolve the declaration against the routes of the host: their names, paths, and ids differ from those of the child.

## Test an adapter

`build_conformance_app` builds your adapter against fixed routes and a recording executor, without a database.

```python title="kit.py"
from audit import AuditAdapter
from stackemic.adapters.sdk.testing import build_conformance_app

target, executor, routes = build_conformance_app(AuditAdapter())
print(target)  # executor.requests records each call
```

```text
['GET /items/{item_id}', 'POST /items', 'GET /restricted', 'GET /payload', 'GET /stream']
```

`stackemic.adapters.sdk.testing` also has `AdapterConformanceCase(adapter_factory, client_factory, supports_streaming, output_kind)`, `conformance_context`, `conformance_route_spec(s)`, and `conformance_results`. Pass `supports_streaming=False` to drop the stream route.

## Add toolbox commands

An adapter package can add `stackemic tool <group>` commands, separate from `Adapter.build`. Export plain functions in a mapping.

```python title="stackemic/adapters/audit/toolbox.py"
from stackemic.tooling.toolbox.install import InstallContext

def inspect(app: str, *, context: InstallContext, verbose: bool = False) -> int:
    """Inspect the audit surface."""
    owner = context.require(app, "audit")
    print(owner.name)
    return 0

COMMANDS = {"inspect": inspect}
```

```toml title="pyproject.toml"
[project.entry-points."stackemic.adapter_commands"]
audit = "stackemic.adapters.audit.toolbox:COMMANDS"
```

| Part of the function | Becomes |
| --- | --- |
| Keyword-only `context` | Injected. |
| Positional parameters (a default makes one optional) | Arguments. |
| Keyword-only parameters | `--kebab-case` flags; a `bool` flag needs a `bool` default. |
| `str`, `int`, `float`, `bool`, `Path`, string `Literal`, nullable | Allowed types. |
| A required final `list[str]` | Native tokens after `--`. |
| Docstring | Help. |

```bash
stackemic tool audit inspect demo --verbose   # demo: an installed app
```

The entry-point name is the `<group>`. Variadic, unannotated, or unsupported parameters, duplicate paths, and incompatible distributions fail at registration. Core's `InstallContext` owns installs: a provider never runs uv or manages credentials.

## Write a plugin

A plugin has a `name` and `build(ctx) -> PluginContribution`, as `AuditPlugin` shows. It must not create an engine, bind a second `Session`, serialize a model, or publish its own routes. A malformed contribution stops startup. A missing optional package must raise.

[Plugin contracts](../../user/10-reference/16-plugin-contracts.md) lists every `PluginContext` and `PluginContribution` field, private methods, and `PolicyPlugin`. The network fields are in [State on a node network](#state-on-a-node-network).

### Plugin options

Subclass `ConfiguredPlugin` to get typed, keyword-only options. An annotation without a default is required; `option(default_factory=...)` returns an `OptionSpec`.

```python title="options.py"
from stackemic.plugins.sdk import ConfiguredPlugin, option, plugin_options

class Audit(ConfiguredPlugin, name="audit"):
    path: str
    keep: int = 30
    tags: list = option(default_factory=list)

print(plugin_options(Audit(path="/a")))
```

```text
{'path': '/a', 'keep': 30, 'tags': []}
```

| You see (`TypeError`) | Do this |
| --- | --- |
| `Missing required option(s): path` | Pass it. |
| `Unknown option(s): nope` | Remove it. |
| `Audit instances are frozen` | Do not assign, or declare `frozen=False`. |
| `Mutable default for option 'tags' is not allowed; use option(default_factory=...)` | Use `default_factory`. |

`validate_options()` runs after values are set. A `config` option can be positional. `ConfiguredRecord` is the nameless base.

### Discovery and identity

| Name | Use |
| --- | --- |
| `plugin_provider(identity=, scopes=("app", "stack"), reason=)` | Decorates a factory in the `stackemic.plugins` entry-point group (`PLUGIN_ENTRY_POINT_GROUP`). See [Plugin contracts](../../user/10-reference/16-plugin-contracts.md). |
| `discover_plugin_providers()` | `PluginProvider(metadata, factory)` records; `create()` gives a fresh plugin, or `None` if it needs configuration. |
| `PluginProviderMetadata` | `identity`, `entry_point`, `distribution`, `version`, `scopes`, `reason` |
| `PluginState` | `identity`, `scope`, `status`, `source`, `plugin`, `distribution`, `entry_point`, `reason`. `PluginStateStatus`: `installed`, `selected`, `disabled`, `configuration-required`, `ready`, `failed` |
| `plugin_usage(...)`, `record_plugin_usage(...)` | Record a `PluginUsage(plugin, kind, scope, source_location, owner, details)` on a declaration. |
| `plugin_identity`, `is_plugin_instance` | The `name`; protocol check. |
| `plugin_configuration_fingerprint`, `to_option_payload` | Hash of the options; their JSON form. |
| `PluginConfigurationError` | Invalid plugin selection. |
| `DataScope` | `"local"`, `"owner"`, `"multi_writer"` |

### Requirements

A `Requirement` names one part of the application that the owner needs. A plugin puts it in
`PluginContribution(requirements=...)`, an Orbit in `Orbit(requirements=...)`.

```python
from stackemic.plugins.sdk import Requirement

Requirement(kind="orbit", name="git", reason="Reports read the commit log")
```

| `kind` | Checked |
| --- | --- |
| `adapter`, `plugin`, `orbit` | Before the application is configured. |
| `runtime_capability` | After the application is configured. |

A missing part stops the start with `Requirement missing for Orbit 'reports': orbit='git'.` and
the reason. With `required=False`, the absence is accepted.

## Write an Orbit that works in a folder

`WorkspaceOrbit` is the base of the packaged Orbits. Write one synchronous client, give it an
async form with `threaded`, and name both in an Orbit.

```python title="notes_orbit.py"
from pathlib import Path

from stackemic.orbits import OrbitClient, WorkspaceOrbit, WorkspaceRoot, threaded

class SyncNoteClient:
    def __init__(self, workspace: Path) -> None:
        self.workspace = WorkspaceRoot(workspace)

    def read(self, name: str) -> str:
        """Return the text of one note."""
        path = self.workspace.resolve(name)
        if not self.workspace.contains(path):
            raise ValueError(f"The note is outside the workspace: {name}")
        return path.read_text(encoding="utf-8")

class NoteClient(OrbitClient[SyncNoteClient]):
    def __init__(self, workspace: Path) -> None:
        super().__init__(SyncNoteClient(workspace))

    read = threaded(SyncNoteClient.read)

class Notes(WorkspaceOrbit):
    client_type = NoteClient

    def __init__(self, workspace=None) -> None:
        super().__init__("notes", workspace=workspace)

    def client(self, root: Path, app=None) -> NoteClient:
        return NoteClient(root)
```

With `orbits=[Notes()]`, an endpoint calls `await self.ctx.orbits.notes.read("todo.txt")`, or
`self.ctx.orbits.notes.sync.read("todo.txt")` without `async`.

- The client is made at the first call of a request, in the folder that `workspace` gives.
- A cancelled request sets `cancellation_requested()`. A long synchronous loop must check it.
- `RequiredProgram("git")` in `plugins=` keeps the application not ready while a program is missing.
- A client method cannot be named `at`, `get`, `items`, `keys`, or another method of a mapping.
- `self.ctx.orbits.notes.at(folder)` calls `client(root, app)` with `root` as the resolved,
  existing folder. A relative folder starts at the workspace of the request.

## State on a node network

Without a network, tables are local and hooks and tasks run.

### Tables

`PluginTable(table, network=None)` takes a SQLAlchemy `Table`.

| `network` | Meaning |
| --- | --- |
| `None` | Follows the application: local for `Network(scope="local")`, `multi_writer` for `Network(scope="network")`. |
| `"local"` | Rows stay on the node. |
| `"owner"` | The owner of a row writes it; other nodes get copies. |
| `"multi_writer"` | Any node writes any row. The last writer wins, column by column. |

Development bootstrap creates plugin tables; production adds them to migrations. An `owner` or `multi_writer` table needs the single string primary key `id`, else startup raises `NetworkConfigError`. Two different tables with one name raise `ValueError`.

### Row helpers

Write the rows of a plugin table with the helpers of `stackemic.runtime.state_rows`. Raw
statements are invisible to hooks and other nodes. The request transaction commits.

```text
insert_row(session, table, values, *, tenant=None)          # values holds "id"
update_row(session, table, row_id, values, *, tenant=None)  # given columns only
delete_row(session, table, row_id, *, tenant=None)
```

### Change hooks

`ChangeHook(run, tables=None)` calls `run(change)`. `tables` limits it to some table names; an empty tuple raises `ValueError`.

| `RowChange` field | Value |
| --- | --- |
| `table`, `row_id`, `operation` | Table, primary key as a string, `insert`, `update`, or `delete`. |
| `origin`, `node_id` | `local` with `None`, or `remote` with the node that made it. |

Hooks get local ORM and row-helper writes after commit, and remote changes after they apply.

- A hook gets each change at least once, also possibly one that a savepoint rolled back or that an `owner` table later discarded. Make it idempotent.
- A hook is synchronous, fast, and thread safe. Hand slow work to a task.
- An exception is logged; other hooks and the commit continue.

Changes also reach the live topic `tables.<table name>`; `api.live.publish(topic, key=..., data=...)` publishes your own. See [Streaming and WebSockets](../../user/06-capabilities/09-streaming-and-websockets.md).

### Network tasks

`NetworkTask(name, run, permission=None, scope=None, ttl_seconds=30.0)` runs under the lease `network.<name>`.

| Option | Rule |
| --- | --- |
| `name` | Matches `^[a-z0-9][a-z0-9._-]{0,62}$`, unique across plugins. |
| `run` | Async function that takes the `Lease` and returns when `lease.lost` is set. |
| `permission` | Only nodes whose certificate holds it run the task. `None`: every node. |
| `scope` | `"local"`: one per node. `"network"`: one in the network, leased by the admin node. `None`: follows the application. |
| `ttl_seconds` | At least `1.0`. A waiting node retries, and the holder renews, every third of it. |

A lost lease sets `lease.lost`; the task is cancelled after `shutdown_timeout_seconds`. Without the admin node, a `network` task pauses but never runs twice. Make a repeat harmless. See [Network tasks and leases](../../user/06-capabilities/17-network-tasks-and-leases.md).

### Forwarded headers

Peer calls drop request headers. `forwarded_headers=("Idempotency-Key",)` forwards these names (case-insensitive, 1 to 64 letters, digits, or hyphens) to `self.request.headers` on the peer. The receiver accepts only names that its own plugins list, at most 16 headers of 1024 characters; others raise `ProtocolError`.

## Write a backend

### Vector backend

Pass a `VectorBackendProvider` as `Stackemic(vectors=...)`. `stackemic-lancedb` and `stackemic-sqlite-vectors` implement it.

| Member | Contract |
| --- | --- |
| `name` | Backend name. |
| `build_vector_backend(*, files)` | Returns a `VectorBackend`, or `VectorBackendBuildResult(backend, metadata={})`. |
| `vector_backend_config()` | Mapping that describes the configuration. |
| `await check_vector_readiness(app)` | `bool` or `(bool, code)`. |

A `VectorBackend` (`stackemic.vectors.backend`) implements `create_index`, `delete_index`, `list_indexes`, `get_index_info`, `ensure_fts_index`, `ensure_filter_indexes`, `optimize_index`, `upsert_vectors`, `delete_vectors`, `scan_rows`, `query`, and `query_many`. It raises the `VectorError` subclasses of the same module.

### Database adapter

For adapter authors: Stackemic runs only a backend named `sqlite`; applications use `SQLite(...)`.

```text
DatabaseAdapter      name, build(ctx=None), close(), resolve_capabilities(),
                     check_readiness(), classify_error(error)
DatabaseContext      app_name, mode, project_root
DatabaseBuildResult  session_factory, db_url, engine, session_local,
                     backend_name, capabilities, schema, context=None
DatabaseReadiness    ready, details
DatabaseCapabilities backend, constraints, indexes, alter_constraint,
                     constraint_changes_require_table_rebuild,
                     transactional_ddl
ConstraintCapabilities  primary_key, not_null, unique, check, foreign_key,
                        named, composite
IndexCapabilities    unique, composite, partial, expression
SchemaAdapter        name, capabilities, check_integrity()
IntegrityReport      foreign_key_violations, integrity_messages, ok
ForeignKeyViolation  table_name, row_id, parent_table, foreign_key_index
SchemaInspection     database_location, database_issue, is_current
DatabaseInspectionIssue  code (database_missing | database_unavailable),
                         location, details
DatabaseError        code, message, constraint
SchemaOperationError raised for an unsafe schema operation
```

`database=` raises `TypeError` for a wrong protocol or backend name, or mismatched capabilities.

### Peer transport

`Network(transport=...)` takes any `PeerTransportProvider` of `stackemic.mesh`; `is_peer_transport_provider` checks `name` and `bind`. `stackemic/mesh/local.py` is a reference implementation.

```text
PeerTransportProvider  name, await bind(secret_key=, alpns=) -> PeerEndpoint
PeerEndpoint     node_id, address(), await connect(address, alpn),
                 await accept(), await close()
PeerConnection   remote_node_id, alpn, path(), rtt_ms(), await open_stream(),
                 await accept_stream(), await close(code, reason),
                 await wait_closed()
PeerStream       await send(data), await finish(), await read(limit),
                 await read_exact(size), await reset(code), await stop(code)
PeerAddress      node_id (64 lowercase hex), relay_url,
                 direct_addresses (IP:port)
```

### TypeScript client plugin

A `StackemicClientPlugin` from `@lunisticai/stackemic/sdk` adds values to a generated client.

| Property | Content |
| --- | --- |
| `name` | Required, unique. |
| `create({artifacts, client})` | Required. Returns the plugin value or `undefined`. |
| `generatedImport` | `{module, exportName, arguments?}`, JSON arguments. Required in a generated module (Vite or `--emit-module`). |
| `generation` | `{exports, resultType: {module, exportName, typeArguments}}`; type arguments are `endpointMap`, `schemas`. |
| `validateArtifacts(artifacts)` | Optional check. |

Duplicate names or exports, and collisions with client or stack members, throw.

For startup errors, see [Author extensions](01-author-extensions.md). Next: [FastMCP Adapter](03-fastmcp.md).
