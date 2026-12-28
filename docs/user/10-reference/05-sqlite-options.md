# SQLite options

`SQLite(...)` is the database adapter of an application. Use its options to set the journal mode, lock waits and the connection pool. For sessions and transactions, see [Session and Database](../04-basics/03-session-and-database.md).

## Open a file for several writers

```python title="app.py"
from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.tooling.testing.helpers import LifespanTestClient

class Run(Stack(BaseModel)):
    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(40))

    @POST(auth=False)
    async def start(self, name: str) -> dict:
        run = Run(name=name)
        Session.add(run)
        await Session.aflush()  # waits for the write lock in a worker thread
        return {"id": run.id}

database = SQLite("app.db", journal_mode="wal", busy_timeout_seconds=10)
app = Stackemic("runs", stacks=[Run], database=database, mode="dev").app

if __name__ == "__main__":
    with LifespanTestClient(app) as client:
        print(client.post("/runs/start", json={"name": "nightly"}).json())
        print(database.check_readiness().details)
```

```bash
python app.py
```

```text
{'id': 1}
SQLite is ready with foreign-key enforcement enabled and journal_mode=wal.
```

For HTTP endpoints plus durable jobs or the node network, use a local file with `journal_mode="wal"` and an explicit `busy_timeout_seconds`.

## Set an option

Only the first argument is positional.



| Option | Values | Default | Effect |
| --- | --- | --- | --- |
| `db_path` | file path, `":memory:"` | in memory | The database file |
| `db_url` | `sqlite:` URL | `None` | Replaces `db_path` |
| `journal_mode` | `"delete"`, `"wal"` | `"delete"` | See the next section. `"wal"` needs a file |
| `busy_timeout_seconds` | number above 0 | driver: 5 s | Longest wait for the SQLite lock. See [Lock waits](#lock-waits) |
| `serving_loop_writes` | `"warn"`, `"refuse"` | `"warn"` | What a blocking write in async code does |
| `pool_size` | integer, 1 or more | SQLAlchemy | Pooled connections. File only |
| `max_overflow` | integer, 0 or more | SQLAlchemy | Connections beyond `pool_size`. File only |
| `pool_timeout_seconds` | number above 0 | SQLAlchemy | Longest wait for a pooled connection. File only |
| `engine_options` | dict | empty | Other SQLAlchemy engine settings |
| `session_options` | dict | `expire_on_commit=False` | Settings of the SQLAlchemy `sessionmaker`, merged over the default |



A bad value raises `ValueError`, and a wrong type raises `TypeError`. The last error can wait until `Stackemic(...)` opens the database.



| Error (`ValueError`) | Cause |
| --- | --- |
| `journal_mode='wal' requires file-backed SQLite` | WAL on an in-memory database |
| `typed pool options require file-backed SQLite` | A pool option on an in-memory database |
| `pool_size must be an integer >= 1` | A number out of range. Each option has its message |
| `pool_size conflicts with engine_options.pool_size` | One setting given twice. The same applies to `max_overflow`, `pool_timeout` and `connect_args.timeout` |
| `typed pool options conflict with engine_options pool or poolclass` | Both forms of pool setup |
| `SQLite only supports sqlite URLs.` | `db_url` names another database |



## Choose the journal mode



| Mode | While a writer commits | Needs |
| --- | --- | --- |
| `"delete"` | Readers wait | Any file system |
| `"wal"` | Readers continue | A local disk. It fails on network file systems and some container bind mounts |



SQLite has one writer at a time in both modes, and Stackemic adds no lock of its own.

The adapter owns the mode: it applies `journal_mode` to each connection, so the default `"delete"` converts a WAL file. A switch fails with `database is locked` while another connection has the file open in WAL mode. When SQLite keeps another mode, the connection raises `SQLiteJournalModeError`.

- `stackemic migrate upgrade` keeps the journal mode of the database, because an upgrade runs in one transaction.
- Each connection also runs `PRAGMA foreign_keys=ON`.
- Readiness fails when foreign keys are off or the live journal mode differs.

## Lock waits

SQLite has one write lock per file, and a wait blocks its thread. A wait on the event loop that serves requests would stop all requests. So the longest wait depends on where the statement runs:



| Where it runs | Longest wait | On failure |
| --- | --- | --- |
| Event loop: a write that starts the write transaction (`Session.flush()`, `commit()`, autoflush, `self.jobs.enqueue(...)` in `async def` code, WebSocket handlers or request policies) | `busy_timeout_seconds`, and the loop serves nothing else. Emits `ServingLoopWriteWarning` | `database_busy` (503, retryable) |
| Event loop: reads, and writes of a transaction that took the lock in a worker thread or with `BEGIN IMMEDIATE` | 100 ms, or `busy_timeout_seconds` if shorter | `database_busy` |
| Worker thread: `def` endpoints and private methods, `await Session.aflush()`, `await Session.acommit()`, `await self.jobs.aenqueue(...)`, request preflights such as idempotency, the request commit, durable jobs, the node network | `busy_timeout_seconds` | `database_busy` |
| Thread without an event loop: scripts, CLI commands | `busy_timeout_seconds` | `sqlalchemy.exc.OperationalError` |



### Find blocking writes

In `app.py`, replace the `await Session.aflush()` line with `Session.flush()`. The first call warns, also with no other writer:

```text
app.py:16: ServingLoopWriteWarning: Synchronous SQLite write on the server event loop:
'INSERT INTO runs (name, created_at, updated_at) VALUES (?, ?, ?)'. It waits for the
SQLite write lock on the loop thread, up to busy_timeout_seconds, and the loop serves
no other request meanwhile. In async code, write with await Session.aflush() ...
```

The default warnings filter shows it once per line. In tests, add `serving_loop_writes="refuse"`: the write does not run, and the request answers 500 with code `serving_loop_write_refused`.

To fix it, use a `def` endpoint, let the request commit write, or await the async form:

```text
serving event loop                       worker thread
await Session.aflush()  ───────────────▶ INSERT waits for the write lock
  (other requests are served)
run.id is set           ◀─────────────── INSERT done
request commit          ───────────────▶ COMMIT
```

Work that runs for minutes before it writes belongs in a [Durable Jobs](../06-capabilities/05-durable-jobs.md).

## Find who holds the lock

Each `database is locked` error logs one warning on the logger `stackemic.databases.sqlite`. Here `Job.hold` flushes a row and then sleeps, and `Run.start` waits:

```text
SQLite database is locked: Run.start on thread AnyIO worker thread waited for
'INSERT INTO runs (name, created_at, updated_at) VALUES (?, ?, ?)'. Open transactions:
Job.hold (write, thread stackemic-sync-worker, started 2026-12-23T15:33:09.919+00:00,
open 2.51 s, statements: INSERT INTO runs (name, created_at, updated_at) VALUES (?, ?, ?))
```

An owner is an endpoint or method (with the request id, if any), the durable job store or the node network. Writers come first, and statements have no values. With no open transaction, the warning says that another process or an outside connection holds the lock.

When such an error names a write transaction that is open for 1 s or longer, the logger also writes the stack of its thread, once per transaction:

```text
SQLite write transaction of Job.hold is open 2.51 s on thread
stackemic-sync-worker. Its thread runs:
  ...
```

## A stopped handler and its lock

A `def` handler that passes its request deadline continues in its worker thread ([Route Resilience](../06-capabilities/08-route-resilience.md)). An open transaction keeps the write lock. Other writes wait up to `busy_timeout_seconds`, then get `database_busy`.



| Situation | What happens |
| --- | --- |
| The handler is stopped (deadline, caller cancel, shutdown) while its session runs a statement | Stackemic interrupts it: `sqlite3.OperationalError: interrupted`, then rollback frees the lock |
| It waits for a lock, or runs Python with its transaction open | Nothing can stop it. The lock stays until it returns |
| `busy_timeout_seconds` (or the 5 s driver default) is at least `request_timeout_seconds` | `Stackemic(...)` warns. A blocked caller gets `request_timeout`, not `database_busy`, and its handler can still take the lock later |



With `busy_timeout_seconds=60` and the default request timeout:

```text
app.py:21: SQLiteBusyTimeoutWarning: SQLite busy_timeout_seconds (60 s) reaches
request_timeout_seconds (30 s). A write that waits for the lock passes the request
deadline first: ...
```

Lower the busy timeout, or raise `resilience.timeout_seconds` for the slow operation. In tests, `-W error::stackemic.core.errors.SQLiteBusyTimeoutWarning` makes it an error.

## Full connection pool

A file database uses `ServingLoopQueuePool`, the SQLAlchemy queue pool with one change: a checkout on the serving event loop never waits.



| Where the checkout runs | When no connection is free |
| --- | --- |
| Event loop: async endpoints, WebSocket handlers, request policies | Fails at once: `database_pool_exhausted` (503, retryable) |
| Worker thread: `def` endpoints, a `Session.aget(...)` read that the loop refused | Waits `pool_timeout_seconds`, then `database_pool_exhausted` |
| Thread without an event loop | Waits `pool_timeout_seconds`, then `sqlalchemy.exc.TimeoutError` |



Only that request fails. The loop error, `ServingLoopCheckoutRefused`, is a subclass of `sqlalchemy.exc.TimeoutError`. A `pool` or `poolclass` in `engine_options` replaces this pool, so loop checkouts wait again. An in-memory database uses one shared connection.

## File location



| You write | The file |
| --- | --- |
| A relative `db_path` or `db_url` file | Under the application `project_root`, symlinks resolved |
| `~/data/app.db` | In your home directory |
| `sqlite:///data/my%20app.db` | Literally `data/my%20app.db`: no percent decoding, and `#` stays in the name |
| `sqlite:///file:...?uri=true` | A SQLite URI: SQLite decodes percent escapes |
| A name with `?` | Refused: `A SQLite database path must not contain '?'.` |



The node network key and blob directories use the same name, such as `data/my%20app.db.network`.

`database.build()` before `Stackemic(...)` has no project root: a relative file follows the working directory, and `~` in `db_url` stays literal. `Stackemic(...)` accepts that adapter only if it opens the same resolved file with equal driver options. Otherwise it raises `RuntimeError` and leaves your project file untouched. A relative `file:` URI never matches.

## Related guides

- [Schema Management Reference](11-schema-management.md): how tables are created and checked.
- [Troubleshooting](../09-operate/08-troubleshooting.md): diagnose a running application.
