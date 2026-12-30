# Session and database

You pass one database to `Stackemic(...)`, and endpoint code reads and writes it
with `Session`. Stackemic opens, commits, and rolls back the session.

## Store and list rows

```python title="app.py"
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column

class User(Stack(BaseModel)):
    """Store users."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)

    def post(self, name: str):
        user = User(name=name)
        Session.add(user)
        Session.flush()  # sends the INSERT, so user.id is set
        return {"id": user.id, "name": user.name}

    def get(self):
        return [user.name for user in Session.query(User).order_by(User.id)]

api = Stackemic(
    "users-api",
    stacks=[User],
    database=SQLite("app.db"),
    prefix="/api",
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},  # public, for this demo
)
app = api.app
```

```python title="run.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

with LifespanTestClient(app) as client:  # runs the app without a server
    print(client.post("/api/users", json={"name": "Ada"}).json())
    print(client.get("/api/users").json())
```

```bash
uv run python run.py
```

```text
{'id': 1, 'name': 'Ada'}
['Ada']
```

`mode="dev"` lets the start create the table. The successful `POST`
commits. The outputs on this page omit log lines.

## Choose the database

SQLite is the only supported database, and `database=` is required. `SQLite()`
is in memory: the data is gone when the process stops. `SQLite("app.db")` is a
file, relative to the project root.



| Option | Default | Effect |
| --- | --- | --- |
| `db_path` (first argument) | in memory | The database file |
| `db_url` | `None` | A `sqlite:` URL that replaces `db_path` |
| `journal_mode` | `"delete"` | With `"wal"`, reads continue while one writer commits. File only, on a local disk |
| `busy_timeout_seconds` | driver: 5 | Longest wait for the SQLite lock |
| `serving_loop_writes` | `"warn"` | `"warn"` or `"refuse"` a blocking write in async code |
| `pool_size`, `max_overflow` | SQLAlchemy: 5, 10 | Pooled connections, and extra ones. File only |
| `pool_timeout_seconds` | SQLAlchemy: 30 | Longest wait for a pooled connection. File only |
| `engine_options` | empty | Other engine settings. It cannot repeat a typed option |
| `session_options` | `expire_on_commit=False` | SQLAlchemy session settings |



SQLite has one writer, also with `"wal"`. With durable jobs or the node
network, use `"wal"` with an explicit
`busy_timeout_seconds`. Exact rules:
[SQLite Options](../10-reference/05-sqlite-options.md).

## Use the Session

`Session` forwards each call to the SQLAlchemy session of the current request.



| Call | What it does |
| --- | --- |
| `add`, `add_all`, `delete` | Stage a change |
| `get(User, 1)`, `query(User)` | Read |
| `execute(statement)`, `scalars(statement)` | Run a SQLAlchemy statement or [your own SQL](#write-your-own-sql) |
| `get()` | The current SQLAlchemy session, or `None` |
| `flush()` | Send staged changes to SQLite without committing |
| `commit()` | Commit in the root endpoint; only flush in a nested call |
| `rollback()` | Discard all uncommitted writes, also from a nested call |
| `await aget(User, 1)`, `await aflush()`, `await acommit()` | The async forms: see [async endpoints](#read-and-write-in-async-endpoints) |
| `holds_write_transaction()` | `True` while the request holds uncommitted writes in SQLite |
| `release_read_transaction()` | Give the pooled connection back before a long wait. Returns `True` if a transaction ended |



`release_read_transaction()` keeps a transaction with uncommitted changes, a
savepoint, or a running `aget`. Released objects load again on the next read.

In app code, do not build a session or call `Session.use(...)`,
`Session.bind(...)`, or `metadata.create_all(...)`.

## Write your own SQL

`Session.execute(...)` takes any SQLAlchemy statement, also SQL text. It runs in the transaction of
the request, so an error rolls it back with the rest. To see it, add this to `app.py`:

```python title="app.py (add to User, and import select and text from sqlalchemy)"
    @GET("/initials")
    def initials(self, at_least: int = 1):
        rows = Session.execute(
            text("""
                SELECT substr(name, 1, 1) AS letter, count(*) AS total
                FROM users GROUP BY letter HAVING total >= :at_least ORDER BY letter
            """),
            {"at_least": at_least},  # values go here, never in the text
        )
        return [dict(row) for row in rows.mappings()]

    @GET("/shortest-first")
    def shortest_first(self):
        by_length = text("SELECT * FROM users ORDER BY length(name), name")
        users = Session.scalars(select(User).from_statement(by_length))
        return [user.name for user in users]  # User objects
```

```python title="run_sql.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

with LifespanTestClient(app) as client:
    for name in ("Grace", "Ada", "Alan"):
        client.post("/api/users", json={"name": name})
    print(client.get("/api/users/initials").json())
    print(client.get("/api/users/initials", params={"at_least": 2}).json())
    print(client.get("/api/users/shortest-first").json())
```

Delete `app.db`, then run `uv run python run_sql.py`:

```text
[{'letter': 'A', 'total': 2}, {'letter': 'G', 'total': 1}]
[{'letter': 'A', 'total': 2}]
['Ada', 'Alan', 'Grace']
```

SQL text goes around the model, so some things are yours to do:



| Your SQL | What happens |
| --- | --- |
| Contains a caller value | Pass it as a parameter, such as `:at_least`. A value inside the text allows SQL injection |
| Inserts a row | Python defaults do not run. Set every required column, also `created_at` and `updated_at` |
| Changes a model with a vector index | The index does not see it. Repair it: [Add vector retrieval](../06-capabilities/04-vectors.md) |
| Writes a table that the node network replicates | `ReplicationWriteForbidden`. Reads work |
| Runs in a tenant context | `PermissionError`, also for text inside a model query. Only column names pass, such as `order_by(text("name desc"))` |



The tenant rule exists because Stackemic cannot add the tenant filter to text. All tenant errors are in
[Endpoint Context](07-endpoint-context.md).

## Know what a request commits

The **root** is the endpoint or private method that the caller started. It owns
one transaction, and every nested endpoint call joins it.



| Where the code runs | What commits | `Session.commit()` there |
| --- | --- | --- |
| `POST`, `PUT`, `PATCH`, `DELETE`, or WebSocket root, and private method | Everything when the body succeeds. On error, the writes after your last commit roll back | Commits at once |
| `GET` root, stream root | Only what you commit | Commits at once |
| Nested endpoint call | The root decides | Only flushes |
| Route with idempotency | The runtime commits once, with the stored response | Raises `ExplicitCommitRefused` |
| `self.job.checkpoint(...)`, `self.job.finish(...)` | The block, when its body ends | Only flushes |
| `self.job.read()` | Nothing: it only reads | Raises `JobProtocolError` |



Job blocks: [Durable Jobs](../06-capabilities/05-durable-jobs.md). To see these
rules, add this Stack to `app.py`. Each route calls `User.post`.

```python title="app.py (add, and replace the api line)"
from sqlalchemy.exc import IntegrityError
from stackemic.errors import ConflictError

class Batch(Stack(BaseModel)):
    """Add several users."""

    @POST("/together")
    def together(self, names: list[str]):
        for name in names:
            User.post(self, name=name)  # same session, same transaction
        return names

    @POST("/one-by-one")
    def one_by_one(self, names: list[str]):
        for name in names:
            User.post(self, name=name)
            Session.commit()  # this row stays, also if a later one fails
        return names

    @GET("/peek")
    def peek(self, name: str):
        User.post(self, name=name)  # a GET keeps only what you commit
        return User.get(self)

    @POST("/strict")
    def strict(self, name: str):
        try:
            return User.post(self, name=name)
        except IntegrityError:
            Session.rollback()
            raise ConflictError("This name is taken.")

api = Stackemic(
    "users-api",
    stacks=[User, Batch],
    database=SQLite("app.db"),
    prefix="/api",
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},
    debug_errors=False,
)
app = api.app
```

```python title="run_batch.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

with LifespanTestClient(app) as client:
    client.post("/api/users", json={"name": "Ada"})

    r = client.post("/api/batch/together", json={"names": ["Bob", "Ada"]})
    print(r.status_code, client.get("/api/users").json())

    r = client.post("/api/batch/one-by-one", json={"names": ["Cy", "Ada"]})
    print(r.status_code, client.get("/api/users").json())

    r = client.get("/api/batch/peek", params={"name": "Eve"})
    print(r.json(), client.get("/api/users").json())

    r = client.post("/api/batch/strict", json={"name": "Ada"})
    print(r.status_code, r.json()["detail"]["message"])
```

Delete `app.db`, then run `uv run python run_batch.py`:

```text
500 ['Ada']
500 ['Ada', 'Cy']
['Ada', 'Cy', 'Eve'] ['Ada', 'Cy']
409 This name is taken.
```

`Ada` is taken, so `together` also loses `Bob`, while `one-by-one` keeps `Cy`.
`peek` sees `Eve` inside its transaction, then discards her.

A nested call, `Model.method(self, ...)`, shares the session, transaction, and
request context. Put a workflow in its own route-only Stack, and do not wrap an
authored Stack such as `User` in a second `Stack(...)`. A longer example:
[Share one report formatter](../02-tutorial/07-shared-report-service.md).

## Call an endpoint from Python

`api.stack(...)` runs an endpoint in process. It does not make an HTTP request,
does not need `base_url`, and binds `Session` for you. It needs a running
application lifespan.

```python title="script.py"
import asyncio

from stackemic.tooling.testing.helpers import LifespanTestClient

from app import api, User

async def main():
    print(await api.astack(User).post(name="Linus"))  # in async code

with LifespanTestClient(api.app):
    print(api.stack(User).post(name="Grace"))  # in sync code
    asyncio.run(main())
```

On a new `app.db`, `uv run python script.py` prints:

```text
{'id': 1, 'name': 'Grace'}
{'id': 2, 'name': 'Linus'}
```

A route that requires a signed-in caller needs `api.stack(User, principal=service_user)`: see
[Policies](../06-capabilities/06-request-policies.md). From another process, use
[Python Client](../06-capabilities/12-python-client.md).

## Commit before a call that leaves the database

SQLite has one writer. Calls that wait for another node, or need the writer,
refuse to run while the request holds uncommitted writes.

| Call | Error with uncommitted writes |
| --- | --- |
| `self.network` calls that wait for another node (`call`, `blobs.put`), writes to a replicated vector index, `quarantine.discard` | `NetworkTransactionError` |
| `self.files.write`, `delete`, or `adopt` on a file that peers receive | `FilesTransactionError` |

So write, `await Session.acommit()`, make the call, then write again. These
network calls also end a read-only transaction first, so loaded objects load
again when you read them. If the call fails, your first write stays: choose a
state that a retry or a repair job can find.

## Start a task from an endpoint

A task made with `asyncio.create_task` is not a nested call. Its
`api.astack(...)` calls open their own transaction. So they commit even if the
endpoint already returned or failed.

```python title="app.py (add above Batch, and import asyncio)"
TASKS: set[asyncio.Task] = set()

async def add_user(name: str):
    await api.astack(User).post(name=name)  # its own transaction
```

```python title="app.py (add to Batch)"
@POST("/later")
async def later(self, name: str):
    task = asyncio.create_task(add_user(name))
    TASKS.add(task)  # keeps the task alive
    task.add_done_callback(TASKS.discard)
    raise ConflictError("This request fails.")
```

```python title="run_batch.py (add inside the with block, and import time)"
r = client.post("/api/batch/later", json={"name": "Zed"})
time.sleep(1)  # let the task finish
print(r.status_code, client.get("/api/users").json())
```

```text
409 ['Ada', 'Cy', 'Zed']
```

The task stored `Zed` although the request failed. A task reads only committed
rows: call `await Session.acommit()` before you start a task that needs a row.

After the endpoint finishes, a `Session.commit()` in the task, outside a
stack call, raises `ExecutionScopeClosedError`. For work that must survive a restart, use
[Durable Jobs](../06-capabilities/05-durable-jobs.md).

## Read and write in async endpoints

In `async def`, a plain read or write blocks the event loop that serves every
request. Use the `await` forms, or let the request commit write.

```python title="app.py (add to User)"
    @GET("/show")
    async def show(self, id: int):
        user = await Session.aget(User, id)  # can wait for a pooled connection
        return user.name if user else None

    @POST("/start")
    async def start(self, name: str):
        user = User(name=name)
        Session.add(user)  # no SQL yet
        await Session.aflush()  # writes in a worker thread
        return {"id": user.id}

    @POST("/blocking")
    async def blocking(self, name: str):
        user = User(name=name)
        Session.add(user)
        Session.flush()  # writes on the event loop: warning
        return {"id": user.id}
```

```python title="run_async.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

with LifespanTestClient(app) as client:
    print(client.post("/api/users/start", json={"name": "Ada"}).json())
    print(client.post("/api/users/blocking", json={"name": "Bob"}).json())
    print(client.get("/api/users/show", params={"id": 1}).json())
```

Delete `app.db`, then run `uv run python run_async.py`:

```text
{'id': 1}
{'id': 2}
Ada
```

`blocking` also warns, even with no other writer, once for each source line:

```text
app.py:39: ServingLoopWriteWarning: Synchronous SQLite write on the server
event loop: 'INSERT INTO users (...) VALUES (...)'. ...
```



| Operation | Runs on | When it must wait |
| --- | --- | --- |
| `Session.get(...)` or `Session.query(...)` in `async def` | The event loop | No free connection: fails at once with `database_pool_exhausted`. SQLite lock: at most 100 ms |
| `await Session.aget(Model, identity)` | The loop, or a worker thread when the pool is full | For a connection, up to `pool_timeout_seconds` |
| `Session.flush()`, `Session.commit()`, autoflush, or `self.jobs.enqueue(...)` in `async def` | The event loop, with the warning | For the write lock, up to `busy_timeout_seconds`. No other request runs |
| `await Session.aflush()`, `await Session.acommit()`, `await self.jobs.aenqueue(...)` | A worker thread, in the same transaction | For the write lock, up to `busy_timeout_seconds` |
| The request commit, and `def` endpoints | A worker thread | Up to the same two limits |



The same rule covers WebSocket handlers, request policies, and `async def`
private methods.

In tests, `SQLite("app.db", serving_loop_writes="refuse")` raises
`ServingLoopWriteRefused` (500) before such a write runs, also without
contention. With debug errors on, as in `dev`, the response code is
`serving_loop_write_refused`.

In an async test that runs the lifespan in its own loop, `await api.astack(...)`
marks that loop as serving. After it, write fixtures with
`await asyncio.to_thread(...)`.

## Create and change the tables

`SchemaManagementConfig(mode=...)` sets what a start does to the database.

| Mode | Start does | Default when |
| --- | --- | --- |
| `bootstrap` | Upgrades to the Alembic heads. Without revision files, builds from the models. Warns if the models differ from the revisions | The runtime mode is `dev`. Production rejects it |
| `verify` | Only reads. Needs revision files and a database at the heads | The runtime mode is `prod` |

Set the runtime mode with `Stackemic(mode="dev")` or `STACKEMIC_ENV=dev`. The
default is `prod`, and CI or pytest ignores the variable, but not `mode=`. Run
schema changes before startup, never from request code.

```bash
uv run stackemic migrate init --app app:app       # write the Alembic files, once
uv run alembic revision --autogenerate -m "add email"  # revision from the models
uv run alembic upgrade heads                      # apply it
uv run stackemic migrate upgrade --app app:app    # production: backup and fence
```

The commands import your app, so they use its mode. If the code sets no `mode=`, set
`STACKEMIC_ENV=dev` in a development shell. All commands, and the first revision:
[Schema Lifecycle](../09-operate/05-schema-lifecycle.md).

## Fix common failures



| You see | Why | Do this |
| --- | --- | --- |
| `TypeError: database is required. ...` | No `database=` | Pass `database=SQLite("app.db")` |
| `ValueError: File-backed schema verification requires an explicit absolute existing project_root.` | A file database started outside `dev` mode. `stackemic migrate` shows it as `migration_internal_error: ValueError` | Locally, pass `mode="dev"`, or set `STACKEMIC_ENV=dev`. In production, pass `project_root` as an absolute path |
| `SchemaValidationError: No application revisions in ...` | A `verify` start found no revision files | [Write the first revision](#create-and-change-the-tables) |
| `RuntimeError: No Session bound. ...` | `Session` used outside an endpoint | Call the endpoint with `api.stack(...)` |
| `RuntimeError: Managed execution is unavailable outside the Stackemic ASGI lifespan.` | `api.stack(...)` without a running app | Run it inside the lifespan |
| `RuntimeError: Synchronous managed execution cannot run on the application resource loop thread; ...` | `api.stack(...)` on that loop | `await api.astack(...)` |
| `ValueError: ... requires file-backed SQLite` | `"wal"` or pool options in memory | Pass a file path |
| `SQLiteBusyTimeoutWarning` at startup | `busy_timeout_seconds` reaches `request_timeout_seconds` (default 30) | Lower `busy_timeout_seconds` |
| `SQLiteJournalModeError` | SQLite did not switch the file to the configured `journal_mode` | Check that the disk supports WAL |
| `database_busy` (503, retryable) | The lock stayed taken too long, also on a WAL snapshot conflict | Commit sooner, write in a worker thread, or raise `busy_timeout_seconds` |
| `database_owned_by_other_runtime` at startup | Another runtime uses the SQLite file | Stop it, or give each profile its own database. [Troubleshooting](../09-operate/08-troubleshooting.md) |
| `database_pool_exhausted` (503) | No pooled connection is free | `await Session.aget(...)`, a `def` endpoint, or a bigger pool |
| 500 for a `UNIQUE constraint failed` | SQLite constraint errors have no HTTP mapping | Catch `IntegrityError` and raise `ConflictError`, as `strict` does |



## Next step

[Build your first application: the task tracker](../02-tutorial/01-first-app.md) and
[Migrations and Recovery](../09-operate/04-migrations-and-recovery.md).
