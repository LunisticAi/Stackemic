# Runtime Boundary

One `Stackemic(...)` call builds one application: one route graph, one database binding,
and the selected adapter outputs. Read it before you change startup, the runtime
process, or an adapter.

## Complete application assembly

~~~python title="app.py"
from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite

class Queue:
    def enqueue(self, email: str) -> dict[str, str]:
        return {"queued": email}

class User(Stack(BaseModel)):
    __tablename__ = "users"
    email: str

    @POST
    def invite(self, email: str):
        row = User(email=email)
        Session.add(row)
        Session.commit()
        return {"user": row, "job": self.ctx.queue.enqueue(email)}

api = Stackemic(
    "support-api",
    stacks=[User],
    database=SQLite("support.db"),
    ctx={"queue": Queue()},
    adapters=[StarletteAdapter()],
    prefix="/api",
    mode="dev",
    policy_defaults={"auth": {"enabled": False}},
)
app = api.app
~~~

~~~python title="call.py"
import json

from app import app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    reply = client.post("/api/users/invite", json={"email": "a@b.c"})
    print(reply.status_code)
    print(json.dumps(reply.json(), indent=2))
~~~

`python call.py` prints this; the startup report goes to stderr.

~~~text
201
{
  "user": {
    "email": "a@b.c",
    "id": "733eb9ac-8a4e-4ce0-9e11-b0e2d4c53717",
    "created_at": "2026-12-23T15:11:19.815403",
    "updated_at": "2026-12-23T15:11:19.815409"
  },
  "job": {
    "queued": "a@b.c"
  }
}
~~~

The endpoint reaches the queue through `self.ctx`.



| The application owns | The framework owns |
| --- | --- |
| Stack classes, database object, `ctx` services | Request binding, endpoint execution, Session lifecycle |
| Plugin selection, policy callbacks, configuration | Policies, serialization, adapter projection |
| Domain behavior | Readiness, shutdown, the shared executor |



Adapters consume `AdapterContext` and the shared executor, with no domain behavior or
second route registry. A missing queue, database, or plugin fails with a
stable diagnostic: never look services up in process globals or the working directory.

## Change startup checks

An ASGI server starts the lifespans from the outside in. The startup report runs last,
so it follows each part that can fail.

~~~text
ASGI server
  └▶ outermost lifespan
       └▶ application lifespan   (schema policy)
            └▶ preserved applications, MCP mounts
                 └▶ worker pools
                      └▶ startup report

lease (CLI command, MCP stdio, in-process call)
  └▶ application lifespan ──▶ no report
~~~

`call.py` starts the ASGI lifespan, so it gets the report. To see the terminal form, add this to `call.py`:

~~~python
from app import api
from stackemic.runtime.serve.startup_report import render_startup_report, startup_facts

with LifespanTestClient(app):
    print(render_startup_report(startup_facts(api), color=False))
~~~

~~~text
support-api · dev · ready in 3.3 s
  Python     3.14.6, GIL on, 32 cores
  HTTP       Starlette, 1 route, /api
  Database   SQLite (delete journal), schema up to date
  Jobs       off
  Limits     64 sync workers, 30 s request timeout
  Auth       off, 1 of 1 route public
~~~

`serve_when_ready` in `runtime/serve/startup_report.py` wraps the outermost lifespan of the
primary ASGI target. It starts the worker pools before the report.

The same module collects the facts once, at the start. A readiness poll
reads them again and refreshes only the Python interpreter state. A failed report is
logged and does not stop the start.



| Where the report goes | When |
| --- | --- |
| Text on stderr | `dev` mode and stderr is a terminal |
| Log record on `stackemic.runtime.startup` | Otherwise, when logging is configured |
| One JSON line on stderr | Otherwise |
| Nowhere | `startup_report="off"` (default `"auto"`), or preserved application |



## Schema startup

A development application brings its database to the head at start (`bootstrap`). Any other only
checks it (`verify`). [Persistence](02-persistence.md) has the rules and
errors.

## Readiness attestation

Two endpoints report schema state. `/_stackemic/ready`, on by default in `dev` only,
answers 503 `schema_not_ready` when a `verify` database leaves the heads. The runtime's
`/_stackemic/runtime/ready` carries `schema_attestation`:



| Key | Value |
| --- | --- |
| `configured` | Each revision history has revisions |
| `database_identity` | Opaque identity of the database file; null in memory |
| `revisions` | Sorted revision ids in `alembic_version`, application and framework branches together |
| `verified` | Each version table is at head |
| `applications` | Only with preserved applications: one attestation each; `verified` then covers all |



The service builds it before the schema policy runs, so it only reads.



| Database | Attestation | Lifespan verdict |
| --- | --- | --- |
| `bootstrap` mode, or in memory | `verified: true`, `revisions: []`: startup itself brings it to head | Start or fail |
| File missing, `verify` | Opens no connection; `verified: false` | `database_missing` |
| File present, `verify` | Opens it with SQLite `mode=rw`, without the connection setup of the application | `schema_not_ready` or start |



Uvicorn exits the process when the lifespan startup fails. The service catches that exit
and records the lifespan message as its startup error, so the launcher names the code.

## What the application runtime owns

The application runtime (`runtime/application_service`) is the one persistent process that serves
an installed app.



| Concern | Rule |
| --- | --- |
| Assembly | Once, from the runtime home, keyed by the exact installed app name. The workspace never changes it |
| Test isolation | `STACKEMIC_ISOLATED_RUNTIME_ROOT`, an absolute private directory, moves runtime homes. The supervisor refuses to register such a runtime |
| Public sockets | Leased on the same Uvicorn server, with no proxy. Launchers share one; an exit releases its lease, and a crashed lease is reaped |
| Control calls | Private token-authenticated loopback endpoint, same URL across generations |
| Readiness | Runtime ID, PID, app identity, fingerprint, MCP metadata, listeners. Never a workspace |
| CLI environment | A worker applies the caller environment to one command and keeps the runtime `STACKEMIC_*` values. MCP, HTTP, jobs, and hooks see the runtime environment |
| Stop | A cancelled request gets 503 `application_runtime_stopping` (retryable). An event stream ends cleanly. The stdio relay answers `application_runtime_request_interrupted` |
| Lifetime | Until an explicit stop, process end, or OS account shutdown. No idle timeout |



## Cross-process startup

Cold startup is single-flight per application name and profile. One client claims a
generation; the others wait without the lifecycle lock.

~~~text
claim (PID + process start time)
      │
      ▼
  starting ──▶ owner starts and authenticates the runtime,
      │        verifies readiness and schema attestation
      ├──▶ ready   : runtime ID, process identity, loopback endpoint
      └──▶ failed  : cause + scope (runtime or owner)
~~~



| Case | What waiters do |
| --- | --- |
| `failed`, scope `runtime` (import error, schema refusal) | Each gets the same cause and the service log path |
| `failed`, scope `owner` (spawn failed before a child process, stale client, identity conflict) | One claims one new generation, the others wait; a second owner failure is final |
| `starting`, owner PID gone or reused by another process | One claims a recovered generation |
| `starting`, owner process cannot be inspected | Not stale: they keep waiting |



The owner is the claimant of one startup, not the runtime process. A `ready` record keeps
the owner identity after that client exits, and its endpoint names the runtime. The
lifecycle lock serializes the owner's start or replacement with explicit stop and
candidate-upgrade operations.

## Replace a runtime

Installations of one app that are not source checkouts, such as a uv tool and a venv
with the wheel, share one runtime home. The environment prefix identifies an
installation, so a venv recreated at the same path is the same one.



| Client compared with the running generation | Result |
| --- | --- |
| Newer versions | Replaces it |
| Same installation, other content | Replaces it |
| Running installation prefix is gone | Replaces it |
| Older versions | Refuses to downgrade |
| Other installation, versions give no order | `application_runtime_identity_conflict` |



An explicit `stackemic runtime stop <app>` may stop the generation of another
installation. A client also refuses to claim, start, or replace anything when it is stale:



| `application_runtime_stale_client` when | Example |
| --- | --- |
| The installed identity changed after the client started | New content of an editable install at the same version |
| Its interpreter (`sys.executable`) is gone | The environment of a long-lived MCP launcher was uninstalled |
| Its environment does not hold the app | The app was uninstalled from it |



A runtime that such a client starts would run its interpreter and environment. It
checks before it claims startup, so a waiter never receives the refusal of another
client. It writes the refusal to `client.log` in the runtime home, and one conflict
record per running generation.

`stackemic launch` (`runtime/application_service/handoff.py`) avoids the conflict:

~~~text
observe runtime home
  ├─ generation of my own prefix ──▶ launch here (no identity hash)
  └─ OTHER_INSTALLATION and its Stackemic CLI exists
        └▶ run the same launch command with that CLI
~~~

On POSIX that CLI replaces the launcher process, so the process ID stays the same. On
Windows it runs in a kill-on-close job object of the launcher (`keeper.run_bound`).

## Installed application identity

The identity hashes the content of the participating distributions only.



| Participant | What selects it |
| --- | --- |
| The application | Its `stackemic.apps` entry point |
| The core distribution | The `stackemic-core` distribution that holds the loaded `stackemic` package |
| Extensions | A `stackemic.plugins`, `stackemic.adapters`, `stackemic.default_adapters`, or `stackemic.adapter-applications` entry point |
| Owners of the `stackemic` namespace | A `top_level.txt` entry, or a RECORD entry under `stackemic/` whose file exists |
| Editable requirements of the application | The `Requires-Dist` closure of the application, with an editable `direct_url.json` |



Each name selects the first distribution that `importlib.metadata` finds, the one that
imports use. So a stale `*.egg-info` folder later on `sys.path` does not take part. Only
the core distribution is chosen by the loaded package.

The client parses each distribution's metadata once, and lists and hashes files only
after selection. The time to create a client follows the participants, not the number of
installed packages, so `<app>-mcp` answers `initialize` in time.

### Installation states

The identity reads the content of each participating file. A caller that keeps a result for
one installation compares file states instead. `application_installation_states(app)` in
`runtime/application_service/installation_state.py` returns the `stat` state of each path
that decides the identity:



| Paths | A change means |
| --- | --- |
| The interpreter, `pyvenv.cfg`, each `sys.path` folder and its `.pth` files | Another environment, or a package was added or removed |
| The metadata folder and each runtime file of each participant | A package was installed again or edited |
| Each folder of an editable participant that the identity reads, and its project folder | A source file was added or removed |



Equal states mean an equal identity. A changed state only means: compute the identity again.
A state holds the device, inode, mode, size, and modification time. It leaves out the change
time, because an installer that hard-links a cached file into another environment changes it.
The native MCP relay uses these states to join a running runtime without the Python resolver.

### Files outside the runtime identity

An editable install points to a whole project folder. The identity reads only the parts that
the runtime loads:

~~~text
project folder
  ├─ import roots (src/) ────────┐
  ├─ alembic.ini, migrations/ ───┼──▶ runtime identity
  └─ trees/, scripts/, test data ┘ not read: no effect
~~~



| Part of the project | In the identity |
| --- | --- |
| Import roots: the `.pth` entries of the install, or its package mappings | Yes |
| `src/`, or the project folder when there is no `src/` | Yes, when the install records no import root |
| Project folder of a flat application (`app.py` at its root) | Yes: each folder, and the root `.py`, `.toml`, `.yaml`, `.json`, `.ini`, `.cfg`, `.env` files |
| Another root file of a flat application, such as `notes.txt` | No |
| `alembic.ini`, `migrations/`, and the `script_location` and `version_locations` folders | Yes, when inside the project |
| Any other file or folder, such as `trees/` or `scripts/` | No |



- A symlink in a part that the identity reads stops the runtime. The error gives the link path.
  A symlink in another part has no effect.
- A `Stackemic(migrations=...)` folder outside the import roots takes part only when
  `alembic.ini` names it.
- The identity leaves out log files, databases, `<database>.network`, `<database>.blobs`, and
  `<database>.backups`. A stored blob or a renewed certificate is not a new version.

`runtime/application_service/editable_sources.py` selects these parts. The identity in
`artifact.py` and the file states in `installation_state.py` use the same selection.
`packages/stackemic/tests/unit/test_application_editable_identity.py` covers the table.

Participant selection in `runtime/application_service/artifact.py` never reads
`Distribution.files` of a distribution that it has not selected: on Python 3.12
and later that property checks every RECORD entry on disk.
`tests/unit/test_application_artifact_participants.py` counts these reads and
the `stat` calls, and pins the identity digest of a fixture environment.

## Runtime home and profile

The app name and runtime profile key the runtime home
(`runtime/application_service/paths.py`). The first match wins:

1. `STACKEMIC_RUNTIME_PROFILE`; the value `default` selects the default runtime.
2. `select_runtime_profile(app, profile)`, inside its `with` block.
3. `development_runtime_profile(app)`: `dev-<checkout>-<digest>` for an editable install,
   so a source checkout never shares the home of an installed app.

~~~python
from stackemic.runtime.application_service import paths

print(paths.runtime_profile("support-api"))
with paths.select_runtime_profile("support-api", "review"):
    print(paths.runtime_profile("support-api"))
    print(paths.runtime_home("support-api").name)
~~~

~~~text
None
review
support-api-review-06364876292182fb
~~~

`None` is the default runtime; `default` is refused as a profile name. The development
profile is read once per process. A supervised service always gets `--profile`,
`default` included, so it stays the default runtime in an editable environment.

`stackemic runtime` receipts (`tooling/commands/runtime.py`) report what they act on:



| Field | In | Value |
| --- | --- | --- |
| `profile`, `runtime_home` | Every receipt | The selected runtime; null profile is the default |
| `database` | `status` | Database file of the live runtime, or null |
| `other_profiles` | `status`, `stop` | Live runtimes of the app under other profiles: `profile`, `pid`, `runtime_home`, `database`, `same_database` (null when unknown) |



The scan only probes locks.

## One runtime per database

A profile separates the process, home, locks, and endpoint, not the database: the
application chooses it. So at most one runtime uses each SQLite file.



| Lock | Key | What it fences |
| --- | --- | --- |
| `service.lock`, `lifecycle.lock`, maintenance lease | App and profile | The runtime of one profile |
| `database-owners/<digest>.lock` | Real path of the SQLite file | Every runtime and `migrate upgrade` that uses the file |



~~~text
import app ─▶ lock databases ─▶ schema attestation ─▶ lifespan ─▶ serve
              (all or none)      exit: free database locks, then service lock
~~~

- `database_owner.own_databases` locks the root database and the database of each
  `preserve` application, at any depth. `database.json` records the root one only.
- The lock file sits in the Stackemic cache of the OS user, so symbolic links and
  relative URLs give the same lock. The OS frees it when the process exits.
- `database_owner(path)` reads the owner JSON (`application`, `database`, `pid`,
  `profile`, `role`, `runtime_home`) only while a process holds the lock.



| You see | Why | Do this |
| --- | --- | --- |
| `database_owned_by_other_runtime` | Another runtime or a migration owns the file; recorded as the startup error, so launchers do not retry | Stop the owner, or give each profile its own database |
| `migration_runtime_active` | The runtime of this profile is active | `stackemic runtime stop <app>` |
| `migration_database_owned` | Another runtime owns a database to migrate (`runtime_fence.py`, role `migration`) | Stop that runtime |



Never take the database lock outside the runtime service and the migration fence: the CLI
workers, alembic, and tests open the same file, and two descriptors in one process conflict on
`flock`. Do not add the database path to `service.json`: clients of other Stackemic versions
check its exact key set.

## Disabled applications

`runtime/application_service/disabled.py` owns the marker that `stackemic runtime disable`
writes for one application and one profile. `paths.disabled_runtime_file` puts it in the state
directory of the account, or in the isolated runtime root. Three rules make a successful
`disable` final:

~~~text
disable: write the marker          before it waits for the lifecycle lock
  owner and waiters                check it on every poll; the owner cancels, frees the lock
disable: stop, SIGTERM, SIGKILL
disable: maintenance lease         check that the service lock is free
  service start                    checks the marker under the lease, before the service lock
~~~

- A disabled service records `application_runtime_disabled` as its startup error and exits with
  code 0. No supervisor restarts it or reports a failed unit.
- A supervisor starts the service without the lifecycle lock. A free service lock under the lease
  proves that no start passed its check before the marker existed.
- `ApplicationRuntimeDisabled` is a client refusal, as a stale client is: it never becomes the
  failure of another client.
- `disable` signals only a process that holds the service lock and whose command line is the
  runtime service.

A new code path that starts a runtime must go through `ApplicationRuntimeClient.ensure_running`
or call `raise_if_disabled` before it stops or changes anything. Never derive the marker path
from XDG variables: a supervisor and a client can have different ones.

## Routed job placement

The runner decides which node takes a routed job. The origin only offers jobs, and each node
publishes its capacity in its member record. So there is no coordinator.

~~~text
origin ──offers──▶ runner ◀──member record with resources── better runner
                     │ decide: take, refuse, or wait once
                     ├──▶ wait; a new record without room arrives
                     └──▶ claim at the origin
~~~

- A reservation lasts until its execution ends, also when the claim is lost first.
- A wrong or old published value costs at most one wait. It never blocks a job and never gives a
  permission: `jobs.claim` keeps its checks.

## Worker pools

`runtime/workers` runs selected endpoints in spawned processes. The main process owns the pools
and each shared service. A worker loads the same application, starts no pool, job runtime,
watcher, or node network, and runs one call at a time.

~~~text
RouteExecutor ─▶ remote.py ─▶ pool.py: lease, queue, replacement
                    │
          WorkerLine: call, handled, finish, committed
                    ▼
                 serve.py (worker) ◀─ relay.py ─▶ events, live, jobs,
                                                  embeddings, plugin state
~~~



| Module | Owns |
| --- | --- |
| `declarations.py` | `api.workers.pool(...)`, selector resolution, rules for endpoints that stay in the main process |
| `source.py` | Loading `workers.py`, and how a worker finds the same application and project root |
| `process.py` | Spawn, stop signal, kill after the grace, Factory revisions of a process. CLI workers use it too |
| `line.py` | Numbered frames between two processes, in both directions |
| `wire.py` | Pickling of requests, results, errors, model rows, and proxies |
| `pool.py` | Leases, queue, cancel, replacement, status |
| `remote.py` | One call as the main process sees it |
| `serve.py` | One call as the worker sees it |
| `relay.py` | Services that a worker asks the main process for |



- A lease of the application, such as a CLI command, runs the inner lifespan and starts no pool.
  Only the outermost lifespan of a served application starts and stops pools.
- Each call names the Factory revisions of the main process. The worker applies the missing ones
  before it reads the call. A worker that cannot apply a revision is replaced.

Every process of an application must resolve the same project root, else a relative SQLite path
names two files. The file that calls `Stackemic(...)` decides the root, never a launcher frame.
A new service of the endpoint context needs a decision in `relay.py`: relay it, or refuse it with
`UnavailableInWorkerError`. A service that silently acts on the worker copy loses data.

## Commands that run in the service

A CLI command with `run_in="service"` keeps its worker for arguments, help, and output. It sends
the endpoint call back to the runtime service over the line of that worker:



| Step | Code |
| --- | --- |
| The worker parses the arguments and asks for the operation | `request_service_command` in `packages/adapters/cli/src/runtime/service_commands.py` |
| The worker sends an `operation` frame on its `WorkerLine` | `bind_service_operations` in `stackemic/adapters/sdk/service_operations.py` |
| The pool passes the request to the application | `CliWorkerPool(operations=...)` and `run_service_operation` in `runtime/application_service/cli_workers.py` |
| The adapter runs the endpoint with the CLI access rules | `run_service_command` in `service_commands.py` |
| The worker prints the reply | An `operation_reply` frame: `"done"` with the reply, or `"failed"` with the text |



The operation holds the command name and the parsed arguments, never a function: the service
finds the endpoint in its own published commands. Canceling the command cancels the endpoint.
The pool waits for the endpoint to end before it releases the workspace of the caller.

## Keep psutil out of the core

Process control needs psutil: the persistent runtime client, startup coordination, the
runtime service, supervisors, and candidate upgrades. So do embedding worker processes.

Importing `stackemic`, building an app, and reporting a schema failure load no psutil.
Serving in process works without it: an ASGI start loads it, when installed, only to time
the startup report.

~~~text
import these from their submodule     never import from app, request,
(no psutil)                           or schema startup code
  application_service.paths             process client, coordination,
  application_service.identity          service, control, supervision
~~~

`stackemic.runtime.application_service` and `stackemic.tooling.migrations` export their
public names lazily through `stackemic._lazy_exports`. A name such as
`ApplicationRuntimeClient` loads its module, and psutil, on first access. This test blocks
psutil in a fresh interpreter:

~~~bash
pytest packages/stackemic/tests/unit/test_core_runtime_without_psutil.py
~~~

## Start a thread

`isolated_thread(target, *args, name=..., daemon=True)` in `stackemic/_threads.py` returns
an unstarted thread with an empty context. It is the only `threading.Thread` call in the
package sources.

~~~python title="threads.py"
from contextvars import ContextVar

from stackemic._threads import isolated_thread

caller = ContextVar("caller", default="none")
caller.set("request-1")

thread = isolated_thread(lambda: print(caller.get()), name="probe")
thread.start()
thread.join()
~~~

`python -X thread_inherit_context=1 threads.py`, which makes a plain thread inherit,
prints:

~~~text
none
~~~

A free-threaded interpreter copies the caller's context into a plain new thread, which
would see the caller's request, and `anyio.run` would refuse to start. CLI worker
exchanges run in an empty context too.

To share the context on purpose, use `copy_context()`, `run_in_caller_context`, or
`to_thread`: a synchronous handler sees its caller's context variables. Module values that
parallel threads write, such as the artefact ID counter and the lazy hotswap table, each
have a `threading.Lock`.

## Stream and file results in an adapter

[Request Pipeline](04-request-pipeline.md) has the order of admission,
Session, and handler. An adapter converts one of these executor results:



| Result | Adapter contract |
| --- | --- |
| `ExecutionResult` | Unary response |
| `ExecutionStream` | `chunks` yields the handler's unserialized values; a failure after readiness raises `ExecutionStreamError`. HTTP adapters encode SSE with `encode_sse`; in-process, MCP, and CLI read values |
| `ExecutionFile` | Returned after commit for a `-> DownloadFile` route; skips the JSON response preparer |



A stream keeps its request scope, Session, policies, and concurrency lease until
completion, cancellation, shutdown, or source failure.

`-> DownloadFile` sets `RouteSpec.returns_file`, and such a route refuses preflights such
as idempotency. The pipeline checks the value inside the transaction:



| Returned value | Result |
| --- | --- |
| Not a `DownloadFile` on a file route | Internal error |
| A `DownloadFile` on another route | Internal error |
| Path that is missing, a directory, or a symbolic link | `404 download_file_not_found` |



HTTP adapters serve a path with their framework's file response, which handles ranges and
HEAD. For in-memory `content` with status 200, call `send_bytes_file(scope, send, content=..., raw_headers=...)` from
`stackemic.adapters.sdk`. It applies `byte_range_parts`, sets `Content-Length`, and sends
no body for HEAD.

Starlette answers HEAD for each GET route. The FastAPI adapter adds a HEAD route, absent
from OpenAPI, for each GET file route (`build_spec_routes`). Adapter tests declare one
with `conformance_route_spec(..., returns_file=True)`.
[File Uploads](../../user/06-capabilities/03-file-uploads.md) has the `Range` answers that clients see.

## Boundary checks

Keep one runtime boundary per application identity. For a change, check `app.config`,
adapter outputs, runtime exports, generated artifacts, and readiness, then test each of these:

- One success request
- One validation or auth failure
- One service-unavailable failure
- One cancellation

Reject endpoint-created engines, global service lookup, workspace-selected processes, and two
primary ASGI outputs.

Next: [Extension SDK reference](../02-extensions/02-sdk-reference.md) (adapter construction) and
[FastMCP Adapter](../02-extensions/03-fastmcp.md) (FastMCP context, launcher ownership).
