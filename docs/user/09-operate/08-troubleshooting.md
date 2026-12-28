# Troubleshooting

Find your symptom, run one check, fix the cause, and run the same check again.
Use the same application name and database as the process that fails.

## Check the installation and the runtime first

```bash
stackemic doctor --distributions
stackemic runtime status "users-api"
curl -i http://127.0.0.1:8000/_stackemic/health
curl -i http://127.0.0.1:8000/_stackemic/ready
```



| Check | What it tells you |
| --- | --- |
| `stackemic doctor` | Stackemic and SQLAlchemy import. `--verbose` (`-v`) shows details. `--distributions` compares the versions of the official packages. |
| `stackemic runtime status <app>` | The state of the runtime, its `database`, locks, and other profiles |
| `/_stackemic/health` | The process answers |
| `/_stackemic/ready` | The process can take traffic. If not: HTTP 503 and a `code`. |



The examples on this page use this application:

```python title="app.py"
from stackemic import BaseModel, POST, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite

class User(Stack(BaseModel)):
    __tablename__ = "users"
    email: str

    @POST
    def create(self, email: str):
        user = User(email=email)
        Session.add(user)
        Session.flush()
        return user

    def get(self):
        return {"users": [user.email for user in Session.query(User).all()]}

api = Stackemic(
    "users-api",
    stacks=[User],
    database=SQLite("users.db"),
    prefix="/api",
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
```

Call it without a server:

```python title="check.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

with LifespanTestClient(app) as client:
    created = client.post("/api/users/create", json={"email": "ada@example.com"})
    print(created.status_code, created.json()["email"])
    print(client.get("/api/users").json())
    print(client.get("/_stackemic/ready").json()["code"])
```

```text
201 ada@example.com
{'users': ['ada@example.com']}
ok
```

## Startup fails

### The application raises during import

When `app.py`, or a module that it imports, raises, the launcher names the root
exception and the service log:

```text
Stackemic application runtime 'users-api' failed: code=application_runtime_startup_failed; ...
startup_error=Application source file failed to execute: /work/users-api/app.py: KeyError: 'API_KEY';
cause=KeyError: 'API_KEY'. See /home/me/.cache/stackemic/application-runtimes/users-api-.../service.log.
```

The service log has the full traceback. `startup-error.json` in the runtime home
keeps the cause too. Fix the import error and run the command again.

### The start times out

A first command starts the runtime and waits for it. Large imports can exceed
the startup budget:

```text
Stackemic application runtime 'users-api' failed: code=application_runtime_startup_timeout; ...
runtime_startup_phase=app_import_started; ... The runtime did not become ready within
120 s; it may still be starting, and a later command can reach it. To wait longer,
raise STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS.
```

Read the `stackemic runtime startup: phase=` lines in the service log.



| You see | Why | Do this |
| --- | --- | --- |
| The phase moves forward | The runtime is slow, not broken | Wait for `ready`, or raise `STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS` |
| The phase stays, and the log has a traceback | Import or lifespan error | Fix the error |
| `Runtime busy (event loop stalled)` | The runtime answers probes too late | Look for `event loop stalled` in the service log |
| `application_runtime_child_exit` | The launcher child exited with a non-zero code, or before a runtime held the service lock | Read the service log |
| `application_runtime_active_unreachable` | The runtime recorded `ready` but does not answer | Run `stackemic runtime stop <app>`, then start again |
| `application_runtime_replacement_timeout` | The previous runtime is still stopping | Run `stackemic runtime stop <app>` to force it |



### A supervised runtime does not start

Codes of `stackemic runtime service` ([Runtime Tools and DevTools](09-runtime-tools.md))
start with `application_runtime_supervisor_`:



| Code ends with | Do this |
| --- | --- |
| `environment_mismatch` | Run `service install <app>` from the environment that must own the runtime |
| `registration_invalid` | Run `service install <app>` or `service uninstall <app>` |
| `start_unsupported` | Use `--starts-at login`, or run `loginctl enable-linger` |
| `start_failed`, `command_failed`, `unavailable`, `timeout` | Check the system command that the message names, then retry |
| `unsupported`, `isolated` | No supervisor for this platform or isolated runtime root: use your own |
| `interpreter_missing` | On Windows, repair Python: `pythonw.exe` is missing |
| `environment_file_invalid` | Fix the environment file, for example use an absolute path |
| `app_not_installed`, `app_name_invalid` | Install the application, or correct its name |



## Readiness fails

Health routes are off by default in `prod` mode: the path answers 404. With
`loopback`, a request from another address without a valid token gets HTTP 403:

```text
403 {"detail":{"error":"runtime_tools_access_denied","route":"/_stackemic/ready"}}
```

Call from the machine, or send the configured token. See
[Runtime Tools and DevTools](09-runtime-tools.md).



| `code` with HTTP 503 | Why | Do this |
| --- | --- | --- |
| `database_unavailable` | The database cannot be read | Check `database=` and the path of the process |
| `schema_not_ready` | The database is not at head | See "Schema and migration errors" |
| `plugin_readiness_failed` | A plugin check failed or raised, or returned a code that is not in this table | Read the service log and fix that dependency |
| `vector_readiness_failed`, `lancedb_unavailable`, `sqlite_vectors_unavailable` | The vector backend is not usable | Before you write again, check the model, dimensions, and metric. [Add vector retrieval](../06-capabilities/04-vectors.md) |
| `job_runtime_failed` | The durable-job runtime failed | Read the service log, then restart |
| `session_probe_unavailable`, `session_probe_failed` | No session, or `SELECT 1` failed | Check the database |
| `probe_timeout` | The checks took longer than `readiness_timeout_seconds` (default 0.25 s) | Find the slow dependency |
| `config_missing`, `routes_missing` | The application has no configuration or no route | Check `stacks=[...]` |



## Runtime ownership and stop

### The app says that it is disabled

A client call, a start, or a tool call fails with this message:

```text
application_runtime_disabled: Application 'users-api' is disabled since 2026-12-27 23:15: memory bug while indexing.
A user disabled it. An agent must report this and must not enable it.
To enable it, run: stackemic runtime enable users-api
```

Someone ran `stackemic runtime disable` for this application and this runtime profile. A retry
gives the same answer. Check that the reason does not apply now, then run the command of the
message. The next call starts the application, and an open MCP session needs no reconnect.

A message that says that the marker is not valid names the file. The application stays disabled
until the same `enable` command removes that file. See "Keeping an application stopped" in
[Runtime Tools and DevTools](09-runtime-tools.md).

### A stop times out

`stackemic runtime stop` waits for the process to exit. When `--timeout` ends
first, the receipt has `"outcome": "failed"` and the code
`application_runtime_stop_timeout`:

```text
Timed out waiting for the application runtime to stop; last state was stopping.
Run the stop again to force it.
```

The runtime gives open requests `shutdown_timeout_seconds` (default 5 s), then cancels them and
logs each one:

```text
Cancelled WEBSOCKET Feed.watch: the runtime stopped before the request ended.
```



| You want | Do this |
| --- | --- |
| End the runtime at once | Run `stackemic runtime stop <app>` again. The receipt has `"forced": true`. |
| Fix a handler that never ends, such as a WebSocket that never reads its socket | See [Streaming and WebSockets](../06-capabilities/09-streaming-and-websockets.md) |
| `shutdown_timeout_seconds` is more than half of `--timeout` | Raise `--timeout` |



### A stop reports `absent` while the application runs

`stop` acts on one profile. A source checkout and the installed application use
different profiles. Read `profile` and `other_profiles` in the receipt:



| `other_profiles` | Meaning | Next step |
| --- | --- | --- |
| Empty | No runtime of the application runs | None |
| Has `"profile": null` | The installed application runs | `stackemic runtime stop <app> --profile default` |
| Has a `dev-…` profile | A source checkout runs | `stackemic runtime stop <app> --profile <that profile>` |



### `database_owned_by_other_runtime`

One runtime at most uses each SQLite file, whatever its profile. A host also
holds the database of each application that it mounts in `preserve` mode. The
message names the owner: application, profile, pid, and runtime home.



| Owner in the message | Next step |
| --- | --- |
| `the default profile`, and you start a checkout | Scope data with `runtime_profile(app_name)` ([Production](03-production.md)), or run `stackemic runtime stop <app> --profile default` |
| A `dev-…` profile, and you start the installed application | `stackemic runtime stop <app> --profile <that profile>` |
| Another application | It mounts yours in `preserve` mode, or both use one file. Stop it, or give each application its own database. |
| `the migration of application …` | Wait until `stackemic migrate upgrade` ends |
| `another process` | The owner exited during the check. Start again. |



`stackemic runtime status <app>` shows the `database`. Each entry of
`other_profiles` also has `database` and `same_database`. The operating system
frees the database when its runtime exits or crashes.

### Another installation runs the runtime

Two installations that are not source checkouts, such as a uv tool and a
virtual environment with the wheel, share one runtime. A newer installation
replaces it, and so does any installation if the first one is uninstalled.

Otherwise, `stackemic launch <app> asgi`, `mcp`, or `cli` (also from the Vite plugin) prints that it hands
off to the CLI of the running installation, and uses that runtime. Other
clients fail with `application_runtime_identity_conflict`:

```text
Another installation of app 'users-api' runs the shared runtime: the runtime runs from
/home/me/.local/share/users-api/app (version 1.4.0), and this client runs from
/home/me/envs/users-api (version 1.4.0). This client will not replace that runtime.
Stop it with `stackemic runtime stop users-api`, or use the same installation.
```

`client.log` in the runtime home records both identities. To run the code of
your installation, stop the runtime and launch again.

## A request is cut or a launcher waits



| You see | Why | Do this |
| --- | --- | --- |
| HTTP 503 `application_runtime_stopping`, `retryable: true` | A runtime stop cancelled the request | Retry. It reaches the new runtime. |
| JSON-RPC error with `data.code` `application_runtime_request_interrupted` | The stdio MCP relay got no answer to a tool call | Retry the call |
| `Application runtime closed the connection before the response ended` | The runtime stopped during the request. The CLI exits 1. | The request may have run: check what it changed, then run it again |
| `application_runtime_stale_client` | The installed app changed and the launcher's runtime stopped | Start the launcher again |
| `application_runtime_generation_changed` | Another runtime generation runs | Start the launcher again |



`stackemic launch <app> asgi` prints this line every 15 seconds while the runtime
has not granted its port:

```text
Waiting for listener_lease of HOST:PORT; runtime pid N; T s elapsed.
```

```bash
stackemic runtime status "users-api"
stackemic runtime stack "users-api" --timeout 10
```

`status` shows `asgi_listeners` with `leases` and `open_connections`, and which
lock is held. `stack` shows where each asyncio task waits. If neither answers,
the event loop is blocked: read the `event loop stalled` warnings. The launcher
gives up after `STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS` with
`application_runtime_listener_lease_timeout`.

## MCP and generated clients

### A tool fails after an app change

An installed MCP relay (`stackemic launch <app> mcp`, `<app>-mcp`, or
`stackemic-fastmcp`) recovers by itself: it finds or starts the new runtime and
sends the request again.

It fails, and you restart the MCP client, only if the selected server is not
exposed, its authentication contract changed, or the relay cannot start the app.

An upgrade can remove the environment of a relay that still runs, for example a
deployment that puts each version in its own folder. The relay then follows the
path of the `<app>-mcp` command that started it:

```text
~/.local/bin/users-api-mcp ──link──▶ users-api/v2/bin/users-api-mcp
                                     users-api/v2/bin/python   ◀── the relay uses this one
                                     users-api/v1/             ◀── removed
```

When that path leads to no environment, for example after `uv tool uninstall`,
the request fails:

```text
The Python environment of this MCP server was removed:
'/home/me/.local/share/uv/tools/users-api/bin/python' does not exist. Restart the MCP client.
```

Other sessions keep working, because this relay does not touch the shared
runtime. Install the app again if you still need it, then restart the MCP client.

### MCP tools take a long time to connect

A session that joins a running app skips the resolver, so it reads few files. A
slow connection means that the session ran the resolver, or that the app itself
was starting:



| Situation | What the session waits for |
| --- | --- |
| The app does not run yet | The resolver and the complete app startup |
| First session after an install, an upgrade, or a restart | The resolver, which reads every installed file of the app |
| Source checkout with edited files | The resolver, after each edit |
| Windows, or `STACKEMIC_APPLICATION_CONTEXT_FD` | The resolver, in each session |



When the MCP client stops the server at its connect timeout, connect again: the
runtime that started keeps running, and the next session joins it.

### A tool is unknown

List the servers and tools that the application exposes:

```python title="tools.py"
import asyncio

from stackemic import Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.databases import SQLite

from app import User

api = Stackemic(
    "users-api",
    stacks=[User],
    database=SQLite("users.db"),
    adapters=[FastMCPAdapter()],
    mode="dev",
)
api.fastmcp.server("client", endpoints="User.create", access="public")

async def main():
    print(api.mcp.names())
    async with api.app.router.lifespan_context(api.app):
        async with api.mcp.client("client") as client:
            print([tool.name for tool in await client.list_tools()])

asyncio.run(main())
```

```text
('client',)
['user_create']
```

Check the `endpoints` and `access` of that server before you change transport
settings. See [FastMCP](../08-adapters/03-fastmcp.md).

### The native MCP relay does not run

```text
Error: The native MCP relay '/home/me/.local/share/uv/tools/users-api/bin/stackemic-fastmcp' is not installed. Install stackemic-fastmcp-relay for this platform.
```

Prebuilt relay wheels exist for Linux x86_64 and aarch64 (glibc 2.28 or later, or
musl 1.2 or later), macOS arm64 and x86_64, and Windows x86_64 and ARM64.



| You see | Do this |
| --- | --- |
| The relay is missing on a supported platform | `pip install --force-reinstall stackemic-fastmcp` |
| The relay is missing on another platform | `pip install stackemic-fastmcp-relay`. pip builds it, and downloads a temporary Rust toolchain if needed. |
| `stackemic-fastmcp could not find the Python interpreter of its environment; pass --python.` | The relay was copied out of its environment. Start it from there, or pass `--python <path>`. |



### The generated client cannot find the application

Check that the backend `project_key` equals the frontend `projectKey`. Then
compare the artifact path, cache root, and SHA-256 digest that the Vite plugin or
`stackemic-client sync` reports.



| You see | Do this |
| --- | --- |
| The artifact is absent | Start or synchronize the backend first |
| The identity or digest differs | Give both processes the same `STACKEMIC_CACHE_DIR` |



## A request is rejected

### 404

List the routes of the application:

```python
from app import api

for route in api.config.routes:
    print(route.http_method, route.path, route.owner, route.method_name)
```

```text
POST /api/users/create User create
GET /api/users User get
```

If your route is absent, check `stacks=[...]` and the method decorator. If it is
there, check the `prefix` in the request. An unknown path answers plain
`Not Found`.

### 415 and 422

Add to `check.py`, inside the `with` block:

```python
missing = client.post("/api/users/create", json={})
wrong = client.post("/api/users/create?email=a", json={})
text = client.post("/api/users/create", content=b"a", headers={"content-type": "text/plain"})
for response in (missing, wrong, text):
    detail = response.json()["detail"]
    print(response.status_code, detail["code"])
    print(detail.get("details", {}).get("errors"))
```

```text
422 missing_required_parameters
[{'code': 'required', 'message': 'Field is required', 'field': 'email'}]
422 request_transport_mismatch
[{'code': 'wrong_location', 'message': 'Expected field in body, not query', 'field': 'email'}]
415 unsupported_media_type
None
```

Nothing was written. Send the field where the error says, as JSON. Keep submitted
secrets out of your logs.

### 401 and 421 on a public address



| Answer | Why |
| --- | --- |
| `401` from `/mcp/<server>` | The server needs a token, or refused this one |
| `421 Misdirected Request` | The `Host` header is not `public_origin`, a loopback name, or one of `allowed_hosts` |



See [Serve remote MCP clients](../03-guides/06-remote-mcp.md).

### 403



| 403 `message` | Why |
| --- | --- |
| `Authentication required` | No token, or the token is invalid |
| `Missing required permission(s): ['admin']` | The user does not hold the permission |



Auth and security ([Security](02-security.md)) has an application
that shows both. Do not disable auth to make a test pass.

## SQLite is busy or locked



| You see | Why | Do this |
| --- | --- | --- |
| 503 `database_busy`, retryable | Another transaction holds the lock too long | Find the holder, below |
| 503 `database_pool_exhausted` | No pooled connection is free | See [Production](03-production.md) |
| `ServingLoopWriteWarning`, or 500 `serving_loop_write_refused` | A synchronous write ran on the event loop | See "A write on the event loop" |
| 503 `request_timeout`, then `database is locked` | A detached handler keeps the write lock | See "A request timeout leaves the lock held" |



### Find the lock holder

Each `database is locked` error logs one warning with the waiting operation and
the open transactions, writers first:

```bash
grep "SQLite database is locked" service.log
```

An owner reads like `Items.create request 7f3c`, `durable job store`, or
`node network`, with its start time and statements.



| The warning shows | Do this |
| --- | --- |
| Readers wait for a writer | Set `journal_mode="wal"` on a local file |
| One owner keeps a write transaction open for seconds | Commit sooner, or do slow work before the first write |
| No open transaction in this process | Find the other process: a CLI command, a migration, or a second runtime |



The options are in [SQLite Options](../10-reference/05-sqlite-options.md). On
`StackemicHttpError`, `retryable` tells a client to try again.

### A write on the event loop

An `async def` endpoint or private method, a WebSocket handler, or a request
policy ran a synchronous write. The server answers nothing else while it waits
for the lock. By default the write runs with a warning; with
`SQLite(..., serving_loop_writes="refuse")` it does not run.

```bash
grep "Synchronous SQLite write on the server event loop" service.log
```



| The write in the message | Do this |
| --- | --- |
| `Session.flush()`, or a query that autoflushes | `await Session.aflush()` |
| `Session.commit()` | `await Session.acommit()`, or let the request commit |
| `INSERT INTO _stackemic_jobs`, from `self.jobs.enqueue(...)` | `await self.jobs.aenqueue(...)` |
| Many writes in a long method | Make the method `def`: it runs in a worker thread |
| A test or script that writes on a loop after `await api.astack(...)` | `await asyncio.to_thread(...)` |



The rules are in [Session and Database](../04-basics/03-session-and-database.md).

### A request timeout leaves the lock held

A synchronous (`def`) handler or private method that passes its deadline keeps
running in its worker thread. Its open transaction holds the write lock until it
returns.

```bash
grep -A 30 "stackemic.sync_workers.detached" service.log
grep -A 30 "stackemic.sync_workers.shutdown_incomplete" service.log
```

Each record names the operation and prints the thread stack. The last frames show
where it waits.



| The stack shows | Why | Do this |
| --- | --- | --- |
| `cursor.execute` | A long statement. Stackemic interrupts it at the deadline and rolls back. | Shorten it, or raise `resilience.timeout_seconds` |
| A SQLite lock wait | Another writer holds the lock | Keep `busy_timeout_seconds` below `request_timeout_seconds` (else `SQLiteBusyTimeoutWarning`) |
| `time.sleep`, a network call, a wait on a thread | Slow work inside the transaction | Move it out, or call `self.raise_if_cancelled()` between steps |
| A future or lock of your code | A deadlock | Fix the wait |



A private method takes its deadline from the `__resilience__` of its class. See
[Route Resilience](../06-capabilities/08-route-resilience.md).

## Schema and migration errors

Stop the runtime, then compare the two revisions from the project root:

```bash
alembic current   # revisions that the database records
alembic heads     # revisions that the project files define
```

The database is at head when both print the same. Do not edit tables by hand, and
do not delete a database that holds data you need.



| You see | Why | Do this |
| --- | --- | --- |
| `FAILED: No 'script_location' key found in configuration.` | No `alembic.ini` in this folder | Go to the project root, or run `stackemic migrate init --app module:attribute` |
| `schema_not_ready` | Verify mode, and the database is not at head | Run `stackemic migrate upgrade --app module:attribute`. For an installed wheel, use its Python environment. |
| `schema_not_ready` after a rollback of the release | A newer release upgraded the database | Deploy that release again, or restore its upgrade backup |
| `database_missing` | Verify mode never creates the file or its folder | Check `database=`, or see "Restore a backup" in [Migrations and Recovery](04-migrations-and-recovery.md) |
| `schema_revisions_missing` | `migrations/versions/` has no revision | In development: with no `alembic.ini`, run `stackemic migrate init --app module:attribute`. Then `alembic revision --autogenerate -m "initial schema"`, read and commit it, and `alembic stamp heads`. Then run `stackemic migrate upgrade` for production. |
| `schema_lock_failed` | Another process bootstraps the same database | Wait and start again. In production, use verify mode. |
| `migration_runtime_active` | The upgrade could not stop the runtime. `details.runtime_code` says why. | `stackemic runtime stop <app> --timeout 30`, then upgrade again |
| `migration_database_owned` | A runtime of another profile or a host uses the file (`details.owner`) | Stop it (`--profile default` for `null`). For a host, upgrade the host. |
| `migration_maintenance_active` | Another upgrade runs | Wait, then compare the revisions |
| `migration_alembic_failed` | An Alembic step failed | Read the message and run the command in its hint |
| `migration_foreign_key_violation` | The upgrade breaks a foreign key. It is rolled back. | Fix the data or the revision, then upgrade again |



All migration codes are in
[Migrations and Recovery](04-migrations-and-recovery.md).

## Next steps

Set timeouts, recovery targets, and backups for your deployment:
[Production](03-production.md).
