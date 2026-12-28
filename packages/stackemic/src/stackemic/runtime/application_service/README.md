# Application runtime service

This package owns exactly one persistent service process per exact installed
Stackemic application name and runtime profile for the current OS account. The service assembles the
installed app once and serves HTTP, MCP, and ASGI from that object graph. CLI
commands run in warm worker processes that the service owns. Every repository
running as that account shares the service and its workers. Workspace paths are
request data and never key the process, lock, runtime home, readiness, or
factory assembly. `STACKEMIC_RUNTIME_PROFILE` selects a separate runtime home, so
one installed application runs one service per profile. Only `STACKEMIC_ISOLATED_RUNTIME_ROOT`, an absolute private
directory of the current user, moves runtime homes for test isolation; the
supervisor refuses to register such a runtime.

It discovers and assembles the installed app once from a neutral runtime
directory, serves every adapter output from that object graph, and exposes
authenticated control endpoints to thin CLI, MCP, and ASGI launchers. Public
ASGI sockets are leased on the owning Uvicorn server; they are not proxies or
second app lifecycles. Concurrent launchers share one socket, graceful exits
release leases, and expired crash leases are reaped. Lease operations never
wait for client connections: a port without leases stops accepting at once,
leaves the lease table, and drains its open connections in a background task
for at most one lease timeout before it aborts them. The private loopback
endpoint is stable across runtime generations. A lifecycle lock serializes
start, stop, and candidate upgrade operations, while conditional,
fingerprint-pinned handoff prevents stale launchers from killing or downgrading
newer installed code. The process persists until explicit shutdown instead of
cycling on an idle timeout.

Launcher heartbeats wait at most a third of the lease
(`STACKEMIC_RUNTIME_ASGI_LEASE_TIMEOUT_SECONDS`, default 10 s). The reaper adds
an event-loop stall to every lease before it reaps, so queued heartbeats can
still renew them. `loop_monitor.py` measures serving-loop lag, logs a warning
for a stall of 1 s or more, and reports its counters in readiness
(`event_loop`). During startup, `ApplicationRuntimeUnreachable` (a timed-out or
refused request) means "not ready yet" until the startup deadline, and so does
an unreachable runtime whose lock owner process is alive. A runtime that finds
the maintenance lease and the service lock held by another starting runtime
exits 0 as a lock loser; only a maintenance lease without a service lock owner
(a migration) fails with `application_runtime_maintenance_unavailable`.

The maintenance lease (`maintenance.py`, the OS lock file `maintenance.lock` in the runtime home)
is the gate that startup and migrations share. A runtime takes it without waiting, just before it
takes the service lock. `stackemic migrate upgrade` takes it before it changes the database.

`disabled.py` owns the marker of `stackemic runtime disable`, a private file per application and
profile in the state directory of the account. Clients check it on every startup poll, and the
service checks it under the maintenance lease. `disable` writes the marker, stops the runtime (with
`SIGTERM` and `SIGKILL` when it does not answer), and succeeds only when the service lock is free
under the lease. A refused service start exits 0 with `application_runtime_disabled`.

The runtime fence (`stackemic.tooling.migrations.runtime_fence`) is the other half of the same
rule. A migration holds the service lock of the application. While the application runtime runs,
the fence refuses with `migration_runtime_active`. A lock that cannot be proven safe fails with
`migration_runtime_lock_invalid`.

The readiness attestation (`schema_attestation`, built by
`runtime/services/schema_management/attestation.py`) has these keys:

- `configured`: the project has application revisions.
- `database_identity`: an opaque identity of the database file. It is `null` for an in-memory
  database.
- `revisions`: the sorted rows of `alembic_version`.
- `verified`: the rows of `alembic_version` equal the heads of the revision files. It is `false`
  when the database file does not exist; the lifespan then fails with `database_missing`.

The service builds the attestation before the ASGI lifespan. It never opens a missing file, and it
opens an existing file with SQLite `mode=rw` and without the connection setup of the application.
Uvicorn exits when the lifespan startup fails; the service records the captured lifespan failure
message as its startup error.

`upgrade_candidate_application` compares this attestation with the upgrade receipt.

On POSIX, the launcher watches `detached_service.py`, not the runtime. The
detacher passes the runtime a pipe (`STACKEMIC_RUNTIME_DETACH_SIGNAL_FD`) and
exits only after the runtime owns the service lock, lost it, or exited. A slow
import therefore never looks like a clean exit, and the launcher never spawns a
second runtime beside one that is still starting. Liveness probes
(`ServiceLock.is_held`) take and drop the lock without writing or syncing the
lock file.

`stackemic runtime service install` registers the runtime with the supervisor of
the current OS account: a LaunchAgent, a `systemd --user` unit, or a Task
Scheduler task with a logon trigger (`--starts-at login`) or a boot trigger and
S4U logon (`--starts-at boot`). The registration in `supervisor.json` records the
start mode and makes every client start a supervisor start and never a detached
spawn. Restart is crash-only, so `runtime stop` stays stopped. Task Scheduler
cannot restart a running action that crashes, so its task runs `keeper.py`, which
starts the service in a kill-on-close job object and restarts it after an
abnormal exit with the systemd `Restart=on-abnormal` rule. The supervised
process redirects its output to `service.log`, adopts a pending
`startup-request.json` attempt, loads only the optional private environment
file, and owns the startup generation when no client owns it.

Every generation writes `generation.json` with its process identity
(`generation.py`): `running` before it serves, `stopping` from its first stop
request, and `stopped` plus its stop reason, cancelled request count, and
forced flag on every non-crash exit. The next start uses it, the launch mode,
and any consumed startup request to bind a `RuntimeStartEvent` reason
(`client`, `upgrade`, `supervisor_autostart`, `supervisor_request`,
`crash_restart`) before the application lifespan runs; a `running` or
`stopping` record means the previous process crashed. The shutdown control
endpoint requires a `runtime_stop` or `upgrade_handoff` reason, and the first
`SIGTERM` or `SIGINT` records `signal`; the application's `on_stop` hooks
receive the first recorded reason. An installed app must be a Stackemic
application with these hooks.

`shutdown.py` bounds a stop. Uvicorn gives open requests the application's
`shutdown_timeout_seconds` and cancels the rest; `asgi.py` logs each cancelled
request by method and endpoint and counts it. The runtime's Uvicorn server
routes its signal handler to `RuntimeStop`, so a later `SIGTERM` or `SIGINT`
forces the exit, and `runtime stop` forces a generation that a client observes
as `stopping` by signalling the recorded process. Once the server stops
serving, or once a stop is forced, an exit deadline ends the process within
5 s, after it records the generation as `stopped`, even when a request ignores
its cancellation.

Core owns Uvicorn and can host explicit server-only or mount-only adapter lists
when no default HTTP adapter is installed. This internal host provides lifespan
and mounts but does not publish model HTTP routes.

An installed MCP stdio relay resolves a new runtime target only when the runtime
refuses its current one, and replaces only the private runtime-control token.
Caller-supplied application credentials, client identity, roots, workspace,
and request ID remain fixed for that relay session. Resolution fails
explicitly and without secret material if the selected server disappears or
its authentication contract changes. Protocol version 4 binds each target
snapshot to the same runtime ID, PID, fingerprint, artifact identity, process
start time, and schema attestation in readiness and private service metadata.

Startup uses an atomic cross-process generation record. One client owns a cold
start while other clients observe the same `starting` generation without
holding the lifecycle lock. The owner records its PID and process start time,
then publishes `ready` endpoint identity only after authenticated readiness and
schema attestation succeed. Terminal startup failure is published with its
original cause. Waiters return that cause instead of a generic timeout. If the
owner process is gone or its PID now identifies a different process, one waiter
atomically creates a recovered generation and the other waiters follow it.

Each owner generation uses one attempt UUID and one child process. A free
OS-held service lock is authoritative absence even when stale endpoint metadata
names a reachable unrelated port. A service that owns the lock repairs that
stale port. Unknown live lock owners receive a bounded readiness grace and then
a structured error with runtime key, generation, safe owner identity, observed
state, wait duration, service-log path, endpoint, handoff, child, cleanup, and
startup evidence. Developer guidance, tests, generated documentation, and build
caches do not change editable artifact identity; executable source and runtime
package data still do. Editable distributions in the application's requirement
closure participate in the identity, so a change in a sibling workspace package
replaces the runtime. A client that reuses a healthy runtime replaces a startup
record that does not describe it, unless a live owner is still starting.
`diagnostics.py` serves `GET /_stackemic/runtime/stack` (task await chains and
thread stacks, code locations only) for `stackemic runtime stack`.

CLI execution uses explicit bounded FIFO queues per canonical workspace. One
command runs at a time for a workspace, while a global running limit preserves
bounded concurrency across workspaces. Admission occurs before task or process
creation. Excess work receives retryable HTTP `429` instead of entering an
unbounded queue.

`cli_workers.py` runs each admitted command in a warm worker process. A worker
is a `spawn` child of the service. It inherits the scrubbed service environment
and runtime directory, loads the installed app once through the same loader as
the service, and runs one command at a time. Each command enters the application
lifespan as a direct CLI process does. Separate processes let CPU-bound commands
for different workspaces run in parallel, because they do not share one
interpreter lock. The service starts workers on demand, up to the running
limit, and keeps them until shutdown. A new worker loads the app before its
first command, and that load time counts as execution time of that command. Standard output, standard error, and
workspace bindings remain local to each invocation. CLI commands do not share
in-process state with HTTP, MCP, or ASGI handlers; they share state through the
application database and files.

Client disconnect removes queued work before application code starts. When the
last client of a running command disconnects, the scheduler cancels it. The
worker pool then stops that worker process: it sends a terminate signal, which
unwinds application code like an interrupt, and kills the process after two
seconds. The command keeps its workspace and global running slots until the
process has exited, so the next command for that workspace never overlaps it.
A crashed worker returns exit code `1` with its exit status, and the next
command starts a new worker.

Every request carries `queue_timeout_seconds`. Queued work that does not start
in time ends with a retryable `application_runtime_cli_queue_timeout` result
that contains its queue position and wait time. While a request waits in a
queue, the service sends JSON whitespace every five seconds, or every quarter of
the queue timeout when that is shorter. A client read timeout therefore
measures execution time only. When a read times out,
`ApplicationRuntimeClient` reads the invocation status and raises
`ApplicationRuntimeCliTimeout` with the state, execution time, and queue wait.

Every admitted request receives an opaque invocation ID, and authenticated
polling reports its queue or execution phase without paths or arguments.
Readiness exposes bounded capacity, use, oldest queue and canceling ages,
cancellation, queue-timeout, and overload totals, and worker process counts.
`ApplicationRuntimeClient.start_cli()` exposes this protocol as a single-use
handle with `status()`, `result()`, and `close()` methods. The handle keeps the
existing final result JSON and does not retain output after close.

`STACKEMIC_RUNTIME_CLI_MAX_QUEUED_PER_WORKSPACE` defaults to `8`,
`STACKEMIC_RUNTIME_CLI_MAX_ACTIVE` defaults to `64`, and
`STACKEMIC_RUNTIME_CLI_MAX_RUNNING` defaults to the smallest of `8`, the CPU
count, and the active limit. The running limit is also the maximum number of
worker processes. Invalid limits fail runtime startup. Explicit read-only calls may provide a safe coalescing identity; route
commands use declared `GET` semantics, while native commands require
`read_only=True` in the selected `api.typer.application(commands={...})`
command declaration. Mutation commands never coalesce. Each admitted
mutation also fences later read-only coalescing from older in-flight reads.

`ApplicationRuntimeClient` is the public process client. `service.py`, `asgi.py`,
`cli_scheduler.py`, `cli_workers.py`, `coordination.py`, `diagnostics.py`, `endpoint.py`, `generation.py`, `paths.py`, `identity.py`, `listeners.py`,
`shutdown.py`, `app_registry.py`, `supervision.py`, and `supervisor_control.py` are internal runtime-service implementation modules.
