# Application Composition

`Stackemic(..., apps=[...])` runs complete applications behind one root application and one port. Use it when a part needs its own policies, lifecycle, or name. To share only stacks and plugins, use [Orbits](05-orbits.md).

## Compose two applications

Each child is a `Stackemic(...)` instance with its own database. A child joins the root by default (`merge`). `App(audit, mode="preserve")` keeps it separate. Here the root writes in both children, then fails on request.

```python title="app.py"
from stackemic import GET, POST, App, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import ConflictError

class Reservation(Stack(BaseModel)):
    __tablename__ = "reservations"

    sku: str

    @POST(auth=False)
    def reserve(self, sku: str):
        Session.add(Reservation(sku=sku))
        return sku

    @GET(auth=False)
    def total(self) -> int:
        return Session.query(Reservation).count()

class Entry(Stack(BaseModel)):
    __tablename__ = "entries"

    text: str

    @POST(auth=False)
    def write(self, text: str):
        Session.add(Entry(text=text))
        return text

    @GET(auth=False)
    def total(self) -> int:
        return Session.query(Entry).count()

class Shop(Stack(BaseModel)):
    @POST(auth=False)
    def checkout(self, sku: str, paid: bool):
        self.apps.stock.stack(Reservation).reserve(sku=sku)
        self.apps.audit.stack(Entry).write(text=f"checkout {sku}")
        if not paid:
            raise ConflictError("payment refused")
        return "done"

stock = Stackemic("stock", stacks=[Reservation], database=SQLite("stock.db"), mode="dev")
audit = Stackemic("audit", stacks=[Entry], database=SQLite("audit.db"), mode="dev")

api = Stackemic(
    "shop",
    stacks=[Shop],
    apps=[stock, App(audit, mode="preserve")],
    database=SQLite("shop.db"),
    mode="dev",
)
```

```python title="call.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import api

with LifespanTestClient(api.app) as client:
    response = client.post("/shop/checkout", json={"sku": "mug", "paid": False})
    print(response.status_code)
    print("stock:", client.get("/apps/stock/reservations/total").json())
    print("audit:", client.get("/apps/audit/entries/total").json())
```

```text title="python call.py"
409
stock: 0
audit: 1
```

The failure rolls back the merged write, not the preserved one.

## Choose merge or preserve

The diagram shows where each part writes.

```text
one process, one port
┌──────────────────────────────────────────────┐
│ shop (root)                                  │
│ ├─ Shop                  ─┐                  │
│ ├─ /apps/stock (merge)   ─┴──▶ shop.db       │
│ └─ /apps/audit (preserve) ───▶ audit.db      │
└──────────────────────────────────────────────┘
```

**A merged child puts its tables in the root database.** `stock.db` belongs to `stock` when it runs alone. The merged runtime does not use it.



| Subject | `merge` | `preserve` |
| --- | --- | --- |
| HTTP path | `/apps/<name>` after the root `prefix` | `/apps/<name>` |
| MCP servers | The root serves them at its own MCP path | The child serves them below its path |
| Database, `Session`, adapters, executor | The root's | The child's |
| `vectors=`, `embeddings=` | The child's. The root's are not visible to its routes. | The child's |
| Call from a root endpoint | Joins the root transaction | Separate transaction. A root rollback does not undo it. |
| Policies, events, audit, error mapping, plugins | The child's (plugins cloned), plus some of the root's | The child's only |
| Idempotency records | Root transaction, under the child's name | The child's database |
| Project key | The root's | The child's, and it must differ from the root's |
| `on_start`, `on_stop` | Root lifespan: child start hooks first, child stop hooks last | The child's own lifespan |



Choose by the transaction that you need. For writes across a preserved boundary, use an outbox, a saga, or compensation.

In `preserve` mode, the root starts each child lifespan once and closes the children in reverse order. A child that fails to start stops the root startup. Hook reasons are in [Runtime Bootstrap](../09-operate/06-bootstrap.md).

### Settings that a merged child loses

The root owns `prefix`, `max_body_bytes`, `cors`, `debug_errors`, `seeds`, `seed_on_startup`, `seed_profile`, `jobs`, `network`, and `files`. The child keeps them for standalone use. In the merged application they have no effect, and each child that sets one raises a `UserWarning` that names them. Set them on the root, or preserve the child.

- A merged child with `jobs=` or `network=` needs the same option on the root. Otherwise construction raises `ValueError`.
- Merged jobs run on the root's job runtime. Other nodes reach merged endpoints only through the root's `Network(expose=...)`.
- Declare `vectors=` and `embeddings=` on the child that uses them. The root does not start or stop a merged child's embedders: a model loads on the first call, and `warm_on_start` has no effect.

## Declare the child applications



| Argument of the root | Values | Default | Effect |
| --- | --- | --- | --- |
| `apps=[...]` | `App` objects, or built `Stackemic` instances | None | The child applications. A plain instance is `App(instance)`. |



`App(application, ...)` holds the options that the root gives to one child:



| `App` option | Values | Default | Effect |
| --- | --- | --- | --- |
| `mode` | `"merge"`, `"preserve"` | `"merge"` | How the child runs |
| `path` | For example `"/billing"`; `"/"` in `merge` mode only | `/apps/<name>` | Where the routes of the child start |
| `prefix` | For example `"Billing"`, `merge` mode only | No prefix | Renames the public names of the child |
| `mcp` | `True`, `False`, or a mapping of server names, `merge` mode only | `True` | Which MCP servers of the child the root serves |



```text
App(billing, path="/billing", prefix="Billing", mcp={"agent": "billing-agent"})
             │                │                 └─ MCP    /mcp/billing-agent
             │                └─ names  BillingWorkspaces, BillingWorkspacesStack
             └─ URL    <root prefix>/billing/workspaces
```

- A path starts with `/`. Each segment starts with a letter or a digit and holds only letters, digits, `.`, `_`, `~`, and `-`. Another value raises `ValueError`.
- Nested merges add their paths. Two merged children can share a path when their routes differ. Two preserved children cannot, and neither path can be below the other.

- A child name is its `project_key`. It matches `^[a-z][a-z0-9_-]*$` and is not `get`, `items`, `keys`, or `values`.
- The root needs no `stacks` when its children are its only content.
- For local file databases, set `mode="dev"` on each child and on the root. Without a mode, an application only verifies the schema.

### Ship an application as a library

Subclass `App`. The constructor builds the application from its own arguments and passes the options of the root on. `on_attach` runs one time, when the root is built.

```python title="library.py"
from stackemic import GET, App, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite

class Greeting(Stack(BaseModel)):
    @GET("say", auth=False)
    def say(self):
        return {"text": self.ctx["text"]}

class Greeter(App):
    def __init__(self, text: str = "Hello", **options):
        application = Stackemic(
            "greeter", stacks=[Greeting], database=SQLite(), mode="dev", ctx={"text": text}
        )
        super().__init__(application, **options)

    def on_attach(self, host):
        print("attached to", host.name)

api = Stackemic("site", apps=[Greeter("Welcome", path="/greeter")], database=SQLite(), mode="dev")
print([route.path for route in api.config.routes])
```

```text title="python library.py"
attached to site
['/greeter/greeting/say']
```

`apps=[Greeter]` also works, because every argument of `Greeter` has a default.

### Serve the MCP servers of a merged child

The root needs its own `FastMCPAdapter()`. It then serves each server that the child declared before the root was built. Selectors, tool names, and the `access` of the server stay those of the child. The policies of the root still apply to each call.



| `mcp` | A child that declares `agent` and `admin` |
| --- | --- |
| `True` | `/mcp/agent` and `/mcp/admin` |
| `{"agent": "billing-agent"}` | `/mcp/billing-agent` and `/mcp/admin` |
| `{"admin": False}` | `/mcp/agent` |
| `False` | None |



The startup report names the child of each server. Check that list: these servers answer on the public port of the root. See [FastMCP](../08-adapters/03-fastmcp.md).

## Call a child from Python

In an endpoint, use `self.apps.<name>.stack(...)`, or `astack(...)` in async code. Outside a request, use `api.apps.<name>`. A call carries no identity, so a route without `auth=False` refuses it, with or without an `Auth` plugin.

Add to `Reservation`, and import `STREAM` from `stackemic`:

```python
    @GET
    def skus(self):
        return [row.sku for row in Session.query(Reservation)]

    @STREAM
    @GET
    async def watch(self):
        for row in Session.query(Reservation):
            yield row.sku
```

```python title="call_python.py"
import asyncio
from types import SimpleNamespace

from stackemic.errors import PermissionDeniedError

from app import Reservation, api

worker = SimpleNamespace(id="worker")

async def main():
    async with api.app.router.lifespan_context(api.app):
        anonymous = api.apps.stock.astack(Reservation)
        try:
            await anonymous.skus()
        except PermissionDeniedError as error:
            print("refused:", error)

        stock = api.apps.stock.astack(Reservation, principal=worker)
        await stock.reserve(sku="mug")
        print(await stock.skus())
        async for sku in await stock.watch():
            print("stream:", sku)

asyncio.run(main())
```

```text title="python call_python.py"
refused: Authentication required
['mug']
stream: mug
```

- `principal=` works for both modes. The child's auth policies and permission checks read it as `request.state.user`.
- In a root endpoint, the request user does not carry over. Pass `principal=self.current_user`, or a service identity when the child acts for the application.
- A direct call needs an active lifespan: a server, `LifespanTestClient(api.app)`, or the block above.
- A stream yields its values. A failure after the first item raises the typed error.

## Control who can call a merged route

A preserved child keeps its own access rules. In a merged child, `auth=False` stays public unless the root author requires a caller in `policy_defaults`. The built-in default and an `Auth` plugin on the root do not close it.



| Root | Child route | Anonymous call |
| --- | --- | --- |
| No `auth` in `policy_defaults` | `@GET(auth=False)` | 200 |
| `Auth` plugin, no `auth` in `policy_defaults` | `@GET(auth=False)` | 200 |
| `policy_defaults={"auth": {"required": True}}` | `@GET(auth=False)` | 403, and the startup report counts it |
| No `auth` in `policy_defaults` | No `auth`, but the child opens its routes with its own `policy_defaults` | 403 |



A child cannot open all its routes under a root that did not choose it. Check each `auth=False` route before you merge a child: it answers on the public port.

### What the root adds to merged routes



| Declared on the root | On a merged route |
| --- | --- |
| Auth, validation, and rate limit in `policy_defaults` or policy callbacks | Run after the child's. They add restrictions. |
| `events_policy` | Runs after the child's |
| Handler wrappers and middleware of root plugins | Wrap the child's |
| `PolicyPlugin` instances and other root policies | Do not run |



Put a guard that must cover a child in one of those policies, or in the child.

Permissions are the exception: root `policy_defaults` permissions join the child's list, and any one of them is enough. Do not use them to narrow a child permission.

A root `auth_policy` sees which application owns a route. It runs on routes that require a caller. `spec.application_id` is the child name, and `None` on root routes:

```python title="app.py: add above api, then pass auth_policy=refuse_stock"
from stackemic.errors import PermissionDeniedError

def refuse_stock(spec, request, config):
    if spec.application_id == "stock":
        raise PermissionDeniedError("Stock is not served here")
```

A call to `skus()` with `principal=worker` then raises `PermissionDeniedError: Stock is not served here`.

The root checks one access model: it adds the `Access` of each merged child to its own. Permission names and the requirements of each permission add up. One role with different permissions in two applications raises an `AccessError` that names the application.

## Give equal class names a prefix

A merged child shares schema names, client exports, MCP names, and CLI names with its root. A path does not change these names. Two `Workspaces` classes that both define `size` stop the startup:

```text
RuntimeError: runtime cache generation failed: Endpoint id 'Workspaces_size'
names two routes: GET /workspaces/size of 'main.Workspaces' in the root
application, and GET /apps/billing/workspaces/size of 'billing.Workspaces'
in application 'billing'. Rename one class or method, or give the public
names of a merged application a prefix:
apps=[App(..., prefix="Prefix")] for 'billing'.
```

Write `App(billing, prefix="Billing")`. A prefix starts with an uppercase letter and holds only letters and digits.



| Name, for a class without `__route__` or `__tablename__` | With `"Billing"` |
| --- | --- |
| Schema of `Workspaces` | `BillingWorkspaces` |
| Generated client export | `BillingWorkspacesStack` |
| Default route of `Status.ready` | `/apps/billing/billingstatus/ready` |
| MCP tool | `billingstatus_ready` |
| CLI command | `billingstatus ready` |
| Route from `__route__` or `__tablename__` | Does not change |
| Table, job, lease, event, and audit names | Do not change |



Python calls keep the class: `api.apps.billing.stack(Workspaces)`. Nested merges add both prefixes. Preserved children need no prefix, because each has its own names.

## Set up the databases



| Child | Its tables | Its revisions |
| --- | --- | --- |
| `merge`, no `migrations=` | Root database | Root `migrations/versions/` |
| `merge`, `migrations=Path(__file__).parent / "migrations"` | Root database | The child's folder, shipped with its package and listed in `alembic.ini` |
| `preserve` | Child database | The child's project |



- `alembic upgrade heads` applies root and merged heads together. See [Migration Revisions Reference](../10-reference/12-migration-revisions.md).
- In production, `stackemic migrate upgrade` on the root also upgrades each preserved child. The root is ready only when every database is at its heads.
- The root and its preserved children cannot use the same database file.

A development start builds the tables of a child without revision files and keeps no record. A production start needs revision files for the root and for each child with `migrations=`.

The full procedure is in [Schema Lifecycle](../09-operate/05-schema-lifecycle.md).

## Give the root a child's network declarations

A merged child gives the root its node network declarations ([Node Network](../06-capabilities/15-node-network.md)) with `network_contribution=`. It needs no `network=`.

```python title="network_app.py"
from stackemic import GET, BaseModel, JobsConfig, Network, NetworkContribution, Stack, Stackemic
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.mesh import LocalNetwork, LocalTransport

class Report(Stack(BaseModel)):
    __tablename__ = "reports"
    title: str

    @GET("status", permissions=["reports.read"])
    def status(self):
        return "ready"

access = Access(permissions=("reports.read", "reports.run"))
workers = Stackemic(
    "workers", stacks=[Report], database=SQLite("workers.db"), mode="dev", access=access,
    network_contribution=NetworkContribution(
        queues=("reports",), expose=(Report.status,), labels=("gpu",)
    ),
)
api = Stackemic(
    "root", apps=[workers],
    database=SQLite("root.db"), mode="dev", jobs=JobsConfig(), access=access,
    network=Network(
        transport=LocalTransport(LocalNetwork()), roles=("reports.run",),
        job_permissions=("reports.read",), claim_permissions=("reports.run",),
    ),
)
print(api.network.config.queues, api.network.config.labels, len(api.network.config.expose))
```

```text title="python network_app.py"
('reports',) ('gpu',) 1
```



| `NetworkContribution` field | Adds |
| --- | --- |
| `queues`, `labels` | Job queues and node labels |
| `expose` | Endpoints that other nodes can call |
| `scopes` | Replication scope for each model |
| `live` | Models with live fan-out |
| `admin_written` | Replicated tables that only the network admin writes |
| `lease_permissions` | Permissions for each lease name prefix |
| `advertised_keys` | Keys that the node advertises |
| `services` | Named `Service` entries |
| `admission` | The job admission rule |
| `routing` | The routing strategy for the jobs of this application |
| `advertise` | Name to function: values that the node advertises |



The root keeps the transport, roles, directories, and tuning values. Lists and mappings combine. A `NetworkConfigError` names the application when one key has two values, or two owners declare an advertised key.

Each merged application keeps its own job policy. Its `admission` and `routing` apply to the jobs of its own operations, and it takes those of the root when it declares none. The root alone has `capacity`, because it owns the machine.

```mermaid
flowchart TB
    R["Root: capacity, default admission and routing"] --> A["Merged application: its own admission"]
    R --> B["Merged application: its own routing"]
    A --> L["One ledger for the node"]
    B --> L
    R --> L
```

- The root needs `network=`. So does a merged application in the middle of a nested composition.
- An application with its own `network=` also applies its own contribution, so one value serves it alone and merged.
- A preserved child keeps its declarations.
- A merged child's endpoints can still set its `advertised_keys`.

## Orbits and applications

A child does not see the root's Orbits, because its Factories run before the root composes it. To pass them, accept them in the function that builds the child.

```python
# host.py
from types import SimpleNamespace

from stackemic import GET, Artefact, BaseModel, Factory, Orbit, Stackemic
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient

class ReportFactory(Factory):
    def load(self, ctx):
        return SimpleNamespace(reports=ctx["orbits"]["catalog"]["reports"])

    for report in data.reports:
        class Report(Artefact(BaseModel)):
            __name__ = f"{report.name}Report"
            __route__ = f"reports/{report.slug}"

            @GET("title", auth=False)
            def title(self):
                return {"title": report.name}

def reporting_app(*orbits: Orbit) -> Stackemic:
    return Stackemic(
        "reporting", orbits=orbits, factories=[ReportFactory], database=SQLite(), mode="dev"
    )

catalog = Orbit("catalog", ctx={"reports": (SimpleNamespace(name="Daily", slug="daily"),)})
api = Stackemic(
    "host", apps=[reporting_app(catalog)],
    database=SQLite(), mode="dev",
)

with LifespanTestClient(api.app) as client:
    print(client.get("/apps/reporting/reports/daily/title").json())
```

```text title="python host.py"
{'title': 'Daily'}
```

Add `orbits=[catalog]` to the root only when the root also needs it. An Orbit is not an application: pass applications through `apps=[...]`, never `orbits=[...]`.

## Find a child in clients and code

Frontends configure only the root project key. `api.sync()` refreshes the preserved children, then writes one client artifact. In TypeScript, preserved stacks are under `apps`:

```ts
import { ReservationStack, apps } from "stackemic";

await ReservationStack.total();
await apps.audit.EntryStack.total();
```

`api.apps["audit"]`, `api.apps.audit`, and `api.application_manifest` describe the children. For the application above:



| Handle member | `api.apps.stock` | `api.apps.audit` |
| --- | --- | --- |
| `name`, `mode` | `"stock"`, `"merge"` | `"audit"`, `"preserve"` |
| `path` | `"/apps/stock"` | `"/apps/audit"` |
| `mount_path` (preserved children only) | `None` | `"/apps/audit"` |
| `project_key` (runtime) | `"shop"` | `"audit"` |
| `source_project_key` (authored) | `"stock"` | `"audit"` |
| `source`, `runtime` | `stock`, `api` | `audit`, `audit` |
| `database_url` | URL of `shop.db` | URL of `audit.db` |
| `stack(cls, principal=None)`, `astack(...)` | Call an endpoint | Call an endpoint |



DevTools shows the mode, mount path, runtime state, and both keys of each child.

A merged endpoint keeps the child's `self.ctx`. The same values are under `self.ctx.apps.<name>`. A `ctx` mapping of the root stays a mapping in `api.ctx`. When a child has a `ctx` function, `api.ctx["apps"]["<name>"]` holds that function, and each request calls it.

Cache, rate limit, resilience, idempotency, event, audit, trace, job, and `autostart` identities include the application. So children that use one service name start separate services.

Root plugins never replace a child's idempotency plugin. Missing idempotency storage refuses the request. See [Idempotency](../07-plugins/05-idempotency.md) and [Endpoint Decorators and Autostart](../10-reference/03-endpoint-decorators-and-autostart.md).

## Fix a composition error



| You see | Why | Do this |
| --- | --- | --- |
| `Duplicate route transport: GET /workspaces`, with two applications | Two applications publish one URL, for example with `path="/"` | Give the merged child its own `path` |
| `path must start with '/'` | The path holds an unsafe or empty segment | Write a plain path such as `/billing` |
| `path '/' needs merge mode`, `prefix needs merge mode`, `mcp needs merge mode` | Option on a preserved child | Remove the option, or merge |
| `use overlapping paths in preserve mode` | One preserved path is equal to or below the other | Give each child its own `path` |
| `mcp names the server 'x', which the application does not declare` | Wrong server name in `mcp` | Use a name from the list in the error |
| `The host does not serve the MCP servers of application` | The root has no MCP adapter | Add `FastMCPAdapter()`, or set `mcp=False` |
| `is declared after 'billing' was merged` | The child got a server too late | Declare the server before you build the root |
| `Application 'mid' cannot use merge mode: it mounts 'billing' in preserve mode` | A merged child mounts a preserved child | Mount it on the root, or preserve `mid` |
| `use the same database file` | The root and a preserved child share a file | Give each its own database |
| `must use a project_key distinct from its parent` | Same key as the root | Rename the preserved child |
| `Application mount path '/apps/audit' conflicts with an existing route` | A root route is at or below that path | Give the child another `path` |
| `mount and lifespan support`, `mountable ASGI app` | The root or preserved child adapter cannot mount | Use an ASGI adapter |
| `declares refreshable Factories and cannot be composed` | Refreshable Factory in a child | Make the Factory static |
| `cannot be cloned for merge mode` | A child plugin cannot be copied | Make the plugin copyable, or preserve |
| `Stackemic ctx uses the reserved 'apps' key` | Root `ctx` has `apps` | Rename that key |
| `Managed execution is unavailable outside the Stackemic ASGI lifespan.` | Direct call with no lifespan | Start the lifespan |
| `File-backed schema verification requires an explicit absolute existing project_root.` | File database, no mode and no root | Set `mode="dev"` or `project_root` |



## Next steps

- One transaction across models in one application: [Hybrid Stacks](03-hybrid-stacks.md).
- Ownership across runtimes: [Runtime Ownership](10-runtime-ownership.md).
