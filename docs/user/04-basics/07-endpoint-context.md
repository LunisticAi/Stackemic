# Endpoint context

The first parameter of an endpoint, `self`, is the context of the current request. Use it to reach your
services, the signed-in user, events, audit, and jobs. It is not a model row: read and write rows with
`Session`.

## Call your own service from an endpoint

Pass it in `ctx=` and read `self.ctx.<name>`:

```python title="app.py"
from stackemic import BaseModel, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Mapped, String, mapped_column

def notify(message: str) -> str:
    return f"sent: {message}"

class Task(Stack(BaseModel)):
    __tablename__ = "tasks"

    title: Mapped[str] = mapped_column(String(120))

    @POST
    def create(self, title: str):
        Session.add(Task(title=title))
        return {"notice": self.ctx.notify(title)}  # your service, from ctx=

api = Stackemic(
    "tasks",
    stacks=[Task],
    database=SQLite("tasks.db"),
    mode="dev",
    ctx={"notify": notify},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # public, for this demo
)
```

```python title="call.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api) as client:
    print(client.post("/tasks/create", json={"title": "Buy milk"}).json())
```

```text
{'notice': 'sent: Buy milk'}
```

## Build the context from the request

`ctx=` also takes a function that returns a mapping per call. In `app.py`:

```python
def request_ctx_values(*, request, route, payload, app, request_ctx):
    state = getattr(request, "state", None)  # request is None in a durable job
    tenant = getattr(state, "tenant_id", None)
    return {"notify": notify, "method": route.method_name, "tenant_id": tenant}

api = Stackemic(..., ctx=request_ctx_values)  # same other arguments
```

Add to `Task`, and import `GET`:

```python
    @GET
    def info(self):  # GET /tasks/info -> {"method":"info","tenant":null}
        return {"method": self.ctx.method, "tenant": self.ctx.tenant_id}
```

`route` describes the matched route, `payload` is the input, and `request_ctx` holds transport values. Take identity from
`request.state`, which authentication fills, never from a header.

`self.ctx` is a dictionary of your values, with attribute access. Plugin context is separate, under
`self.plugins.<name>`. FastMCP sets `self.plugins.mcp` on MCP calls only: test
`"mcp" in self.plugins` in an endpoint that also serves HTTP.

## Read the signed-in user

Add to `Task`:

```python
    @GET
    def who(self):
        return {"user": self.current_user, "signed_in": self.auth.enabled}
```

`GET /tasks/who` without a signed-in user answers:

```json
{"user":null,"signed_in":false}
```

`self.current_user` is `request.state.user`. The `Auth` plugin or your middleware sets it. To require a user
or a permission, see [Auth](../07-plugins/02-auth.md).

## Adapt to an optional capability

A capability can be absent. Test `enabled` for a fallback, or `require` it. Add to `Task`:

```python
    @GET
    def search(self):
        if not self.capabilities.vectors.enabled:
            return {"search": "plain"}  # fallback
        return {"search": "vectors"}

    @POST
    def index(self):
        self.capabilities.vectors.require("Search needs a vector backend.")
```

Without a vector backend, `GET /tasks/search` and then `POST /tasks/index` (status `409`) answer:

```json
{"search":"plain"}
{"detail":{"code":"runtime_capability_unavailable",
 "message":"Search needs a vector backend.",
 "http_method":"POST","route":"/tasks/index","method":"index"}}
```

| Capability | Enabled when | Extra |
| --- | --- | --- |
| `auth`, also `self.auth` | The request has a user | `current_user` |
| `vectors` | The application has a vector backend | `metadata`, for example `backend` |
| Any other name | Stackemic enables none | `reason` is `not_configured` |

Each entry has `name`, `enabled`, `reason`, `require(message=None)`, and `warn_if_disabled(message)`, which
emits a `RuntimeWarning`. `self.capabilities.get(name)` is the same as `self.capabilities.<name>`.

## React to an event in the same request

Emit in the endpoint; register the handler on the application:

```python
    @POST
    def create(self, title: str):
        Session.add(Task(title=title))
        self.events.emit("task.created", {"title": title})
        return "ok"
```

```python
@api.events.on("task.created")  # after api = Stackemic(...)
def on_created(payload):
    print("created:", payload["title"])
```

A call to `POST /tasks/create` prints:

```text
created: Buy milk
```

| Rule | Effect |
| --- | --- |
| Handlers run before the commit | A later rollback does not undo what a handler did |
| A handler raises | The error is logged and the request continues |
| Sync endpoint | The handler has no `Session`: pass it the data |
| `async def` endpoint | Write `await self.events.emit(...)` |
| `emit(payload)` without a name | The name is `<app>.<class>.<method>`, such as `tasks.task.create` |
| `on(name, priority=10)` | A higher priority runs first; the default is `0` |

For work after the commit, use a durable job.

## Record an audit entry

Change `create` in `Task`:

```python
    @POST
    def create(self, title: str):
        task = Task(title=title)
        Session.add(task)
        Session.flush()  # gives the task its id
        self.audit.log_create(task.id)  # table name comes from Task
        return "ok"
```

After the request, read the last entry:

```python
entry = api.audit.get_entries()[-1]
print(entry.action.value, entry.table_name, len(entry.record_id))
```

```text
create tasks 36
```

`log_update(record_id, changes={...})` and `log_delete(record_id)` work the same way. Outside an endpoint,
call them on `api.audit` with `table_name="tasks"`.

Entries stay in memory, the last 10,000. `api.audit.configure(handler=save_entry)` sends them to your function
instead, for the whole process. `user_resolver=` fills `user_id`, and `enabled=False` drops entries.
`get_entries` filters by `table_name=`, `action=`, and `limit=`.

## Check data just before the commit

`self.transaction.before_commit(callback, *args)` runs the callback before the commit. An error in the
callback rolls the transaction back.

```python
from stackemic.errors import ConflictError

def require_title(task):
    if not task.title:
        raise ConflictError("A task needs a title.")
```

```python
    @POST  # in Task
    def create(self, title: str):
        task = Task(title=title)
        Session.add(task)
        self.transaction.before_commit(require_title, task)
        return "ok"
```

`POST /tasks/create` with an empty title answers `409`, and no row is saved:

```json
{"detail":{"code":"conflict","message":"A task needs a title.",
 "http_method":"POST","route":"/tasks/create","method":"create"}}
```

Callbacks run in order and delay the response. An `async def` callback needs an
endpoint that does not call `Session.commit()`, or an `async def` endpoint that calls `await Session.commit()`.

## Do slow work after the response

`self.jobs.enqueue` saves a job in the same transaction: a rolled-back request publishes none.
In `app.py`, import `JobsConfig`, `job`, and `Boolean`, and pass `jobs=JobsConfig()` to `Stackemic`:

```python
    done: Mapped[bool] = mapped_column(Boolean, default=False)

    @POST
    def create(self, title: str):
        task = Task(title=title)
        Session.add(task)
        Session.flush()
        self.jobs.enqueue(
            Task.announce,
            {"task_id": task.id, "title": title},
            idempotency_key=f"announce:{task.id}",
        )
        return "ok"

    @job
    async def announce(self, task_id: str, title: str):
        print(self.ctx.notify(title))  # no Session here
        async with self.job.finish("succeeded", "terminal:sent", {}):
            Session.get(Task, task_id).done = True
```

The worker prints this after the response:

```text
sent: Buy milk
```

Delivery is at least once: give providers `self.job.idempotency_key`. See
[Durable Jobs](../06-capabilities/05-durable-jobs.md) for retries, checkpoints, and SQLite contention settings.

## Stop long work at the deadline

The request deadline is 30 seconds by default (`request_timeout_seconds`). A synchronous endpoint keeps
running after it, so check in loops. Add to `Task`, and `import time`:

```python
    @GET(resilience={"timeout_seconds": 0.3})
    def export(self):
        while True:
            self.raise_if_cancelled()  # raises after the deadline
            time.sleep(0.1)  # one step of the work
```

`GET /tasks/export` answers `503` with the code `request_timeout`, and the loop ends. `self.cancelled` is the
same test as a boolean, and `self.remaining_seconds` is the time left.

## Separate the rows of each tenant

Give the model a `__tenant_key__` column. Inside `tenant_scope(value)`, Stackemic fills that column and filters
ORM queries by it, including joins and subqueries. In `app.py`, import `tenant_scope` from `stackemic`, add
this stack, and pass `stacks=[Task, Note]`:

```python
class Note(Stack(BaseModel)):
    __tablename__ = "notes"
    __tenant_key__ = "tenant_id"

    tenant_id: Mapped[str] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(String(120))

    @POST
    def seed(self):
        for tenant in ("acme", "globex"):
            with tenant_scope(tenant):
                Session.add(Note(text=f"note of {tenant}"))
                Session.flush()  # flush inside the scope

    @GET
    def acme(self):
        with tenant_scope("acme"):
            return [note.text for note in Session.query(Note)]
```

After `POST /notes/seed`, `GET /notes/acme` answers:

```json
["note of acme"]
```

For signed-in requests, the `Auth` plugin opens the scope from its `tenant_claim`: see
[Auth](../07-plugins/02-auth.md). These errors answer `500` if the endpoint does not catch them:

| `PermissionError` text | Do this |
| --- | --- |
| `raw SQL is forbidden in a trusted tenant context` | Use an ORM query without SQL text. Text inside a model query is refused too, unless it only names columns |
| `Direct SQLAlchemy connection access is forbidden in tenant context` | Use an ORM query |
| `tenant-scoped bulk UPDATE is forbidden; update scoped ORM rows` | Change queried rows |
| `tenant-scoped bulk_save_objects is forbidden; use Session.add_all()` (also `bulk_update_mappings`) | Use ORM rows |
| `tenant-scoped INSERT statement is forbidden; use Session.add_all()` | Add model objects |
| `tenant-scoped subquery must query an ORM entity, not a bare table or EXISTS` | Query the model |
| `tenant-scoped query must read an ORM entity, not a bare table` | Join the model or `aliased(Model)`, not `Model.__table__` |
| `Client tenant override is forbidden for tenant_id` | Do not set the column |
| `Cross-tenant delete is forbidden for tenant_id` | Delete only your rows |
| `jobs.enqueue() is refused inside a trusted tenant scope: ...` | A job has no tenant: do not enqueue here |

Without a scope, an ORM query raises `RuntimeError`: `Note requires a trusted tenant context`. A tenant
value must be a string or integer of 1 to 256 characters, without `/`, `\`, control characters, `.` or
`..`, or you get `ValueError`. File paths of a tenant also refuse `:`.

## Know what your own threads see

Your own thread follows Python:

```text
handler (request Session)
  ├── threading.Thread, CPython 3.14t    ──▶ sees the request Session
  └── threading.Thread, CPython with GIL ──▶ has no Session
```

Do not use the request `Session` in your thread; Stackemic does not block it. Pass it plain values, or
use `self.jobs.enqueue`. A thread that Stackemic starts has an empty context.

## Every member of `self`



| Member | Gives | When it is absent |
| --- | --- | --- |
| `self.ctx` | Your values from `ctx=` | Empty without `ctx=` |
| `self.plugins.<name>`, also `self.<name>` | Context of a plugin or adapter | `AttributeError` |
| `self.request` | The transport request | `None` in a durable job |
| `self.app`, `self.route_spec` | The application and the route specification | |
| `self.current_user` | The signed-in user | `None` |
| `self.capabilities`, `self.auth` | Optional features | `enabled` is `False` |
| `self.session` | The bound SQLAlchemy session | `RuntimeError` |
| `self.transaction` | `before_commit` | `RuntimeError` |
| `self.events`, `self.audit` | Event bus and audit log | Always present in a request |
| `self.jobs` | Durable jobs | `RuntimeError` without `jobs=` |
| `self.job` | The running job | `RuntimeError` outside a `@job` |
| `self.network` | Node network | `RuntimeError` without `network=` |
| `self.leases` | `acquire`, `renew`, `release`, `hold`, `get`, `list` | Present in an application |
| `self.lease` | Lease of the running `@network` method | `RuntimeError` elsewhere |
| `self.live`, `self.files` | Live bus and files API of the application | Present in an application |
| `self.vectors` | Vector search | See [Vector Search](../10-reference/15-vector-search.md) |
| `self.embeddings` | Text embeddings | See [Embed text](../06-capabilities/18-embeddings.md) |
| `self.watcher`, `self.watchers` | Folder watchers of the endpoint | `AttributeError` |
| `self.factories` | `await self.factories.refresh(Factory)`, for a `refreshable=True` Factory | `RuntimeError` outside an application |
| `self.hotswaps` | Hotswap registry | `RuntimeError` without hotswap factories |
| `self.apps` | Registry of merged applications | Empty registry |
| `self.ownership` | Project, application, endpoint, tenant, workspace, and user ids | |
| `self.state_key(*parts)` | A cache key scoped to those ids | |
| `self.activation_identities` | Identities of the activations of this request | Empty tuple |
| `self.cancelled`, `self.remaining_seconds`, `self.raise_if_cancelled()` | Deadline and stop requests | |



`self.session` is the SQLAlchemy session, not the `Session` proxy: its `commit()` ignores the rule for calls
between endpoints. Use `Session`
([Session and Database](03-session-and-database.md)). Do not declare `jobs`, `audit`, or other context
objects as endpoint inputs.

## Next steps

[Endpoints](02-endpoints.md) (routes and endpoint calls) and
[Network tasks and leases](../06-capabilities/17-network-tasks-and-leases.md) (leases).
