# Advanced App Architecture

## When the advanced layout applies

Give each table, rule, and transaction one owner as an application grows. Use this layout when several
domains have different policies, one workflow changes several of them, or one service serves HTTP and
MCP. Keep the [Build your first application: the task tracker](../02-tutorial/01-first-app.md) layout for one resource and one public surface.

| Term | Meaning |
| --- | --- |
| Domain | A product area that owns related state and rules |
| Invariant | A condition that is true after every successful write, such as "stock is never negative" |
| Composition root | The `app.py` that calls `Stackemic(...)` |
| Private method | A method with no decorator: other stacks call it, no transport exposes it |

For every capability, decide:

1. Which domain owns it? Each persisted resource has exactly one owner.
2. Which state, invariants, and transaction belong to that domain?
3. Which Stackemic surface represents it?
4. Which interfaces may expose it?
5. Which services, policies, plugins, and generated outputs govern it?

Start from product ownership, not from one stack per table or from controller and repository layers.

Keep persistence, runtime, composition, public interfaces, and integrations separate.

## Run one use case across two domains

`Checkout` writes an invoice, then asks the catalog to reserve stock. It owns no table. It is shown in
one file; a real application puts each class in `domains/<domain>/stack.py` and `Payments` in
`integrations/`.

~~~python title="app.py"
from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.errors import ConflictError

class Payments:  # stands for an external service: no Session in here
    def authorize(self, cents: int) -> str:
        return f"authorized {cents}"

class Product(Stack(BaseModel)):  # catalog domain: owns stock
    __tablename__ = "products"
    sku: str
    stock: int

    @POST
    def add(self, sku: str, stock: int):
        Session.add(Product(sku=sku, stock=stock))

    def reserve(self, sku: str, quantity: int):  # private method: no route
        product = Session.query(Product).filter(Product.sku == sku).one()
        if product.stock < quantity:
            raise ConflictError("not enough stock")
        product.stock -= quantity
        return product.stock

class Invoice(Stack(BaseModel)):  # billing domain: owns invoices
    __tablename__ = "invoices"
    cents: int

    @GET
    def totals(self):
        return [row.cents for row in Session.query(Invoice)]

class Checkout(Stack(BaseModel)):  # shared workflow: no table
    @POST
    def buy(self, sku: str, quantity: int, cents: int):
        Session.add(Invoice(cents=cents))
        Session.flush()  # the invoice is written, not committed
        left = Product.reserve(self, sku=sku, quantity=quantity)
        return {"payment": self.ctx.payments.authorize(cents), "left": left}

api = Stackemic(
    "shop",
    stacks=[Product, Invoice, Checkout],
    database=SQLite("shop.db"),
    adapters=[StarletteAdapter(), FastMCPAdapter()],
    ctx={"payments": Payments()},
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
~~~

~~~python title="call.py"
from app import api, app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    print([r.path for r in api.config.routes])
    client.post("/products/add", json={"sku": "book", "stock": 3})

    ok = client.post("/checkout/buy", json={"sku": "book", "quantity": 2, "cents": 2500})
    print(ok.status_code, ok.json())
    no = client.post("/checkout/buy", json={"sku": "book", "quantity": 2, "cents": 9900})
    print(no.status_code, no.json()["detail"]["message"])
    print(client.get("/invoices/totals").json())
~~~

`python call.py` prints these lines between its log lines:

~~~text
['/products/add', '/invoices/totals', '/checkout/buy']
201 {'payment': 'authorized 2500', 'left': 1}
409 not enough stock
[2500]
~~~

The refused order leaves no invoice, because the whole request is one transaction:

~~~text
POST /checkout/buy                         one transaction
├─ Session.add(Invoice)                    written
├─ Product.reserve(self, ...)  raises 409  ── everything rolls back
└─ payments.authorize                      not reached
~~~

`reserve` has no route. `Product.reserve(self, ...)` runs it in the caller's `Session` and transaction.

## Lay out the files

```text
pyproject.toml              # wheel manifest and installed entry points
src/myapp/                  # the application root
  __init__.py
  access.py                 # the permissions and roles (Access)
  app.py                    # Stackemic(...): exports api and app
  cli.py                    # native Typer export
  mcp.py                    # native FastMCP export
  runtime.py                # ctx services and providers, no persistence
  network.py                # Network(...), routing strategies, advertised values
  exposure.py               # shared endpoint selections, no handlers
  policies.py               # app-wide policy defaults and handlers
  contracts.py              # immutable contracts that several domains use
  domains/
    catalog/
      __init__.py
      stack.py              # Product and its endpoints
      contracts.py          # requests, snapshots, results
      models/               # persisted SQL and vector schemas
      engine/               # pure algorithms and transitions
      operations/           # private implementation
      prompts/              # prompt assets
    billing/
      stack.py              # Invoice and its endpoints
    checkout/
      stack.py              # the cross-domain use case
  shared/engine/            # optional: pure support that domains share
  extensions/               # plugins, constellations, factories, orbits
  integrations/             # filesystem, providers, notifications
tests/
  unit/  integration/  architecture/  generated/
migrations/                 # application revisions
```

Leave out what you do not use. Do not add empty files or forwarding modules to fill the tree.

| Code | Put it in | Rule |
| --- | --- | --- |
| Public use case | `domains/<domain>/stack.py` | A real authored class that owns its transaction |
| Domain state and contracts | `models/`, `contracts.py` in the domain | Owned by that stack |
| Pure calculation | `engine/` in the domain | Plain values in and out |
| External side effect | `integrations/` | Passed through `ctx`; binds no `Session` |
| Assembly | `app.py`, `runtime.py`, `exposure.py` | Application root only |
| Node network | `network.py` | Declares `Network(...)` and its routing strategies. `app.py` imports it; it never imports `app` |

### Ownership rules

- `domains/` holds every product domain. Do not add `stacks/`, `capabilities/`, `models/`, `routes/`, `services/`, or `repositories/` trees at the root.
- Every package directly under `domains/` is one capability with a real `stack.py`. Add no group packages (`domains/authoring/`) and no nested `capabilities/`.
- A new stack name, public identity, policy boundary, or transaction owner gets a sibling `domains/<new-domain>/`.
- Domain-specific models, contracts, engines, operations, phases, prompts, and runtime support stay beneath the same visible Stack package.
- Only a `stack.py` imports another domain. Nested modules do not import sibling domains.
- Code goes to root `contracts.py` or `shared/` when domains share it today, not because they might.
- `__init__.py` may re-export the stack class; `domains/__init__.py` may declare the registration tuple. Neither holds endpoint logic.
- Add no method that only forwards to another endpoint, and no repository around `Session`.
- `app.py` calls `Stackemic(...)` itself. It is never a forwarding module, and no other module builds the application for it.
- The project root holds no `app.py`, `cli.py`, or `mcp.py`. Only `cli.py` and `mcp.py` import `myapp.app`; other package code never imports `app`, `cli`, or `mcp`.
- Tests build their own `Stackemic(...)` from the same stacks and `runtime.py` providers. `runtime.py` holds no application builder for them.

### Package and install

```text
pyproject.toml   entry points myapp.app:api, myapp.cli:cli, myapp.mcp:mcp
src/myapp/       access.py, app.py, cli.py, mcp.py, domains/, ...  -> package "myapp"
```

The wheel ships the package `myapp` and nothing else. The loader rejects a root
`app.py` that imports `myapp`. Start with `stackemic init --layout src`. The wheel manifest is in the
"Project layout" section of [Adapter output contracts](../10-reference/14-adapter-outputs.md).

## Choose the surface for each callable

| Callable | Write it as | Use it for |
| --- | --- | --- |
| Public endpoint | `@GET`, `@POST`, `@PATCH`, `@PUT`, `@DELETE`, `@WEBSOCKET` | Intentional public operations |
| Public use case | An endpoint on the owning stack | Coordinates models and engines, returns the public result |
| Private method | No decorator; call `Model.method(self, ...)` | Needs `Session`, `Vectors`, or context, but must not be a route |
| Pure function | Plain function or class | Plain values in and out; no `Session`, context, adapters, or persisted models |
| External service | Object in `ctx` | Providers, queues, files; owns no Stackemic session or database engine |
| Background method | `@job`, `@watch`, `@network` | Work that runs without an HTTP route |

A private method follows the signature and type rules of an endpoint. Leaving CLI or MCP out does not
make an HTTP endpoint private.

## Choose the public interfaces

Classify Python, internal, HTTP, CLI, MCP, Swagger, generated-client, job, watcher, and dynamic visibility separately.

A method with an HTTP decorator, such as `@GET`, is a route. A CLI application or an MCP server needs its adapter, and selects
**all** routes unless you pass `endpoints=`. Run this beside `app.py`:

```python title="mcp_list.py"
import asyncio

from fastmcp import Client

from app import api

everything = api.fastmcp.server("all", access="public")
narrow = api.fastmcp.server("agents", endpoints=["Checkout.buy"], access="public")

async def main():
    for server in (everything, narrow):
        async with Client(server) as client:
            print(sorted(tool.name for tool in await client.list_tools()))

asyncio.run(main())
```

```text
['checkout_buy', 'invoice_totals', 'product_add']
['checkout_buy']
```

`reserve` is in neither list. For the selection grammar and per-endpoint overrides, see
[Endpoint projections](../10-reference/13-endpoint-projections.md).

## Give each mutation one transaction

One rule governs every managed operation: only the root commits. The outer write endpoint commits all staged changes atomically after its body succeeds, including nested calls. In the root, `Session.commit()` is a real commit; call it only when partial results must survive a later failure. The runtime commits once more when the operation succeeds.

In a nested call, `Session.commit()` only flushes. When the root fails, the runtime rolls back everything
since the last commit. A `GET` commits only what you commit.
A task that you start with `asyncio.create_task` is not part of the operation.

For transaction mechanics, see [Session and Database](../04-basics/03-session-and-database.md).

### Keep workflow logic pure

For a complex state machine, the engine computes and the stack writes:

```text
persisted rows ─▶ stack builds a snapshot
               ─▶ engine.advance(snapshot, input) returns a transition
               ─▶ stack applies the transition ─▶ one checkpoint commit
```

A transition describes changes, events, jobs, and external requests. The engine calls no model endpoint.
Run a slow remote call in a job: do not hold a transaction open across it or across user turns.

## Update SQL and vectors together

`Session` and `Vectors` use different backends, and no transaction spans both.

- Keep SQL as the source of truth.
- Store an indexing state with the SQL write.
- Make vector writes safe to retry.
- Record each failed vector write, and repair it with a later run.

For SQL/vector correlation and repair, use [Add vector retrieval](../06-capabilities/04-vectors.md) (`stackemic-vectors`).

## Compose the application

Choose static composition, Factory/Artefact expansion, vectors, schema lifecycle, and adapters only when their ownership and lifecycle differ.

| You need | Use |
| --- | --- |
| One persisted resource | `class Resource(Stack(BaseModel))`, or a model that a stack composes |
| A workflow with no table | A `Stack(BaseModel)` with no table |
| A workflow over several models | `Stack(A, B)`: `A` is the primary and gives the stack its identity |
| Similarity search | `VectorModel` with `Vectors` |
| Accumulated state | `AccumulatorModel` with explicit patch behavior |
| Companion rows of one model | A Constellation (one class belongs to one primary) |
| Behavior, policy, lifecycle, middleware | A configured plugin |
| A subsystem bundle that you write | An Orbit |
| A whole child application | `apps=[child]` with `apps_modes` |
| Resources that source data defines | A Factory with nested Artefact classes |
| A client for consumers | A client built from Stackemic artifacts |

For static shape, use [Hybrid Stacks](03-hybrid-stacks.md) (`stackemic-composition`). For source-driven expansion, use [Factories and Artefacts](05-factories.md) (`stackemic-dynamic-stacks`).

A failed Factory refresh keeps the previous revision. A change in Orbit composition needs a whole new
runtime, so keep the last good one if your rebuild fails.

## Pass services through the context

Above, `Checkout` reaches `Payments` as `self.ctx.payments`, from `ctx={"payments": ...}`.

Required services and capabilities must fail explicitly when unavailable. Do not fall back to globals, process working directories, environment guesses, or hidden singleton containers.

For service availability, see [Endpoint Context](../04-basics/07-endpoint-context.md).

## Configure the composition root

Use one primary ASGI adapter, add other adapters only for the surfaces you need, and set a vector backend
with `vectors=`. Give each `Stackemic(...)` a stable `project_key` (the first argument): clients and the
runtime identify the application by it.

| To read | Use |
| --- | --- |
| ASGI application | `api.app` |
| Assembled config and routes | `api.config` |
| Config of one stack | `StackClass.get_config()` |
| Adapter output and its target | `api.outputs[name]`, `api.outputs[name].target` |
| Adapter exports | `api.cli`, `api.mcp` |

A child application runs in `merge` mode, where the root owns the database, the adapters, and the
lifecycle, or in `preserve` mode, where the child owns them.

For child identity and merge/preserve boundaries, see [Application Composition](06-application-composition.md) (`stackemic-composition`).

Adapters translate the prepared route graph and handle transport rendering. They must not reimplement business behavior, transaction ownership, domain validation, or persisted-model contracts.

## Protect routes and external effects

Exposing a route and authorizing it are two decisions. Set app-wide defaults in `policy_defaults`, domain
defaults on the stack, and route rules on the decorator. Check the route list for unexpected public writes.

| Policy | Enforced by |
| --- | --- |
| Authentication, validation | A default implementation |
| Rate limit | Your `rate_limit_policy`. No counter ships, so without one a limit does nothing |
| Events | Built-in support |
| Async deadlines, per-route concurrency | The shared executor |
| Audit | Entries stay in memory until you configure a handler |

Test every policy that you enable ([Policies](../06-capabilities/06-request-policies.md)). For each
external effect, define timeout, retry, idempotency, compensation, and what you log.

## Plan schema and data changes

| Topic | Rule |
| --- | --- |
| Source of schema | Stackemic models; schema management set at the composition root |
| Disposable development database | `mode="dev"` with `schema_management=SchemaManagementConfig(mode="bootstrap")` |
| Retained production database | `mode="prod"` with `SchemaManagementConfig(mode="verify")`. Schema mode does not select serving mode |
| Deploy | `stackemic migrate upgrade --app A` while the application is stopped; it takes the maintenance lease, the runtime fence, and a verified backup |
| CI | Commit `migrations/versions/`; run `alembic upgrade heads && alembic check` on a new database |
| Data | Deterministic, profile-scoped seeds outside request handlers; backfills in revisions with post-apply verifiers |
| Compatibility | Plan windows for field and route changes; Factory tables have their own lifecycle |
| Proof | Test retained-release upgrades, interrupted upgrades, rollback by backup, and read-only predeployment checks |

For manifest and recovery ownership, use [Schema Lifecycle](../09-operate/05-schema-lifecycle.md) (`stackemic-schema-lifecycle`).

Never create or migrate tables in an endpoint.

## Tenancy and isolation

- Tenant identity enters through authenticated request state or explicit context, never process-global state.
- Scope every SQL query, vector query, cache key, generated resource selector, external-service call, and artifact audience that carries tenant data.
- Test cross-tenant denial and successful access.
- Omitting a route from CLI or MCP does not isolate tenants.

## Run work after the response

| Need | Use |
| --- | --- |
| Await an async capability | An `async def` endpoint |
| Act just before the commit | `self.transaction.before_commit(...)` |
| Work that survives the request | `self.jobs.enqueue(...)` |

The job is saved in the request transaction, so both commit or neither does. In a job, only writes inside
`checkpoint` or `finish` blocks are atomic. Before you schedule one, decide the saved state for a replay,
the idempotency key, and retry, cancel, and timeout behavior ([Durable Jobs](../06-capabilities/05-durable-jobs.md)).

## Evolve and operate

The route graph and artifacts are contracts with consumers. Review changes to route IDs, paths, methods,
field names, required parameters, policy defaults, modes, selectors, and adapter visibility as breaking
changes. Generate clients from artifacts instead of writing fetch wrappers
([Serve and sync client artifacts](../06-capabilities/11-client-artifacts.md)).

For each long or external capability, define:

- Request and event correlation.
- Readiness for databases, vectors, adapters, plugins, and services.
- Metrics for latency, failures, retries, queue depth, and reconciliation.
- Audit records for sensitive writes, and redacted production errors.

For readiness and incident evidence, use [Production](../09-operate/03-production.md) (`stackemic-production`).

## Test the architecture

Exercise one successful cross-domain call and one failure at each ownership boundary. Two domains, services, or transports must not claim the same database or route responsibility.

Unit-test engines, run persisted behavior on a real runtime with an isolated database, assert which
interfaces expose each route and which do not, and test the tree itself:

```python title="tests/architecture/test_domains.py"
import ast
from pathlib import Path

DOMAINS = Path(__file__).parents[2] / "src/myapp/domains"
NAMES = {p.name for p in DOMAINS.iterdir() if p.is_dir() and p.name != "__pycache__"}

def test_every_domain_has_one_stack_module():
    assert [n for n in NAMES if not (DOMAINS / n / "stack.py").is_file()] == []

def test_only_stack_modules_import_another_domain():
    bad = []
    for path in DOMAINS.rglob("*.py"):
        parts = path.relative_to(DOMAINS).parts
        if len(parts) == 1 or path.name == "stack.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module:
                words = node.module.split(".")
                if "domains" in words:
                    other = words[words.index("domains") + 1 :][:1]
                    if other and other[0] != parts[0]:
                        bad.append(f"{path.name} imports {other[0]}")
    assert bad == []
```

`python -m pytest -q tests/architecture` on a new `stackemic init --layout src` project prints:

```text
2 passed in 0.01s
```

The second test reads absolute imports only. Add one for your domain registry if you keep one.

In tests that are not about authentication, pass `policy_defaults={"auth": {"enabled": False}}`. Runtime
clients and throwaway databases are in [Test an application](../09-operate/01-testing.md). To check the conformance of
an adapter, use `build_cli_test_app()` from `stackemic.adapters.cli.testing` and `build_fastmcp_test_app()`
from `stackemic.adapters.fastmcp.testing`.

## Review checklist

- Every `domains/*` package has one real `stack.py`; the registered stacks match those files.
- No group domain, nested `capabilities/`, root `stacks/`, or catch-all `stack.py`.
- Cross-domain work is in the owning `stack.py`, with a tested success and failure.
- Every callable is public, private, pure, or an external service.
- No repository around `Session`, no DTO copy of a model, no HTTP decorator on a database helper.
- Every write has a known commit point; SQL/vector failures have a repair path.
- No wrapper over a legacy service, adapter handler, parallel route registry, or manual registration of generated stacks.
- Each enabled policy is implemented and tested; artifacts are synchronized.
- Tests assert required behavior and required absence for every interface.

Split a file, stack, or domain when its parts change, are secured, or commit independently, not because it
is long.

## Next step

Read [Application Composition](06-application-composition.md) to join applications, or
[Request Contracts](../04-basics/04-request-contracts.md) to define the inputs of a use case.
