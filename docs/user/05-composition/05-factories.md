# Factories and Artefacts

A `Factory` creates classes, tables, and endpoints from data loaded before the application
starts. Use it when a catalog decides which resources exist. For a fixed
set, use [Hybrid Stacks](03-hybrid-stacks.md).

```text
load() ──▶ data ──▶ class body of the Factory ──▶ one class per item
                    (for item in data.items:)     tables, endpoints
```

## Build resources from a catalog

`load()` returns the object that the class body reads as `data`. An `Artefact(Model)` class inside a
`for` loop is a template: Stackemic creates one class per item. It is not a row in a table.

`load()` runs before the database and requests exist, so it cannot use `Session` or an adapter. Return
the same data for the same catalog state.

Name the loop variable as the singular of the collection (`data.plugins`: `plugin`), or the nested class
raises `NameError`.

Register the class with `Stackemic(..., factories=[FactoryClass])`. A Factory in `stacks=[...]` raises
`TypeError`.

The `Workspace` endpoint selects the generated `Plugin` class with `where()`.

```python title="app.py"
from types import SimpleNamespace

from stackemic import Artefact, BaseModel, Factory, POST, Stack, Stackemic
from stackemic.databases import SQLite

class WorkspaceFactory(Factory):
    tag = "workspace"

    def load(self):
        return SimpleNamespace(
            plugins=[SimpleNamespace(provider="catalog", external_id="item-42")]
        )

    for plugin in data.plugins:
        class Plugin(Artefact(BaseModel)):
            __name__ = "Plugin"
            __tablename__ = "workspace_plugins"
            provider: str = plugin.provider
            external_id: str = plugin.external_id

            @POST
            def activate(self):
                return {
                    "provider": plugin.provider,
                    "external_id": plugin.external_id,
                }

class Workspace(Stack(BaseModel)):
    __tablename__ = "workspaces"

    @POST
    def run(self, external_id: str = "item-42"):
        return WorkspaceFactory.Plugin.where(
            provider="catalog", external_id=external_id
        ).activate(self)

api = Stackemic(
    "workspace-demo",
    stacks=[Workspace],
    factories=[WorkspaceFactory],
    database=SQLite("workspace.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

```python title="call.py"
from app import app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    reply = client.post("/workspaces/run", json={})
    print(reply.status_code, reply.json())
    reply = client.post("/workspaces/run", json={"external_id": "missing"})
    print(reply.status_code, reply.json()["detail"]["code"])
```

`uv run python call.py` prints, besides the logs:

```text
201 {'provider': 'catalog', 'external_id': 'item-42'}
500 stackemic_error
```

To serve the application, create a project and save `app.py` in it:

```bash
mkdir workspace-demo
cd workspace-demo
uv init --python 3.12
uv add "stackemic[starlette]"
uv run stackemic migrate init --app app:app   # writes alembic.ini and migrations/
uv run stackemic run app:app                  # development builds the tables
```

Stop it. The first revision needs those tables, so record it now:

```bash
uv run alembic revision --autogenerate -m "initial schema"
uv run alembic stamp heads
uv run stackemic run app:app --reload
```

See [Schema Lifecycle](../09-operate/05-schema-lifecycle.md).

## Declare what each class contains



| Factory member | Default | Effect |
| --- | --- | --- |
| `load(self)` or `load(self, ctx)` | returns `None` | The source data. `ctx` is the static composition context. |
| `tag` | `None` | A label in the Factory manifest. |
| `hotswap=True` | `False` | Tracks the generated tables (see below). |
| `refreshable=True` | `False` | Reloads endpoints at run time (see below). |





| `Artefact(...)` argument | Default | Effect |
| --- | --- | --- |
| `primary` | required | A model, a `VectorModel`, a `Stack` class, or `dynamic(...)`. |
| `*items` | none | More models and companions, as in `Stack(...)`. |
| `parents`, `constellations`, `plugins` | `()` | As in `Stack(...)`. |
| `namespace_collision_policy` | `"error"` | `"error"`, `"fallback"` (rename), or `"skip"`. |
| `hotswap` | `False` | Also a class keyword. Needs `hotswap=True` on the Factory. |



A `Stack` as `primary` accepts no extra items (`TypeError`).

A class without `__tablename__` has endpoints only. Add this to `WorkspaceFactory`, and `GET` to
the import:

```python
    for plugin in data.plugins:

        class Report(Artefact(BaseModel)):
            __name__ = f"{plugin.provider}Report"
            __route__ = f"reports/{plugin.external_id}"

            @GET
            def title(self):
                return {"title": plugin.external_id}
```

`GET /reports/item-42/title` answers `{"title": "item-42"}`.



| In the template | In the generated class |
| --- | --- |
| `__tablename__`, `__route__`, `__tenant_key__`, `__indexes__`, policies such as `__auth__` | Kept, with captured values |
| Fields, endpoints, jobs, network tasks, watched methods | Kept. Those in a loop inside the class repeat. |
| Helper methods, constants, the docstring | Kept |
| `__slots__`, `__table__`, `__mapper__`, or a value that cannot render | `FactoryExpansionError` |



## Select a generated class

`ArtefactClass.where(**filters).method(self, ...)` calls an endpoint of the class with those
captured values. It does not query or create a row.

Endpoint `self` is an `EndpointContext`, not a model instance. Pass it into the call.

A selector is an annotated field except `id`. Its value comes from the class body, the innermost loop
item, or one outer item, in that order.



| You see | Why |
| --- | --- |
| `TypeError: where() filter 'name' is not a field on Plugin. Valid filters: external_id, provider` | Unknown filter. |
| `found no generated artefact stack matching filters` | No class has these values. |
| `found 2 generated artefact stacks matching filters ... Refine` | Add a filter. |
| `cannot filter on 'x' because it is persisted row data` | The field has no captured value. |
| `where() requires an active endpoint context` | The call is outside a request. |
| `Ambiguous selector 'x'` at startup | Two outer loop items have `x`. Set it in the class. |



## Type endpoint inputs from source data

A captured value can be a parameter type: `body: op.model`. HTTP and MCP publish each model's
schema.

```python
# from pydantic import create_model
class HostOperations(Factory):
    def load(self):
        return SimpleNamespace(ops=[
            SimpleNamespace(name="tabs_open", model=create_model("Open", surface=(str, ...))),
            SimpleNamespace(name="tabs_close", model=create_model("Close", label=(str, ...))),
        ])

    for op in data.ops:

        class Operation(Artefact(BaseModel)):
            __name__ = op.name

            @POST
            def call(self, body: op.model):
                return body.model_dump()
```

With `factories=[HostOperations]`, each route checks its own model:

```text
POST /tabs_open/call   {"body": {"surface": "a"}}  ->  201 {"surface": "a"}
POST /tabs_close/call  {"body": {"surface": "a"}}  ->  422
```

Captured values replace annotations and parameter defaults, also in tuples, lists, and dicts. Other
string defaults, such as `"id={op}"`, stay as written. A missing value fails expansion.

To wrap a captured type, write a string annotation: `body: "Optional[op.model]"`. It needs attribute
access on the item, and a missing value fails when Stackemic builds the endpoint schema.

## Import endpoints from a file

`dynamic(path, export=None, optional=False)` loads a `Stack` class from a Python file, one per item:

```python title="plugins/alpha.py"
from stackemic import GET, BaseModel, Stack

class Tool(Stack(BaseModel)):
    @GET
    def ping(self):
        return {"pong": True}
```

```python
# from stackemic import Artefact, Factory, dynamic
class Tools(Factory):
    def load(self):
        return SimpleNamespace(tools=[SimpleNamespace(slug="alpha"), SimpleNamespace(slug="beta")])

    for tool in data.tools:

        class Runtime(Artefact(dynamic("plugins/{tool.slug}.py", optional=True))):
            __route__ = f"tools/{tool.slug}"
```

There is no `plugins/beta.py`, so the only route is `GET /tools/alpha/ping`, which answers
`{"pong": true}`.



| `dynamic()` argument | Default | Effect |
| --- | --- | --- |
| `path` | required | Template string. A relative path starts at the folder of the Factory's file. |
| `export` | `None` | Class name. `None` needs exactly one public `Stack` class in the file. |
| `optional` | `False` | `True` skips a missing file. |



Stackemic runs an unchanged file once per process and keeps 128 file versions. The imported class must
have no table. Put `__tablename__` on the Artefact class instead. Outside a
Factory body, the call raises `Artefact(dynamic(...)) is only valid inside a Factory body.`

## Generate vector resources

`Artefact(VectorModel)` uses the same Factory. There is no separate vector Factory.

A fragment: `ChunkVector` is your vector model ([Add vector retrieval](../06-capabilities/04-vectors.md)) with
`__tablename__ = "{main}_chunks"`. This Factory creates the table `docs_chunks`.

```python
class KnowledgeFactory(Factory):
    def load(self):
        return SimpleNamespace(collections=[SimpleNamespace(slug="docs")])

    for collection in data.collections:

        class DocChunk(Artefact(ChunkVector)):
            __tablename__ = f"{collection.slug}_chunks"
```

The rows of a generated vector class live in the vector backend, so Alembic autogenerate proposes
no SQL table for it.

## Refresh a Factory in a running application

With `refreshable=True`, a Factory rebuilds its endpoints while the application runs.

```python title="verify_refresh.py"
import asyncio
from types import SimpleNamespace

from stackemic import GET, BaseModel, Factory, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.runtime import FactoryRefreshFailed
from starlette.testclient import TestClient

CATALOG = ["alpha"]

class HostOperations(Factory, refreshable=True):
    def load(self):
        if not CATALOG:
            raise RuntimeError("catalog unavailable")
        return SimpleNamespace(slugs=list(CATALOG))

    for slug in data.slugs:

        class Operation(Stack(BaseModel)):
            __name__ = f"{slug}Operation"

            @GET("", auth=False)
            def read(self):
                return {"operation": slug}

api = Stackemic(
    "host",
    factories=[HostOperations],
    database=SQLite(),
    mode="dev",
    schema_management={"mode": "bootstrap"},
)

with TestClient(api.app) as client:
    CATALOG.append("beta")
    changed = asyncio.run(api.factories.refresh(HostOperations))
    print(changed.changed, changed.revision, len(changed.added))
    print(client.get("/betaoperation").json())

    CATALOG.clear()
    try:
        asyncio.run(api.factories.refresh(HostOperations))
    except FactoryRefreshFailed as exc:
        print(exc.code, exc.previous_revision)
    print(client.get("/betaoperation").status_code)

print("Factory refresh verified")
```

```text
True 2 1
{'operation': 'beta'}
factory_refresh_failed 2
200
Factory refresh verified
```

`refresh` runs `load()` again and compares the fingerprint of the generated route graph. Refreshes run
one at a time.

| Call | Result |
| --- | --- |
| `await self.factories.refresh(F)` in an endpoint, or `await app.factories.refresh(F)` (`app`: the `Stackemic` object) | `FactoryRefreshReceipt`: `factory`, `revision` (1 at boot), `fingerprint`, `changed`, and route ids in `added`, `removed`, `updated` |
| `app.factories.revision(F)` | `FactoryRevision`: `factory`, `revision`, `fingerprint` |
| Unchanged fingerprint | `changed=False`, same revision |
| Changed fingerprint | HTTP, MCP servers, CLI applications, and WebMCP surfaces change in one step |
| Failure before that step | `FactoryRefreshFailed` (`factory_refresh_failed`) with `previous_revision`, `previous_fingerprint`, `reason`. The previous revision stays active. |

A running request keeps its route. Refreshable routes match last. Both exceptions are in
`stackemic.runtime`.

After a change, MCP sessions receive `list_changed` notifications; stateless clients see it at their
next list. OpenAPI and Swagger regenerate when DevTools runtime artifacts are on.

A CLI worker expands the Factory from the application's `load()` data. A worker that cannot reproduce
the revision raises `FactoryRevisionMismatch` (`factory_revision_mismatch`,
exit code 70): the surfaces depend on state outside `load()`, or the worker runs other code. A retry
does not help.

To publish Factory routes on an MCP server, Typer application, or WebMCP surface, select
`"<Factory>.*"`. This works for every Factory, refreshable or not. An MCP server needs
`FastMCPAdapter()` in `adapters`:

```python
mcp = api.fastmcp.server("host", endpoints=["Workspace.run", "HostOperations.*"])
```

It follows each refresh. Use `module.qualname` when two Factories share a name. An exact
selector, or a `common` or `extend` entry, that names a Factory route fails the refresh that removes
the route.

Stackemic rejects a refreshable Factory that:

- uses `hotswap=True`, generates SQL or vector tables, or generates nested bundles (Orbits);
- generates stacks with jobs, network tasks, `@watch` methods, or stack plugins (application plugins
  apply);
- generates WebSocket routes, idempotent endpoints, or endpoints with autostart services or file
  watchers;
- is generated by an Orbit or another Factory, or belongs to an application that another application
  composes;
- has endpoints with `Network(expose=...)`.

At startup, `load()` data must pickle and every adapter must support refresh.

## Track and remove generated tables

`hotswap=True` on a Factory records each generated table, to list it and to drop
it later. Without it, `self.hotswaps` raises `RuntimeError`.

```python title="tables.py"
import sys
from types import SimpleNamespace

from stackemic import GET, Artefact, BaseModel, Factory, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient

class Regions(Factory, hotswap=True):
    def load(self):
        return SimpleNamespace(regions=[SimpleNamespace(slug=name) for name in sys.argv[1:]])

    for region in data.regions:

        class Orders(Artefact(BaseModel)):
            __name__ = f"Orders_{region.slug}"
            __tablename__ = f"orders_{region.slug}"
            slug: str = region.slug

class Tables(Stack(BaseModel)):
    @GET
    def show(self):
        return {row["table_name"]: row["state"] for row in self.hotswaps.list()}

api = Stackemic(
    "shop",
    stacks=[Tables],
    factories=[Regions],
    database=SQLite("shop.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)

with LifespanTestClient(api.app) as client:
    print(client.get("/tables/show").json())
```

Run it with two regions, then with one. The second run marks the missing table `retired`:

```text
$ uv run python tables.py eu us
{'orders_eu': 'active', 'orders_us': 'active'}
$ uv run python tables.py eu
{'orders_eu': 'active', 'orders_us': 'retired'}
```

| Call | Effect |
| --- | --- |
| `self.hotswaps.list()` | All records: `table_name`, `factory_name`, `artefact_name`, `selectors`, `fingerprint`, `state` (`active`, `retired`), `source_kind`, `source`, `first_seen`, `last_seen`, `retired_at`, `cleanup_after_days` (30), `dependencies` |
| `self.hotswaps.find(table_name=...)` | Filters by record fields, such as `factory_name` or `state`. It ignores unknown keys, so `find(slug="eu")` returns every record. |
| `self.hotswaps.import_factory(F)` | Writes the records of the assembled application again and returns their count. It does not call `load()`. `ValueError` for an unknown or non-hotswap Factory. |
| `self.hotswaps.delete("table")` | Drops the table and its record. Check its state first. On SQLite, see below. |
| `self.hotswaps.cleanup_expired()` | Drops tables retired for 30 days that have no dependents. Returns the count. |

The fingerprint of a template class is its class name,
not its schema. For `dynamic()` it covers the file and the class shape, and a change only updates the
record. Refresh never changes tables.

Orbit-producing factories cannot use the hotswap path at all.

## Limits and failures

| You see | Why | Do this |
| --- | --- | --- |
| `Factory generated duplicate stack 'X'.` | Two items give one class name. | Put a unique value in `__name__`. |
| `Dynamic import for template 'X' failed (path=..., rule=...)` | `file-exists`, `export-selection`, `dynamic-import`, or `table-less-required`. | Fix the file, or set `export`. |
| `Cannot reconnect hotswap table 'x': fingerprint changed` | Same table, other class name. | Keep the class name. |
| `Cannot delete hotswap table 'x': active hotswap tables [...] depend on it.` | A foreign key or recorded dependency. | Remove the dependents first. |
| `503 database_busy` from `delete()`, or `cleanup_expired()` with several expired tables, on SQLite | The drop uses a second connection, which SQLite locks. A cleanup can drop one table and keep its record. | Drop the table with a migration, then call `delete()` for the record. |

## Related subjects

[Orbits](05-orbits.md): a Factory that generates bundles.
