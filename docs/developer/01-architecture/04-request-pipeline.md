# Request Contract Pipeline

Stackemic compiles each endpoint signature into one contract. HTTP, CLI, MCP, streams, WebSockets, and generated clients use that contract and one executor. Read this before you change request parsing or execution.

## See one contract at work

```python title="app.py"
from datetime import date

import pydantic

from stackemic import (
    GET, POST, BaseModel, SchemaManagementConfig, Stack, Stackemic,
)
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient

class Window(pydantic.BaseModel):
    start: date
    days: int = 7

class Report(Stack(BaseModel)):
    __tablename__ = "reports"
    id: int

    @GET("/{team}", auth=False)
    def search(self, team: str, ids: list[int], limit: int = 10,
               window: Window | None = None):
        return {"team": team, "ids": ids, "limit": limit,
                "start": window and window.start}

    @POST("tag", auth=False)
    async def tag(self, ids: list[int]):
        return {"tagged": ids}

    @GET("private/totals")  # no auth=False: closed
    def totals(self, ids: list[int]):
        return ids

api = Stackemic(
    "reports", stacks=[Report], database=SQLite(":memory:"), mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
)

with LifespanTestClient(api.app) as client:
    for method, url, body in [
        ("GET", "/reports/core?ids=1", None),
        ("GET", "/reports/core?ids=1&ids=2&limit=5&limit=7", None),
        ("GET", '/reports/core?ids=1&window={"start":"2026-01-05"}', None),
        ("POST", "/reports/tag", {"ids": 1}),
        ("POST", "/reports/tag?ids=1", None),
        ("GET", "/reports/core?ids=1&page=2", None),
        ("GET", "/reports/private/totals?ids=x", None),
    ]:
        response = client.request(method, url, json=body)
        data = response.json()
        if "detail" in data:
            errors = data["detail"].get("details", {}).get("errors", [])
            data = [data["detail"]["code"], *[e["code"] for e in errors]]
        print(method, url, body or "")
        print("   ", response.status_code, data)
```

```bash
python app.py 2>/dev/null   # stderr holds the logs
```

```text
GET /reports/core?ids=1 
    200 {'team': 'core', 'ids': [1], 'limit': 10, 'start': None}
GET /reports/core?ids=1&ids=2&limit=5&limit=7 
    200 {'team': 'core', 'ids': [1, 2], 'limit': 7, 'start': None}
GET /reports/core?ids=1&window={"start":"2026-01-05"} 
    200 {'team': 'core', 'ids': [1], 'limit': 10, 'start': '2026-01-05'}
POST /reports/tag {'ids': 1}
    422 ['request_validation_failed', 'list_type']
POST /reports/tag?ids=1 
    422 ['request_transport_mismatch', 'wrong_location']
GET /reports/core?ids=1&page=2 
    422 ['validation_failed', 'unknown_field']
GET /reports/private/totals?ids=x 
    403 ['permission_denied']
```

The anonymous last call learns nothing about its bad value.

## Compile the contract

Compilation runs at class construction.

```text
signature ──resolve each annotation (include_extras=True)──▶ real types
  ──assign path, query, body──▶ Pydantic schema ──fixed-order refs──▶
OpenAPI, artifacts, stack metadata, DevTools, clients, adapters
```

Named outputs use one shared config graph and one `AdapterContext` per named output. Named adapters consume the same `AdapterContext` contract for their output.



| Parameter | Owner |
| --- | --- |
| Name appears in the route template | Path, always required |
| Other parameter of `POST`, `PUT`, `PATCH` | Body field |
| Any remaining parameter | Query parameter |
| Object-shaped query parameter | One JSON value; OpenAPI `content: application/json` |



Artifact generation and strict validation reject a parameter with two owners, and stack-method metadata that differs from its endpoint.

A parameter named like a model field must keep the field type. This endpoint on a `Task` model with `title: Mapped[str]` fails at class construction:

```python
@GET("")
def find(self, title: int): ...
```

```text
TypeError: FIELD_PARAM_TYPE_MISMATCH: Tasks.find parameter 'title' asserts
'int', but model field 'title' resolves to 'str'.
```

The request can only add `None` with a `None` default (omission or no filter). Other union members, `Any`, and required-nullable types fail. `Annotated` constraints still apply. Source-only analysis decides the same way.

Keep these rules:

- Resolve names with function globals and the owner class namespace (`str | None`, nested types, quoted returns).
- Never reparse a rendered annotation, drop `None` from a union, or use the raw signature.
- Preserve constraints and defaults. Do not rebuild Pydantic fields by hand.
- Registered model returns map to stable component references, also inside unions and containers.
- A bad request annotation fails contract construction. A bad return annotation fails artifact export.

## Shape and validate input

A query key is a scalar once and a list when repeated. The annotation decides what validation receives, also through `Annotated` and `T | None`.



| Annotation | Query string | Value before validation |
| --- | --- | --- |
| `list[int]`, `tuple[int, ...]`, `set[int]`, `frozenset[int]` | `?ids=1` | `["1"]` |
| `list[int]` | `?ids=1&ids=2` | `["1", "2"]` |
| `int` | `?limit=5&limit=7` | `"7"` (last value) |
| Object, such as `Window` | `?window={...}` | Decoded JSON (`json_invalid` if bad) |



An unknown query parameter or body field fails with 422, even with `**kwargs`.

Body values keep their JSON shape, and coercion never returns the raw value after a Pydantic error. Starlette and FastAPI also check field location. Private methods (`ManagedExecution`) coerce the same way, but accept unknown fields with `**kwargs`.

Put structure in annotations and models. Use validation policies for cross-field, domain, or external rules.

## Follow the order of a request

The executor takes an early admission step only if the route has `autostart`, idempotency, or another request preflight.

```text
normalize input ──invalid──▶ identity policies only ──▶ error
      │
      ├─ early admission route ───────────────┐
      │    pre policies (auth, rate limit,    │
      │    validation, custom)                │
      │    preflights and cache lookup        │
      │      └─ replay or hit ──▶ return      │
      ▼                                       │
route concurrency slot  ◀─────────────────────┘
      ▼
autostart services
      ▼
open database session
      ▼
pre policies (only if not done) ──▶ handler ──▶ post or error policies
      ▼
finalize policies ──▶ commit or roll back ──▶ close session
```

A rejected, rate-limited, or cached early-admission request starts no service and opens no request session.

Early-admission auth reads the principal in a short session that never commits and closes before preflights. The request session adopts that principal, so the handler can change it. A nested call reuses its bound session.

### An endpoint of a worker pool

A route that a pool selects runs its handler lifecycle in a worker. Everything around it stays in
the main process, and the commit is a separate step:

```mermaid
sequenceDiagram
    participant M as Main process
    participant W as Worker
    M->>M: Admission, preflights, concurrency, activation
    M->>W: call: request, principal, tenant, deadline, context values
    W->>W: Session, handler, response preparation
    W->>M: handled: prepared result
    M->>M: Post policies
    M->>W: finish
    W->>W: Commit, with the idempotency record
    W->>M: committed: row changes, live messages, job wakes
    M->>M: Publish, then answer
```



| End of the call | What the main process does | Answer |
| --- | --- | --- |
| A post policy refuses | Sends `abort`; the worker rolls back | The error of the policy |
| Deadline or cancel | Asks the call to stop, and stops the process after 2 s | `request_timeout`, or none |
| The process stops before `finish` | Replaces the worker | `worker_crashed`, retryable |
| The process stops after `finish` | Replaces the worker | `worker_outcome_unknown`; retryable only with an idempotency key |



A nested endpoint call finds its active scope and stays in the worker, whatever pool its route has.

## Reject input only after identity

Rejected input comes from normalization, or from an adapter through `ExecutionRequest.input_error` (ownership conflicts, bad MCP arguments). The executor then runs only the identity plugins and finalizes them.

An authenticating `PolicyPlugin` joins this step with one attribute:

```python
class ApiKeyAuth(PolicyPlugin):  # your authenticating plugin
    identity = True
```

A caller that fails identity gets that failure, and an admitted caller gets the field errors. No other policy, preflight, autostart, handler, or session runs.

## Replay with preflights

A preflight is a plugin hook that can reserve, replay, or record a request on any transport. It comes from the bindings of the endpoint owner.

```text
prepare ──▶ replay? return it
   │
   ▼
handler ──success──▶ complete (inside the handler transaction)
   └──────failure──▶ abort
```

Durable idempotency reserves before the cache lookup and returns a replay before concurrency, autostart, or a session. A failed autostart or handler aborts the reservation. Cache lookup receives the same ownership as the handler.

`RequestPreflight.prepare` receives the canonical JSON form of the validated payload, built once by `canonical_json_payload`. Equal meaning gives equal payloads:



| Validated value | Canonical JSON form |
| --- | --- |
| Pydantic model | Every field name and value, defaults and extras included |
| Dataclass | Mapping of its fields |
| `set`, `frozenset` | List sorted by the JSON text of each item |
| `list`, `tuple` | List in the same order |
| `Enum` | Its value |
| `datetime`, `date`, `time`, `timedelta`, `UUID`, `Decimal` | Pydantic JSON form: ISO, UUID, or decimal text |



Idempotency is for unary responses only: a stream with idempotency is rejected at configuration. Client artifacts carry its scope and TTL, so transports can send the key. See [Idempotency](../../user/07-plugins/05-idempotency.md).

## Start services on demand

Each authored route owns `autostart` and `autostart_scope`. Every transport and scheduled dispatch uses one registry.



| Option | Values | Default | Effect |
| --- | --- | --- | --- |
| `autostart` | Service name or list | None | Start these services before the handler |
| `autostart_scope` | `root`, `application`, `tenant`, `workspace`, `principal` | `application` | One service state for each such identity |



```text
dormant ──▶ starting ──▶ ready ──▶ stopping ──▶ dormant
   ▲           │
   │           ├── request deadline, clean stop ──▶ dormant (retried)
   │           └── start or cleanup fails ──▶ failed (stays failed)
```

- State is keyed by `(project_key, application_id, scope, scope_value, service_name)`.
- Concurrent cold starts run once.
- Shutdown stops ready services in reverse start order.
- At most 64 workspace entries exist. The least recently used idle one makes room.
- WebSockets start services after auth and the accepted handshake. Stream and WebSocket leases last until close.

`/health` and `/ready` list each activation with its identity, status, failure type, and active leases. Dormant services do not fail readiness. The identity also reaches endpoint, event, audit, and telemetry context.

Schema, migrations, and seeds belong to startup, never to a first request.

## Keep merged applications isolated

Bindings come from the application that owns the endpoint.



| Concern | Rule in a merged application |
| --- | --- |
| Auth, validation, rate limit, events, audit, error mapping | Child-owned |
| Capabilities, vector backend, handler wrappers, route middleware | Child-owned |
| Root mandatory auth, validation, rate limit | Run after child and endpoint overrides; can only tighten |
| Stateful keys | Project, application, endpoint, tenant, workspace, principal, request identity |
| `ctx` | Child-owned. The host `ctx` stays a mapping; a `ctx` function of a child runs for each request |
| Sessions | Merged apps share the root session; preserved apps keep their own |



Rate-limit ownership comes from runtime bindings, so all transports share one namespace. See [Application Composition](../../user/05-composition/06-application-composition.md).

## Keep the serving loop free

`RouteExecutor.execute`, `WebSocketRouteExecutor.execute`, and `ManagedExecution._invoke_private_local` call `mark_serving_loop()`, because a blocking database wait there stops every request.

- Loops that run HTTP, WebSocket, and managed requests are marked. A checkout on a full `ServingLoopQueuePool` raises `ServingLoopCheckoutRefused` at once (503).
- The `anyio.run` loop of a synchronous lifecycle or stream producer, and worker threads, are not marked. They wait up to the pool timeout.

File-backed SQLite engines use that pool. Loop code that must wait uses `Session.aget`, as auth does. It reads on the loop and moves to a worker only when the pool refuses (another pool type: always a worker).

`SQLiteLockMonitor` (`stackemic.databases.sqlite_locks`) governs writes on a marked loop. A loop write is DML or DDL that would start the write transaction. Its lock is reentrant, because the garbage collector can return a forgotten connection to the pool while the same thread holds that lock.



| Database work | Thread | Longest SQLite lock wait |
| --- | --- | --- |
| Loop write: statement, `Session.flush()`, `commit()`, `jobs.enqueue()` | Loop; `ServingLoopWriteWarning` | Busy timeout, for the whole transaction |
| Same, with `serving_loop_writes="refuse"` | Does not run | None: `ServingLoopWriteRefused` |
| Read, or write in a transaction that took the lock in a worker or by `BEGIN IMMEDIATE` | Loop | 100 ms (`SERVING_LOOP_BUSY_TIMEOUT_MS`) |
| `Session.aflush()`, `acommit()`, `jobs.aenqueue()` | Worker | Busy timeout |
| Request preflights and request commit | Worker | Busy timeout |



The default, `SQLite(serving_loop_writes="warn")`, warns once for each calling line outside `stackemic`, `sqlalchemy`, and SQLAlchemy generated code. See [SQLite Options](../../user/10-reference/05-sqlite-options.md).

For a framework write that must wait, use `run_off_serving_loop` (`stackemic.databases.pool`). `Session.acommit()` keeps the root and nested commit ownership of `Session.commit()`.

A WebSocket commits its read-only transaction before each send and before `ready()`. Uncommitted writes, a savepoint, or a running `Session.aget` keep the connection.

## Run synchronous handlers

A synchronous lifecycle runs in a `SyncWorker` thread with its own `anyio.run` loop. The executor copies the caller context variables, and `run_in_caller_context` applies them inside that loop.



| Synchronous work | Context variables | Transaction |
| --- | --- | --- |
| Endpoint, called by a task that the active scope admits | Copy of the caller | Joins the caller scope |
| Endpoint, called by any other task | Copy of the caller | Own root transaction |
| Private method started by `ManagedExecutionService` in a worker | Copy of the caller | Own root transaction |
| Stream producer | Copy of the caller | Own stream scope |



A synchronous handler thus sees the FastMCP request and token. Values that it sets stay in the worker. `joins_active_scope(app)` is true only when the active scope belongs to `app` and admits the running task.

## Call endpoints from generated methods

```ts
method(input, options)  // input: path, query, and body keys, flat
                        // options: headers, timeoutMs, other RequestInit
```

The client places each input key from artifact metadata only. It never guesses a transport envelope or strips names that look like `RequestInit`. Query schemas mark the objects that it sends as JSON text. An array without that marker repeats
its key once for each scalar item, and an empty array sends no key. `client.request` takes path, query, and body explicitly:
[Generated JavaScript and TypeScript clients](../../user/06-capabilities/10-generated-clients.md).

## Diagnose a failure



| You see | Why and what to do |
| --- | --- |
| 422 `missing_required_parameters` | Send the required parameter |
| 422 `validation_failed` (`unknown_field`) | Remove the unknown query parameter or body field |
| 422 `request_transport_mismatch` | Send each field in its path, query, or body place |
| 422 `request_payload_not_canonical` | A value such as infinity has no canonical form; no key is reserved |
| 413 `payload_too_large` | Body over `max_body_bytes` (route option, else `Stackemic`, 1 MiB) |
| 503 `concurrency_limit_exceeded`, `request_timeout` | No route slot, or the deadline passed; retry or raise the limit |
| 503 `idempotency_backend_unavailable` | Install the idempotency plugin |
| 503 `endpoint_autostart_failed`, `_unavailable` | The service failed, or has no `start()` |
| 503 `endpoint_autostart_identity_missing` | The scope needs a tenant, workspace, or principal |
| 429 `endpoint_activation_limit` | All workspace entries are busy; retry |
| 503 `database_pool_exhausted` | No free connection; retry or size the pool |
| 500 `serving_loop_write_refused` | A blocking write on the loop; use `acommit()` or `aflush()` |
| `TypeError` on a file route | A preflight cannot store a `DownloadFile`; disable it |



## Change the pipeline



| Change | Code in `packages/stackemic/src/stackemic` | Test in `packages/stackemic/tests` |
| --- | --- | --- |
| Ownership and schemas | `transport/endpoint.py` | `integration/test_endpoint_transport_contract.py` |
| Shaping and coercion | `runtime/serve/execution/payload.py`, `coercion.py` | `unit/test_execution_payload.py` |
| Order and admission | `runtime/serve/execution/executor.py`, `core/execution/pipeline.py` | `unit/test_route_executor.py` |
| Preflights and canonical form | `core/execution/canonical.py` | `unit/test_canonical_json.py`, `unit/test_execution_preflight_contract.py` |
| Autostart | `runtime/serve/execution/activation.py` | `unit/test_endpoint_autostart.py` |
| Loop and pool rules | `databases/pool.py`, `sqlite_locks.py` | `unit/test_serving_loop_pool.py`, `unit/test_sqlite_lock_wait.py` |
| Synchronous context | `runtime/serve/execution/scope.py` | `integration/test_sync_caller_context.py` |



Run them with `python -m pytest -q <file>` from `packages/stackemic`.

Next: [Runtime](03-runtime.md) and [Request Coercion](../../user/10-reference/07-request-coercion.md).
