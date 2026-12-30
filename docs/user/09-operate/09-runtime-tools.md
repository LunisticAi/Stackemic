# Runtime Tools and DevTools

Runtime tools are internal routes under `/_stackemic/` for health, readiness, and local DevTools.
Use them to probe a deployment and control who reaches the probes. Production exposes none by
default.

## Probe a running application

```python title="app.py"
from stackemic import GET, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column

class User(Stack(BaseModel)):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)

    @GET(auth=False)
    def count(self):
        return Session.query(User).count()

api = Stackemic(
    "users-api",
    stacks=[User],
    database=SQLite("users.db"),
    mode="dev",
)
```

```python title="probe.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import api

with LifespanTestClient(api.app) as client:
    for path in ("health", "ready"):
        response = client.get(f"/_stackemic/{path}")
        print(path, response.status_code, list(response.json()))
```

`python probe.py` prints this on standard output:

```text
health 200 ['status', 'name', 'version', 'activations', 'sync_workers']
ready 200 ['ok', 'code', 'checked_at', 'activations', 'sync_workers']
```

## Open probes in production

In `app.py`, change the mode and name a token for the probe. This run uses
`database=SQLite(":memory:")`: a file database in `prod` needs Alembic revisions and `project_root`
first ([Schema Lifecycle](05-schema-lifecycle.md)).

```python
    mode="prod",
    runtime_tools={"prod": {"health": True, "tokens": ["probe-secret"]}},
```

```python title="probe.py"
token = {"Authorization": "Bearer probe-secret"}
with LifespanTestClient(api.app) as client:
    refused = client.get("/_stackemic/health")
    print(refused.status_code, refused.json())
    print(client.get("/_stackemic/health", headers=token).status_code)
    ready = client.get("/_stackemic/ready", headers=token)
    print(ready.status_code, ready.json()["code"])
    print(client.get("/_stackemic/runtime", headers=token).status_code)
```

```text
403 {'detail': {'error': 'runtime_tools_access_denied', 'route': '/_stackemic/health'}}
200
200 ok
404
```

`devtools` is off, so the last call answers 404.

## Choose the routes of each mode



| Route | Exists when | Answers |
| --- | --- | --- |
| `GET /_stackemic/health` | `health` | The process is up. Always 200. |
| `GET /_stackemic/ready` | `health` | 200 when the application can serve, else 503 |
| `GET /_stackemic/runtime` | `devtools` | Runtime identity, only for a registered runtime |
| `GET /_stackemic/artifacts` | `devtools` | Client artifacts, with the project root path |
| `GET /_stackemic/devtools/view` | `devtools` | The DevTools data |



`runtime_tools` takes a profile name or one mapping per mode:

```python
runtime_tools="dev"  # the built-in dev profile, whatever the mode

runtime_tools={
    "dev": {"devtools": False},  # keys that you omit keep the built-in value
    "prod": {"health": True, "tokens": ["probe-secret"]},
}
```

`None` (the default) and `"auto"` take the built-in profile of the resolved mode. A mapping without
the branch of that mode does too.



| Branch key | Type | Built-in `dev` | Built-in `prod` | Effect |
| --- | --- | --- | --- | --- |
| `health` | bool | `True` | `False` | Mounts health and readiness |
| `devtools` | bool | `True` | `False` | Mounts the three DevTools routes |
| `loopback` | bool | `True` | `False` | Lets direct local requests in without a token |
| `tokens` | list of strings | none | none | Bearer tokens that let a request in |



Another branch name raises `TypeError`. So does a wrong key or type, but only in the branch of the
current mode: a `prod` typo fails only in `prod`. Another profile name raises `ValueError: runtime_tools must be one of: auto, dev, prod`.

Tracebacks in responses depend on `debug_errors`, not on these tools: omitted, they show in `dev` only.

## Know who gets in

With `loopback` on, as in `dev`:



| Request | Result |
| --- | --- |
| Loopback client, loopback or no `Host`, no proxy header | 200 |
| The same with `X-Forwarded-For`, or `Host: api.example.com` | 403 `runtime_tools_access_denied` |
| Any request with a bearer token from `tokens` | 200 |



The proxy headers are `Forwarded`, `Via`, `X-Client-IP`, `X-Forwarded-For`, and `X-Real-IP`. A probe
through a reverse proxy therefore needs a token.

## Set the runtime mode

`mode` is `"auto"` (the default), `"dev"`, or `"prod"`. In `auto`, Stackemic reads the environment:

```text
CI, GITHUB_ACTIONS or PYTEST_CURRENT_TEST is not empty ──▶ prod
                     │ no
                     ▼
first non-empty of STACKEMIC_MODE, STACKEMIC_ENV, APP_ENV, ENV
     dev, development, local ──────────────▶ dev
     prod, production, staging, stage, ci, test ──▶ prod
     any other value ──────────────────────▶ ValueError
                     │ none set
                     ▼
                    prod
```

`ENV=qa` raises `ValueError: Unknown runtime environment value for ENV: qa`.

## Read the health and readiness bodies



| Route | Field | Content |
| --- | --- | --- |
| health | `status`, `name` | `"ok"` and the application name |
| health | `version` | A string. It reads `unknown`, so do not depend on it |
| ready | `ok`, `code` | The verdict and its code |
| ready | `checked_at` | UTC time of the check |
| both | `activations` | Activation snapshot of the executor, `{}` when nothing is activated |
| both | `sync_workers` | `limit`, `active`, `detached`, `oldest_detached_seconds` |
| ready | `network` | `state`, and `reason` when known. Only with a node network |
| ready | `jobs` | `state`. Only with durable jobs |
| ready | `hint` | The command that repairs a database failure. It can name the project root path |



`/_stackemic/ready` answers 503 with one of these codes:



| `code` | Why | Do this |
| --- | --- | --- |
| `config_missing`, `routes_missing` | The application has no configuration or no route | Check `stacks=` |
| `session_probe_unavailable`, `session_probe_failed` | No session, or `SELECT 1` fails | Check `database=` |
| `probe_timeout` | The check passed `readiness_timeout_seconds` (default `0.25`) | Raise it, or fix the slow database |
| `database_missing`, `database_unavailable` | The database cannot be read | Read `hint` and the server log |
| `schema_not_ready` | The database is behind the revisions | Run the command in `hint` |
| `job_runtime_failed` | The durable-job runtime failed | Restart the process |
| `plugin_readiness_failed` | A plugin refuses, or returns an unknown code | Read the server log |
| `vector_readiness_failed`, `lancedb_unavailable`, `sqlite_vectors_unavailable` | The vector backend is not usable | Check that adapter |



No readiness body holds exception text or credentials.

## Read the startup report

In `dev` mode on a terminal, the server shows what the application is made of. This is
`uvicorn app:api.app` for the first application:

```text
users-api · dev · ready in 2.1 s
  Python     3.14.6, GIL on, 32 cores
  HTTP       Starlette, 1 route, /
  Database   SQLite (delete journal), schema up to date
  Jobs       off
  Limits     64 sync workers, 30 s request timeout
  Auth       off, 1 of 1 route public
```

It goes here:

```text
ready ─▶ dev mode and a terminal? ── yes ─▶ report on stderr
                  │ no
                  ▼
         logging configured? ── yes ─▶ one record of
                  │ no                 stackemic.runtime.startup
                  ▼
         one JSON line on stderr
```

With MCP servers, one more row gives their number and paths. A server of a merged application shows its name: `MCP        1 server, 2 endpoints, /mcp/agent (from billing)`.

With worker pools, one more row names each pool: `Workers    reports (4 processes, 1 endpoint)`.

- `stackemic run` and a plain `uvicorn` show it, on stderr. CLI commands, MCP stdio servers, and
  in-process calls announce nothing. The report holds no path, credential, or database URL.
- The HTTP row shows the address from `runtime_origin` or `STACKEMIC_DEVTOOLS_ORIGIN` (set by
  `stackemic run`), else the prefix.
- The log record has the event `stackemic.startup_report` and the facts in its `startup_report` field.
  It is `WARNING` with a `!` line, else `INFO`.
- `Stackemic(startup_report="off")` turns it off (default `"auto"`). `NO_COLOR` removes the colors.



| `!` notice code | Meaning | Do this |
| --- | --- | --- |
| `gil_enabled_by_import` | On free-threaded Python, an imported package turned the GIL on | Replace the package that the `RuntimeWarning` names, or accept handlers that take turns |
| `closed_routes_without_auth` | Routes refuse anonymous calls, with no `Auth` plugin and no `auth_policy` | Add one, or set `auth=False` on a public route ([Security](02-security.md)) |
| `mcp_opens_routes` | An MCP server with `access="public"` lets anonymous callers run endpoints that the HTTP API closes. The line names them | Remove `access="public"`, or select only endpoints that everybody can run ([FastMCP](../08-adapters/03-fastmcp.md)) |
| `public_routes_closed_by_root` | `policy_defaults` of the root requires a caller on routes that a merged application opens | Remove `"auth"` from them to open the routes, or keep it ([Application Composition](../05-composition/06-application-composition.md)) |
| `models_differ_from_revisions` | The models have changes that no revision contains | Write a revision ([Schema Lifecycle](05-schema-lifecycle.md)) |
| `worker_pools_off_in_memory` | `workers.py` declares pools, but the database is in memory. Every endpoint runs in the main process | Use a database file |
| `worker_routes_in_main_process` | A `*` selector of a pool matches endpoints that only the main process can run. The line names them | Nothing |
| `worker_pool_streams` | Open streams can hold every worker of a pool | Give the streams their own pool, or limit them with `max_concurrency` |



## Connect DevTools

DevTools and the Vite dev proxy find the backend through a record that a running server writes. They
need `devtools`; see [Use developer tools](../06-capabilities/13-developer-tools.md).



| Process | Registered address |
| --- | --- |
| Installed runtime | Its internal loopback port, not the public one. `runtime_origin` and `STACKEMIC_DEVTOOLS_ORIGIN` do not change it |
| Server that you start | `runtime_origin`, then `STACKEMIC_DEVTOOLS_ORIGIN`, then the single loopback port of the process |



```text
STACKEMIC_CACHE_DIR              artifacts of a project      one folder per project if you want
STACKEMIC_RUNTIME_REGISTRY_DIR   records of running apps     one folder per user
                                 default on Linux: ~/.cache/stackemic/runtimes
```

- Set `STACKEMIC_RUNTIME_REGISTRY_DIR` only to isolate a group of processes, such as a test session.
  Give each process of the group the same value.
- A server registers only after startup, when it listens on that address. A test client binds no
  socket and registers nothing.
- Without a record, `/_stackemic/runtime` answers 503. `artifacts` and `devtools/view` answer anyway.
- The record is deleted when the runtime stops; a registration also deletes records of dead processes.
  A failed write logs `Runtime registration failed` in `service.log`.

## Control an installed runtime

The CLI and MCP launchers of an installed application join one persistent runtime.

```bash
stackemic runtime status users-api
stackemic runtime stop users-api --timeout 30
```



| Command | Options and defaults | Does |
| --- | --- | --- |
| `runtime start <app>` | | Starts the runtime, or joins it |
| `runtime status <app>` | | Reports its state |
| `runtime stop <app>` | `--timeout 30` | Stops it and proves that it exited |
| `runtime stack <app>` | `--timeout 10` | Prints where each asyncio task and thread waits |
| `runtime service install <app>` | `--timeout 60`, `--starts-at login`, `--environment-file` | Starts it at login or boot |
| `runtime service status <app>` | | Reports the registration and the runtime |
| `runtime service uninstall <app>` | `--timeout 30` | Stops it and removes the registration |



Each takes `--profile` ([Production](03-production.md)). It prints JSON with
`format_version`, `operation`, `profile`, and `runtime_home`. It exits `0`, or `2` with a `code` and an
`error`. Timeouts must be positive.



| `status` field | Content |
| --- | --- |
| `status` | `absent` for a stopped application, `active`, `active_unreachable`, `identity_mismatch`, or `stopping` |
| `evidence` | Endpoint, lock, and process facts |
| `ownership` | For the `service`, `lifecycle`, and `startup` locks: `held`, `last_owner_pid`, `last_owner_alive`. Also `startup_record`: state, owner, failure code |
| `asgi_listeners` | Each serving port with its `leases` and `open_connections` (running runtime) |
| `asgi_listeners_draining` | Released ports whose connections still drain |
| `event_loop` | Lag counters |
| `worker_pools` | The state of each worker pool |
| `startup_report` | The facts and notices of the startup report, with the current GIL state |
| `disabled` | `reason`, `disabled_at`, `disabled_by`, and `marker` path, or `null`. Separate from `status` |



`held: false` with `last_owner_alive: false` is a released lock. A startup record
belongs to the client that started the runtime, so `state: ready` with `owner_alive: false` is healthy.

`stack` lists tasks and threads as `file:line in function`, with no local values or request data. A
runtime with a blocked event loop does not answer before the timeout.

`stop` succeeds after the process exit, the endpoint closure, and the lock release, or if no runtime
exists. Clients wait for a `stopping` runtime to exit before they start another.



| `stop` field | Content |
| --- | --- |
| `stop_reason` | Reason of the first request ([Runtime Bootstrap](06-bootstrap.md)) |
| `forced` | `true` when a second stop ended the runtime |
| `cancelled_requests` | `null` when no exit was recorded, as after a forced stop on Windows |



## Keep an application stopped

`disable` stops the runtime and refuses every later start, until you run `enable`:

```bash
stackemic runtime disable users-api --reason "memory bug while indexing"
stackemic runtime status users-api
stackemic runtime enable users-api
```

```mermaid
flowchart LR
    C["Client call: MCP, CLI, ASGI"] --> M{"Disabled?"}
    S["Supervisor: login, boot, crash"] --> M
    M -->|no| R["The runtime starts"]
    M -->|yes| E["application_runtime_disabled: reason and enable command"]
```



| Command | Stops the runtime | Later client call | Next login or boot |
| --- | --- | --- | --- |
| `runtime stop` | yes | starts it | starts it, with a login service |
| `runtime service uninstall` | yes | starts it | does not start it |
| `runtime disable` | yes | refused | refused |



- `disable` first writes a marker, then stops the runtime. It gives the runtime time to stop
  gracefully. A runtime that does not answer or does not end gets `SIGTERM`, then `SIGKILL`, before
  `--timeout` (30 seconds) ends. The `stop` object of the receipt shows which one ended it.
- If the runtime still does not end, the command fails. The application stays disabled, and the
  receipt says that its runtime can still run.
- A second `disable` keeps the date, and keeps the reason unless you give a new one.
- `enable` removes the marker and starts nothing. The next client call starts the application, and
  an open MCP session works again without a reconnect.
- Both commands act on one runtime profile. Neither needs a working installation of the application.
- While disabled, `runtime start` and `runtime service install` refuse with
  `application_runtime_disabled`. `migrate upgrade` and `migrate reset` work and leave it stopped.
- A running ASGI launcher prints the reason once and serves again after `enable`. The developer MCP
  server refuses `runtime.start` and `runtime.restart`, and has no tool that enables an application.

The marker is a private file in the state directory of the account, outside the cache. A cache
cleanup, a reinstall, an upgrade, and an uninstall keep it. A marker that cannot be read counts as
disabled, and `enable` removes it.



| Platform | Folder of the markers |
| --- | --- |
| Linux | `~/.local/state/stackemic/disabled-runtimes` |
| macOS | `~/Library/Application Support/stackemic/disabled-runtimes` |
| Windows | `%LOCALAPPDATA%\stackemic\State\disabled-runtimes` |



> **Note:** An installed application contains its own Stackemic version. Reinstall an application
> that has an older version, so that its clients and its runtime check the marker.

## Read the state of the worker pools

`worker_pools` has one entry for each pool that `workers.py` declares, and is `{}` without pools:

```json
{
  "reports": {
    "processes": 2,
    "running": 1,
    "idle": 1,
    "queued": 0,
    "restarted_total": 0,
    "start_seconds": 1.4,
    "workers": [
      {"pid": 41201, "rss_bytes": 131072000},
      {"pid": 41202, "rss_bytes": 130023424}
    ]
  }
}
```



| Field | Meaning |
| --- | --- |
| `processes` | Workers of the pool |
| `running`, `idle` | Workers with a call, and workers that wait for one |
| `queued` | Calls that wait for a worker |
| `restarted_total` | Workers that were replaced since the start, after a crash, a timeout, or a cancel |
| `start_seconds` | Time that the last worker needed to load the application |
| `workers` | Process ID and memory of each worker. `rss_bytes` includes memory that processes share |



A pool belongs to one server. `stackemic run --processes N` starts N servers with their own pools.
See [Worker pools](../06-capabilities/23-worker-pools.md).

## Know what happens to open requests during a stop

```text
close endpoint and listeners ─▶ wait shutdown_timeout_seconds (5)
   ─▶ cancel what remains ─▶ on_stop hooks and lifespan shutdown
```



| Open request that is cancelled | The client sees |
| --- | --- |
| HTTP, no response started | 503, `Retry-After: 1`, `code: application_runtime_stopping`, `retryable: true`. `ApplicationRuntimeClient` raises `ApplicationRuntimeStopping` |
| Event stream | The body ends, so unanswered requests are visible |
| Other started response | A broken connection, never a body that looks complete |
| WebSocket | Close code `1012` (service restart) |



`service.log` gets one line per request, without path or data:

```text
Cancelled WEBSOCKET Feed.watch: the runtime stopped before the request ended.
```

- A second `SIGTERM` or `SIGINT`, or `runtime stop` on a `stopping` runtime, forces the exit. On
  Windows, `runtime stop` then terminates the process.
- The process ends within 5 seconds after it stops serving or is forced. A request that ignored its
  cancellation is named with `Abandoned`.
- A cancelled job attempt or stop hook does not fail the shutdown. A WebSocket handler that never reads
  its socket waits for this cancellation ([Streaming and WebSockets](../06-capabilities/09-streaming-and-websockets.md)).

## Start the runtime at login or boot

```bash
stackemic runtime service install users-api --environment-file "$PWD/runtime.env"
```

Run `install` from the environment that owns the application. It stops the current runtime, registers
a unit, and returns after the new runtime is ready. From then on, every client start goes through the
supervisor, never through a detached process.



| Platform | Unit | `--starts-at login` | `--starts-at boot` |
| --- | --- | --- | --- |
| macOS | LaunchAgent in `~/Library/LaunchAgents` | yes | refused |
| Linux | `systemd --user` unit in `~/.config/systemd/user` | yes | needs `loginctl enable-linger` |
| Windows | Task Scheduler task `\Stackemic\runtime-…` | yes | elevated terminal; runs with S4U logon |



- The supervisor restarts only after a crash, never after `runtime stop`, a clean exit, a startup
  failure, or a lost service lock. The next client call starts a stopped runtime again. To keep it
  stopped, disable the application. On Windows, a keeper process restarts it 10 seconds after a crash.
- On macOS, launchd does not count `SIGKILL` as a crash. A runtime that `kill -9` ends, or that macOS
  ends when memory runs out, stays stopped until the next client call or login starts it.
- S4U stores no password and has no network credentials, so no file shares with the account password.
- A boot start has no signed-in session. If the application needs Docker Desktop, use automatic
  sign-in with `login`, or an engine that needs no session.

The environment file is the only extra environment of the supervised runtime:

```text title="runtime.env"
# absolute path, private, owned by the account, UTF-8, at most 64 KiB
DATABASE_PASSWORD=the rest of the line, verbatim
```

A key matches `[A-Za-z_][A-Za-z0-9_]*`. There are no quotes, interpolation, or `export`. Stackemic
skips blank and `#` lines, and rejects duplicate keys, NUL bytes, and application context variables.
Errors never show values.

Two commands take such a file, and each keeps its own:



| File of | Read by | Set with |
| --- | --- | --- |
| Login service | The supervised runtime | `stackemic runtime service install APP --environment-file PATH` |
| Coding agents | A runtime that an agent starts | `stackemic mcp setup APP --environment-file PATH` |



Both files need mode 600. When the app has a login service, `mcp setup` refuses the option and
names the `service install` command.

`install` reports `outcome` (`installed` or `unchanged`), `starts_at`, `manager`,
`unit_path`, `runtime_id`, and `pid`. `service status` reports `installed`, `runtime_status`, and the
unit state. A second `install` with another `--starts-at` replaces the registration.



| Code | Why | Do this |
| --- | --- | --- |
| `application_runtime_supervisor_environment_mismatch` | A client runs in another environment | Use the environment that ran `install` |
| `application_runtime_supervisor_start_unsupported` | The platform cannot provide the boot start. The runtime keeps running | Use `login`, or enable lingering |
| `application_runtime_supervisor_registration_invalid` | The registration cannot be read | Run `install` again, or `uninstall` |



## Pass credentials to a CLI command

An installed launcher passes two separate credentials:



| Credential | Authorizes | Who provides it |
| --- | --- | --- |
| Runtime-control token | The launcher to join the runtime | Stackemic. It is never an application bearer |
| Application headers | The caller of an endpoint, through your auth policy | You |



From Python, pass an `ApplicationInvocationContext`:

```python title="cli.py"
from types import SimpleNamespace

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.sdk import ApplicationInvocationContext
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.errors import PermissionDeniedError

def identify(spec, request, config):
    if request.headers.get("authorization") != "Bearer alice-token":
        raise PermissionDeniedError("Authentication required")
    request.state.user = SimpleNamespace(id="alice", granted=())

class Ticket(Stack(BaseModel)):
    @GET
    def latest(self):
        return {"ticket": "T-42"}

api = Stackemic(
    "tickets",
    stacks=[Ticket],
    database=SQLite(":memory:"),
    auth_policy=identify,
    adapters=[StarletteAdapter(), TyperAdapter()],
)
api.typer.application()  # creates the commands

context = ApplicationInvocationContext(
    headers={"Authorization": "Bearer alice-token"},
    request_id="cli-request-42",
)
print("exit", api.cli.main(["ticket", "latest"], invocation_context=context))
print("exit", api.cli.main(["ticket", "latest"]))
```

```text
{
  "ticket": "T-42"
}
exit 0
Error [permission_denied, status 403]: Authentication required
{
  "detail": {
    "code": "permission_denied",
    "message": "Authentication required",
    "http_method": "GET",
    "route": "/ticket/latest",
    "method": "latest"
  }
}
exit 1
```

`main` starts the lifespan itself. Call it from synchronous code.

For a coding agent, `stackemic mcp setup` creates the credential file. For an installed CLI script
or a service, write the context to a file that only you can read, and name it:

```json title="context.json"
{"headers": {"Authorization": "Bearer alice-token"}, "request_id": "cli-request-42"}
```



| Variable | Value |
| --- | --- |
| `STACKEMIC_APPLICATION_CONTEXT_FILE` | Path of that regular file |
| `STACKEMIC_APPLICATION_CONTEXT_FD` | An inherited descriptor instead. Set only one of the two |



The file holds only `headers` and an optional `request_id`, at most 64 KiB. Never put credentials in arguments,
URLs, command metadata, or readiness payloads.

- Each command builds new request state and runs your auth resolver, which refuses bad credentials.
- Stackemic removes credential values from errors, observability records, logs, stdout, and stderr.
- An installed MCP stdio relay replaces only the runtime token when the runtime refuses it. Your
  headers, identity, roots, workspace, and request ID do not change. A removed server or a changed
  authentication contract fails closed ([Security](02-security.md)).

## Understand which runtime a client joins

A **generation** is one version of the installed application that runs. A fingerprint of its code and
environment pins it.

Readiness identifies the installed app and runtime. It never contains a
workspace. A launcher with a stale fingerprint cannot downgrade, kill, or
operate against the active generation. Control requests stay pinned to the
fingerprint they validated, and the application service reaps abandoned leases
after a crashed launcher.



| Situation | Result |
| --- | --- |
| A client of another installation | Replaces the runtime only with a newer version, or when the running installation is gone |
| Editable source changes, same version | A new fingerprint: the runtime can be replaced |
| Only developer guidance, tests, docs, or caches change | Same fingerprint |
| `stackemic migrate upgrade` | Stops the runtime under a maintenance lease, then changes the database |





| Part of the fingerprint | An editable source root |
| --- | --- |
| Stackemic, application, plugins, adapters, entry points, migrations | May be a link, such as a worktree folder; links give one identity |
| Interpreter and environment prefix | A link to nothing or to a file is refused |
| Required editable libraries, such as a uv workspace sibling | A setuptools package root outside it, or behind a symlink, is refused |



An editable install points to a whole project folder. The fingerprint reads only the parts that the
runtime loads:



| Part of the project folder | Effect of a change | Effect of a symlink |
| --- | --- | --- |
| Import roots: the folders that the `.pth` file adds, else `src`, else the project folder | New fingerprint | Refused; the error names the link |
| `alembic.ini`, `migrations`, and the folders that `alembic.ini` names, for an application | New fingerprint | Refused; the error names the link |
| Everything else, such as other worktrees, scripts, and test data | None | None |



A flat application, with `app.py` in the project folder, uses the whole project folder as its import
root.

One lifecycle lock serializes start, stop, restart, and upgrade. Stackemic never removes a held lock or
signals an unknown process. A failed start names the exception in `failure_cause` and `cause=`.

## Serve a public port

`stackemic launch` starts a surface of an installed application:

`launch <app> asgi` takes `--host` (`127.0.0.1`) and `--port` (`8000`). `launch <app> mcp` takes
`--server`, required with several servers. `launch <app> cli` forwards its arguments.

A public ASGI port is a **lease** on the runtime, which the launcher renews with a heartbeat.



| Event | Result |
| --- | --- |
| The runtime is busy | The launcher keeps the lease and retries |
| Lease lost, or same-generation restart | The launcher leases the port again |
| Runtime of another generation | The launcher ends with a message. Restart it |
| Last lease of a port ends | The port refuses new connections at once; the next launcher can lease it. Open connections drain for at most one lease length |
| Waiting | One stderr line each 15 seconds: `Waiting for listener_lease of 127.0.0.1:8011; runtime pid 63389; 30 s elapsed.` |
| Probes reach the runtime, no answer in time | Reported as `runtime busy (event loop stalled)` |
| No lease within the budget | Exit `1` with `application_runtime_listener_lease_timeout` and both PIDs |





| Variable | Default | Sets |
| --- | --- | --- |
| `STACKEMIC_RUNTIME_ASGI_LEASE_TIMEOUT_SECONDS` | `10` | Lease length, in the runtime launch environment. A heartbeat waits at most a third of it |
| `STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS` | `120` | Budget for readiness, and again for the first lease |



An event-loop stall of the runtime does not count against a lease. Each request through the port runs
with fresh policy, transaction, session, plugin, and endpoint context.

## Observe without controlling

A status tool can watch a runtime that it cannot start or call, without the application package:

```python title="observe.py"
from stackemic.runtime.application_service import ApplicationRuntimeClient

observer = ApplicationRuntimeClient.for_observation(app_name="helpdesk-example")
observation = observer.observe(timeout_seconds=5)
print(observation.status)
```

```text
RuntimeStatus.ABSENT
```

`workspace=` is caller context only and never selects the runtime. `request_timeout_seconds=` bounds
requests. `ACTIVE_UNREACHABLE` means that locks or metadata show a runtime that does not
answer: record `observation.as_evidence()` and wait a bounded time.

## Next step

Read [Use developer tools](../06-capabilities/13-developer-tools.md) and [Runtime Bootstrap](06-bootstrap.md).
