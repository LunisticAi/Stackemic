---
name: stackemic-app-architecture
description: Design Stackemic ownership for multiple domains, cross-resource transactions, services, tenancy, lifecycles, and public interfaces.
---

<!-- docsdoc:managed-skill -->

<!-- docsdoc:skill-dependencies {"references":["stackemic-composition","stackemic-dynamic-stacks","stackemic-production","stackemic-schema-lifecycle","stackemic-vectors"],"skill":"stackemic-app-architecture","version":1} -->

# Stackemic App Architecture

## Overview

Give each table, rule, and transaction one owner as an application grows. Use this layout when several
domains have different policies, one workflow changes several of them, or one service serves HTTP and
MCP. Keep the [Build your first application: the task tracker](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/01-first-app.md) layout for one resource and one public surface.

| Term | Meaning |
| --- | --- |
| Domain | A product area that owns related state and rules |
| Invariant | A condition that is true after every successful write, such as "stock is never negative" |
| Composition root | The `app.py` that calls `Stackemic(...)` |
| Private method | A method with no decorator: other stacks call it, no transport exposes it |

## Workflow

For every capability, decide:

1. Which domain owns it? Each persisted resource has exactly one owner.
2. Which state, invariants, and transaction belong to that domain?
3. Which Stackemic surface represents it?
4. Which interfaces may expose it?
5. Which services, policies, plugins, and generated outputs govern it?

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

Classify Python, internal, HTTP, CLI, MCP, Swagger, generated-client, job, watcher, and dynamic visibility separately.

One rule governs every managed operation: only the root commits. The outer write endpoint commits all staged changes atomically after its body succeeds, including nested calls. In the root, `Session.commit()` is a real commit; call it only when partial results must survive a later failure. The runtime commits once more when the operation succeeds.

Choose static composition, Factory/Artefact expansion, vectors, schema lifecycle, and adapters only when their ownership and lifecycle differ.

Exercise one successful cross-domain call and one failure at each ownership boundary. Two domains, services, or transports must not claim the same database or route responsibility.

## Checks

- Domain-specific models, contracts, engines, operations, phases, prompts, and runtime support stay beneath the same visible Stack package.

#### Package and install

```text
pyproject.toml   entry points myapp.app:api, myapp.cli:cli, myapp.mcp:mcp
src/myapp/       access.py, app.py, cli.py, mcp.py, domains/, ...  -> package "myapp"
```

The wheel ships the package `myapp` and nothing else. The loader rejects a root
`app.py` that imports `myapp`. Start with `stackemic init --layout src`. The wheel manifest is in the
"Project layout" section of [Adapter output contracts](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/10-reference/14-adapter-outputs.md).

Required services and capabilities must fail explicitly when unavailable. Do not fall back to globals, process working directories, environment guesses, or hidden singleton containers.

Adapters translate the prepared route graph and handle transport rendering. They must not reimplement business behavior, transaction ownership, domain validation, or persisted-model contracts.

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

### Tenancy and isolation

- Tenant identity enters through authenticated request state or explicit context, never process-global state.
- Scope every SQL query, vector query, cache key, generated resource selector, external-service call, and artifact audience that carries tenant data.
- Test cross-tenant denial and successful access.
- Omitting a route from CLI or MCP does not isolate tenants.

### Review checklist

- Every `domains/*` package has one real `stack.py`; the registered stacks match those files.
- No group domain, nested `capabilities/`, root `stacks/`, or catch-all `stack.py`.
- Cross-domain work is in the owning `stack.py`, with a tested success and failure.
- Every callable is public, private, pure, or an external service.
- No repository around `Session`, no DTO copy of a model, no HTTP decorator on a database helper.
- Every write has a known commit point; SQL/vector failures have a repair path.
- No wrapper over a legacy service, adapter handler, parallel route registry, or manual registration of generated stacks.
- Each enabled policy is implemented and tested; artifacts are synchronized.
- Tests assert required behavior and required absence for every interface.

## Examples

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

## Body

Keep persistence, runtime, composition, public interfaces, and integrations separate.

For transaction mechanics, see [Session and database](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/03-session-and-database.md).

For SQL/vector correlation and repair, use [Add vector retrieval](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/04-vectors.md) ([stackemic-vectors](../stackemic-vectors/SKILL.md)).

For static shape, use [Hybrid Stacks](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/05-composition/03-hybrid-stacks.md) ([stackemic-composition](../stackemic-composition/SKILL.md)). For source-driven expansion, use [Factories and Artefacts](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/05-composition/05-factories.md) ([stackemic-dynamic-stacks](../stackemic-dynamic-stacks/SKILL.md)).

For service availability, see [Endpoint context](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/07-endpoint-context.md).

For child identity and merge/preserve boundaries, see [Application Composition](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/05-composition/06-application-composition.md) ([stackemic-composition](../stackemic-composition/SKILL.md)).

For manifest and recovery ownership, use [Schema Lifecycle](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/09-operate/05-schema-lifecycle.md) ([stackemic-schema-lifecycle](../stackemic-schema-lifecycle/SKILL.md)).

For readiness and incident evidence, use [Production](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/09-operate/03-production.md) ([stackemic-production](../stackemic-production/SKILL.md)).
