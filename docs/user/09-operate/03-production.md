# Production

Run a Stackemic application for real users: verify the schema at startup, probe readiness, bound requests and shutdown, and diagnose incidents. You need a project root, a database, a migration step, a process supervisor, and your own backup and log destinations. Keep the development profile for local learning. Full guide: [Production](03-production.md).

The order of a deployment:

```text
stop your servers ─▶ stackemic migrate upgrade ─▶ start (verify) ─▶ probe
                     writes the schema            only reads it
```

## Production procedure

1. Set `mode="prod"`, an absolute existing `project_root`, an explicit database, and `SchemaManagementConfig(mode="verify")`.
2. Stop the server processes that you run yourself. Run `stackemic migrate upgrade --app module:attribute`.
3. Start the application. Probe liveness and readiness separately.
4. Set request, shutdown, startup, worker, and queue limits.
5. Stop with SIGTERM. Keep the backup receipts and the logs.
6. For schema changes and restore order, see [Schema Lifecycle](05-schema-lifecycle.md).

### Run migrations as a deployment phase

Run from the project root:

```bash
cd /srv/users-api
stackemic migrate upgrade --app app:app
alembic current
alembic heads
```

`upgrade` stops the runtime of an installed application (the background process of `stackemic runtime`) itself.

A server that you start yourself (`stackemic run`, Uvicorn, a container) takes no database lock and is not detected, so stop it first. The command backs up a database that has a pending revision, applies all revisions in one transaction, and checks the result.

`--json` prints the receipt. Start the application only when `alembic current` and `alembic heads` print the same revisions. All options and failure codes: [Migrations and Recovery](04-migrations-and-recovery.md).

When a deployment also replaces an installed application, call `stackemic.tooling.migrations.upgrade_candidate_application()` from the new environment. It stops the runtime, upgrades, starts the new application, and compares its readiness attestation with the receipt.

## Startup configuration

~~~python title="app.py"
from pathlib import Path

from stackemic import GET, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite

class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str

    @GET("/count", auth=False)
    def count(self) -> int:
        return Session.query(User).count()

api = Stackemic(
    "users-api",  # also the project key
    stacks=[User],
    database=SQLite("data/users.sqlite3"),  # relative to project_root
    adapters=[StarletteAdapter()],
    mode="prod",
    runtime_tools={"prod": {"health": True, "loopback": True}},
    project_root=Path(__file__).resolve().parent,
    schema_management=SchemaManagementConfig(mode="verify"),
)
app = api.app
~~~

The project needs committed revision files. In development, run `stackemic migrate init --app app:app`, `alembic upgrade heads`, then `alembic revision --autogenerate -m "initial schema"`.

Upgrade, then start:

~~~bash
stackemic migrate upgrade --app app:app
stackemic run app:app
~~~

~~~text title="output of the upgrade on a new database"
Running: alembic upgrade heads
Backup: none (new database)
Database: /srv/users-api/data/users.sqlite3 at f5de22d2894e, hotswap_0001, jobs_0001, mesh_0005
~~~

From a second terminal, on the same machine:

~~~bash
curl http://127.0.0.1:8000/_stackemic/health   # the process answers
curl http://127.0.0.1:8000/_stackemic/ready    # safe to receive traffic
curl http://127.0.0.1:8000/users/count         # one real request
~~~

~~~json
{"status":"ok","name":"users-api","version":"unknown","activations":{},"sync_workers":{"limit":64,"active":0,"detached":0,"oldest_detached_seconds":null}}
{"ok":true,"code":"ok","checked_at":"2026-12-23T15:29:53.653674+00:00","activations":{},"sync_workers":{"limit":64,"active":0,"detached":0,"oldest_detached_seconds":null}}
0
~~~

Verify mode only reads. A missing database file fails the start with `database_missing`, and a project with no revision files with `schema_revisions_missing`. An unapplied revision fails it too:

~~~text title="end of the start log"
STACKEMIC DB MANAGEMENT
route: schema.startup
status: blocked
reason: schema_not_ready
commands:
  $ stackemic migrate upgrade --app <module>:<attribute>
  $ alembic upgrade heads

ERROR:    Application startup failed. Exiting.
~~~



| Setting | Default | In production |
| --- | --- | --- |
| `mode` | `"auto"` | `"auto"`, `"dev"`, or `"prod"`. Set `"prod"`. |
| `project_root` | none | Required for a database file: absolute and existing |
| `schema_management` | by mode | `mode="verify"`. `"bootstrap"` is refused |
| `runtime_tools` | all off in `prod` | Keys `health`, `devtools`, `loopback`, `tokens` |



Keep credentials in deployment configuration, not in code, application artifacts, or command arguments.

`loopback` accepts only requests from the same machine that carry no proxy header such as `X-Forwarded-For`. Such a request gets 403 `runtime_tools_access_denied`. For a remote probe, set `tokens`, send `Authorization: Bearer <token>`, and keep the path private.

## Read the readiness answer

Liveness (`/_stackemic/health`) says that the process answers. Readiness (`/_stackemic/ready`) says that it can serve: 200 or 503. Here a revision record is deleted under a running server:

```json
{"ok":false,"code":"schema_not_ready","checked_at":"2026-12-23T15:29:53.791526+00:00","activations":{},"sync_workers":{"limit":64,"active":0,"detached":0,"oldest_detached_seconds":null},"hint":"Run from /srv/users-api: `stackemic migrate upgrade --app <module>:<attribute>`. It backs up the database and runs `alembic upgrade heads`."}
```



| Key | Holds |
| --- | --- |
| `ok`, `code`, `checked_at` | The result, one stable code, the time |
| `activations`, `sync_workers` | Activation and worker counts |
| `network`, `jobs` | The state, when the application has them |
| `hint` | For database codes: the command to run, with the project root path |



The answer has no exception text, but `hint` shows a path: do not publish the probe. The schema details (`schema_attestation`) are only in the private readiness of an installed runtime; see [Observability](07-observability.md).



| `code` | Why | Do this |
| --- | --- | --- |
| `ok` | Ready | Send traffic |
| `config_missing`, `routes_missing` | No configuration, or no routes | Check what the application publishes |
| `session_probe_unavailable` | No session factory | Set `database=` |
| `session_probe_failed` | `SELECT 1` failed | Check the database |
| `probe_timeout` | The checks took more than `readiness_timeout_seconds` (0.25) | Find the slow dependency, or raise the limit |
| `database_missing`, `database_unavailable` | No file, or it cannot be read | Check the path and the volume |
| `schema_not_ready` | Revisions differ from the database | Run the upgrade |
| `job_runtime_failed` | The durable-job runtime failed | Read the log |
| `plugin_readiness_failed` | A plugin is not ready, or returns an unknown code | Read the plugin log |
| `vector_readiness_failed`, `lancedb_unavailable`, `sqlite_vectors_unavailable` | The vector backend is not ready | Check the backend |



## Limit requests, streams, and shutdown

Add to the `Stackemic(...)` call:

```python
    request_timeout_seconds=15,
    shutdown_timeout_seconds=10,
```



| `Stackemic(...)` option | Default | Bounds |
| --- | --- | --- |
| `request_timeout_seconds` | 30 | A complete non-streaming request |
| `shutdown_timeout_seconds` | 5 | Drain at stop |
| `readiness_timeout_seconds` | 0.25 | The dependency probes |
| `max_body_bytes` | 1 MiB | A request body; larger answers 413 `payload_too_large` |
| `sync_worker_limit` | 64 | Synchronous workers at the same time |
| `startup_report` | `"auto"` | `"off"` stops the one-line startup report |
| `request_logging` | `True` | The request log |



For a stream, the timeouts cover less:

```text
├──── streaming preflight through response readiness ────┤── stream open ──▶
  slot wait, session, policies, handler start               no timeout
```

After readiness, the active stream lifetime is unbounded unless you set your own limit. The session and the route slot stay held until the source ends or fails, the client cancels, or the server stops. Route `resilience.timeout_seconds` has the same boundary.

At a stop of an installed runtime, open requests and WebSockets get `shutdown_timeout_seconds` to end. Then they get a retryable answer, and the `on_stop` hooks share the same budget. Keep `stackemic runtime stop --timeout` above twice that value (the default is 30), so the stop reports `stopped`.

## Handle a full connection pool

A full pool fails only the requests that need a connection: 503 `database_pool_exhausted`, retryable.

```python
database=SQLite("data/users.sqlite3", pool_size=5, max_overflow=5, pool_timeout_seconds=10),
```

A read on the event loop fails at once; a worker thread waits `pool_timeout_seconds`. All options: [SQLite Options](../10-reference/05-sqlite-options.md).



| Pool user | Connections at the same time |
| --- | --- |
| Requests and WebSocket handlers | One each, while they work with the database |
| [Durable Jobs](../06-capabilities/05-durable-jobs.md) runtime | At most two per process, whatever `max_concurrent_jobs` is |



When clients get this error:

1. Compare `pool_size` plus `max_overflow` with the users above.
2. Find code that holds a connection during a long wait: a WebSocket handler with uncommitted writes, or a wait after a read without `Session.release_read_transaction()`.
3. Raise the pool size only when you know the holders.

## Allow a slow start

`STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS` (default 120) is the whole startup budget of a launcher. A launcher keeps probing while the runtime or the lock owner is alive, also a runtime that another launcher started. Only an exited child, a recorded startup error, an invalid answer, or the end of the budget fails the start.

The log `service.log` shows the progress as `stackemic runtime startup: phase=<phase>`:

```text
lock_acquired ─▶ app_import_started ─▶ app_import_finished
              ─▶ lifespan_started ─▶ ready
```



| Error code | Why |
| --- | --- |
| `application_runtime_startup_timeout` | The budget ended before `ready`. The runtime continues to start; a later command reaches it. Evidence: `runtime_startup_phase`, `runtime_startup_attempt_id`, `busy_probes` |
| `application_runtime_active_unreachable` | The runtime recorded `ready` but does not answer |
| `application_runtime_child_exit` | The launcher child exited non-zero, or without a runtime that holds the service lock |
| `application_runtime_stale_client` | The installed app changed after the launcher started, and its runtime stopped |
| `application_runtime_generation_changed` | A runtime of another generation runs |
| `application_runtime_replacement_timeout` | The previous runtime is still stopping. Run `stackemic runtime stop <application>` |



A message with `Runtime busy (event loop stalled)` means that probes reached the runtime and got no answer in time. An ASGI launcher keeps a listener lease, and takes it again after a compatible restart. While the application is disabled, it prints the reason once and waits. It exits with code 1 on `stale_client` and `generation_changed`, so a supervisor can start a current launcher. See [Troubleshooting](08-troubleshooting.md).

## Size the CLI queue

The installed runtime runs each CLI command in a warm worker process. Set these in its launch environment:

```bash title="runtime.env"
STACKEMIC_RUNTIME_CLI_MAX_RUNNING=4                # warm workers
STACKEMIC_RUNTIME_CLI_MAX_QUEUED_PER_WORKSPACE=16
STACKEMIC_RUNTIME_CLI_MAX_ACTIVE=64
```



| You see | Why | Do this |
| --- | --- | --- |
| 429 `application_runtime_cli_overloaded` | No capacity | Retry, or raise the limits |
| `application_runtime_cli_queue_timeout` | Queued work did not start within the request timeout | Retry, or add workers |



A disconnect cancels queued work. It also stops the worker of running work, and the workspace slot stays taken until that process exits. Time in the queue does not count toward the client read timeout.

## Choose the number of processes

Two options add processes, and they solve different problems:

```mermaid
flowchart LR
    subgraph one["One server with a worker pool"]
        M["Main process: requests, jobs, cache, models"] --> A["Worker"]
        M --> B["Worker"]
    end
    subgraph many["stackemic run --processes 2"]
        P["Port"] --> S1["Complete server"]
        P --> S2["Complete server"]
    end
```



| | Worker pool in `workers.py` | `stackemic run --processes N` |
| --- | --- | --- |
| What runs in parallel | The endpoints that you select | Every endpoint |
| Jobs, watchers, in-memory cache, models, events | Once | Once in each server |
| Memory | One application for each worker | One complete server for each process, plus its own pools |
| Total workers | `processes` of each pool | N times `processes` of each pool |



MCP sessions and result snapshots live in one process. With several processes, the startup report
names each MCP server that needs one, as `mcp_needs_one_process`.

Start with a pool when a few endpoints do heavy Python work. Watch `queued` and `restarted_total` in
`stackemic runtime status`: a queue that stays long needs more workers or a cheaper endpoint, and a
growing restart count means crashes, timeouts, or cancelled calls. Plan memory from `rss_bytes` of each
worker. See [Worker pools](../06-capabilities/23-worker-pools.md).

## Diagnose before you escalate



| You see | Do this |
| --- | --- |
| Readiness fails | Stop traffic. Read `stackemic runtime status` and the readiness `code` |
| `schema_not_ready` | Run `alembic current` and `alembic heads`. If they differ, stop the application, run `stackemic migrate upgrade --app module:attribute`, and start it |
| The database is from a newer release | Deploy that release again, or stop and restore the backup that its upgrade took |
| `schema_revisions_missing` | With no `alembic.ini`, run `stackemic migrate init --app module:attribute` first. In development, start the application, run `alembic revision --autogenerate -m "initial schema"`, commit the file, then run `alembic stamp heads` once |
| Liveness fails | Replace the process. Do not migrate from a serving process |
| Capacity is exhausted | Keep the runtime, lower admission or add workers, retry |
| A stream fails | Read the cancel and source logs. Release only that stream |
| `Application runtime event loop stalled for N s` in the log | Synchronous work blocked the serving loop for 1 s or more. Move it off the loop. Store large values as files |



The `event_loop` field of `/_stackemic/runtime/ready` reports `last_lag_seconds`, `max_lag_seconds`, `stalls`, and `warning_threshold_seconds`.

## Verify the deployment

~~~bash
curl --fail http://127.0.0.1:8000/_stackemic/health  # liveness only
curl --fail http://127.0.0.1:8000/_stackemic/ready   # traffic readiness
stackemic runtime status "users-api"                 # installed runtime
stackemic runtime stop "users-api" --timeout 30
~~~

- `mode="prod"` rejects bootstrap, and startup writes no schema.
- The upgrade receipt and the backup checksum are kept.
- Tests cover: lost dependency, schema not at head, startup timeout, full queue, client cancel, stream failure, and restore.
- Logs and probes show no credentials, raw exceptions, or data of other tenants.
- A health-only probe is not proof of readiness.

An offline freeze artifact does not replace these live checks. `stackemic freeze` lists no `Stack` classes, so `stackemic validate` proves nothing about them.

## Run a server yourself

`stackemic run` starts Uvicorn. Arguments:



| Argument | Default | Effect |
| --- | --- | --- |
| `app` | `app:app` | `module:attribute` |
| `--host`, `-H` | `127.0.0.1` | Bind address. A non-loopback host disables live DevTools discovery and says so |
| `--port`, `-p` | 8000 | Port |
| `--reload`, `-r` | off | Reload on code changes; forces one process |
| `--processes`, `-w` | 1 | [Complete server processes](#choose-the-number-of-processes) |
| `--log-level` | `info` | `debug`, `info`, `warning`, `error`, `critical` |



`stackemic report` and `stackemic stats mapper` print mapper counts (`report` also the mode) of their own process. They load no application.

## Start the runtime at boot

An installed runtime can start with the machine:

```bash
sudo loginctl enable-linger "$SERVICE_ACCOUNT"   # Linux: needed for boot
stackemic runtime service install "$APPLICATION" --environment-file "$PROJECT_ROOT/runtime.env"
stackemic runtime service status "$APPLICATION"  # starts_at: "boot"
```

On Windows, add `--starts-at boot` from an elevated terminal. Platforms, the environment file, and Docker Desktop limits: [Runtime Tools and DevTools](09-runtime-tools.md). Containers keep their own restart policy.

## Stop or disable the runtime

`stackemic runtime stop` ends the runtime that runs now. The next client call, login, or boot can
start it again. To keep an application stopped during an incident, disable it:

```bash
stackemic runtime disable "$APPLICATION" --reason "memory bug while indexing"
stackemic runtime enable "$APPLICATION"
```

A disabled application stays stopped across client calls, reboots, and reinstalls. Each refused
start shows the reason. `enable` does not start the runtime. See "Keeping an application
stopped" in [Runtime Tools and DevTools](09-runtime-tools.md).

## Runtime profiles

One installed application runs one runtime per profile, each with its own runtime home, locks, loopback port, and service. So a checkout runs beside the installed application with no setting:

```text
installed tool (wheel)       ─▶ default runtime
checkout users-api (editable) ─▶ dev-users-api-3f9c0a17e2
worktree fix-login (editable) ─▶ dev-fix-login-a71e5b0c94
```

Stackemic takes the first of these:

1. `STACKEMIC_RUNTIME_PROFILE`, or `--profile` on a `stackemic runtime` command: 1 to 64 letters, digits, `.`, `_`, or `-`. `default` selects the default runtime.
2. For an editable install, `dev-<checkout>-<digest>`: the name of the nearest folder with `.git`, and a digest of the real source path.
3. The default runtime.

A `stackemic runtime` command reads the profile from its environment, not from the current folder:

```bash
STACKEMIC_RUNTIME_PROFILE=alice my-application serve
stackemic runtime status "$APPLICATION" --profile alice
stackemic runtime stop "$APPLICATION" --profile default
```

Every receipt names its `profile` (`null` for the default) and `runtime_home`. `status` also names its `database`. `status` and `stop` list `other_profiles`, so a stop that finds nothing shows what still runs (shortened):

```json
{
  "operation": "runtime.stop",
  "outcome": "absent",
  "profile": "dev-users-api-3f9c0a17e2",
  "other_profiles": [
    {"profile": null, "pid": 41250, "database": "/home/me/.local/share/users-api/users.db",
     "same_database": null}
  ]
}
```

`same_database` is `true` when both use one database, and `null` when either database is not known.

Keep the data of each profile apart. `runtime_profile(app_name)` returns the profile, or `None` for the default:

```python
from pathlib import Path

from stackemic import runtime_profile

def data_root(base: Path) -> Path:
    profile = runtime_profile("users-api")
    return base if profile is None else base / "profiles" / profile
```

### One runtime per database

One installed runtime at most uses each SQLite file, in any profile:

```text
default runtime ── owns ───▶ users.db ◀─── refused ── dev-users-api-…
dev-users-api-… ── owns ───▶ profiles/dev-users-api-…/users.db
```

```text
code=database_owned_by_other_runtime; startup_error=Database '/home/me/.local/share/users-api/users.db'
is owned by the runtime of application 'users-api' (the default profile, pid 41250, runtime home …).
```

`stackemic migrate upgrade` refuses with `migration_database_owned` while such a runtime uses the file. The operating system frees the database when the runtime exits or crashes. A server that you start yourself takes no lock.

## Environment variables



| Variable | Default | Effect |
| --- | --- | --- |
| `STACKEMIC_MODE`, `STACKEMIC_ENV`, `APP_ENV`, `ENV` | `prod` | Mode when `mode="auto"`. `CI`, `GITHUB_ACTIONS`, or `PYTEST_CURRENT_TEST` force `prod` |
| `STACKEMIC_RUNTIME_PROFILE` | see above | Runtime profile |
| `STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS` | 120 | Launcher startup budget |
| `STACKEMIC_RUNTIME_REQUEST_TIMEOUT_SECONDS` | 300 | Client wait for a runtime answer or a queued command |
| `STACKEMIC_RUNTIME_ASGI_LEASE_TIMEOUT_SECONDS` | 10 | Listener lease |
| `STACKEMIC_RUNTIME_CLI_MAX_ACTIVE` | 64 | CLI commands admitted |
| `STACKEMIC_RUNTIME_CLI_MAX_QUEUED_PER_WORKSPACE` | 8 | Queue length |
| `STACKEMIC_RUNTIME_CLI_MAX_RUNNING` | lowest of 8, CPUs, max active | Warm workers |
| `STACKEMIC_CACHE_DIR` | user cache folder | Runtime artifact cache |
| `STACKEMIC_RUNTIME_REGISTRY_DIR` | `runtimes` in the user cache folder | Records of running apps, for DevTools and Vite |
| `STACKEMIC_RUNTIME_CACHE_DISABLE` | unset | `1` stops cache generation; `api.sync` raises |
| `STACKEMIC_BASE_URL` | empty | Base URL in client artifacts when none is given. A failed client export raises `ExportContractError` |
| `STACKEMIC_FILES_ROOT` | unset | [Files](../06-capabilities/16-files.md) root |
| `STACKEMIC_DEVTOOLS_ORIGIN` | unset | DevTools origin of a server that you start |
| `STACKEMIC_APPLICATION_CONTEXT_FILE`, `…_FD` | unset | Credentials of a CLI or MCP call |
| `STACKEMIC_SCHEMA_LOG_STYLE`, `STACKEMIC_LOG_STYLE` | color | `plain`, `none`, `off`, `no_color`, or `no-colors` turns off color of schema logs. The first wins. `NO_COLOR` too |
| `STACKEMIC_DISABLE_AUTO_SYNC` | unset | `1` skips `ensureGeneratedClient` of `@lunisticai/stackemic/node` |
| `STACKEMIC_NO_INPUT`, `STACKEMIC_THEME` | unset | Prompts and colors of [Install, update, and uninstall the global tools](../01-start/02-global-tools.md) |



## Repository deployment example

This repository's `production_baseline`, in `deploy/`, shows one setup. Its values are its own: Stackemic applies none of them to your application and gives no availability or backup guarantee.

```text
deploy/entrypoint.sh ─▶ deploy/prestart.py ─▶ Uvicorn (verify mode)
                        upgrade; on failure: exit 2, no server
```



| Topic | The example |
| --- | --- |
| Data | Database at `/var/lib/stackemic/production-baseline.sqlite3`, on a volume |
| Probes | Image healthcheck on `/_stackemic/ready` |
| Image | OCI version and revision labels; the version is also OpenTelemetry `service.version` |
| Compose | Restart policy, 30 s stop grace, init process, resource limits. `down -v` destroys data |
| Targets | Availability 99.9%, recovery time (RTO) 60 minutes, recovery point (RPO) 15 minutes |
| Backups | Every 10 minutes, off-host, versioned, with encryption (`STACKEMIC_BACKUP_BUCKET`, `STACKEMIC_BACKUP_KMS_KEY_ID`, `STACKEMIC_BACKUP_BUCKET_DEDICATED=true`, AWS credentials) |
| Alert | `stackemic_backup_age_seconds` pages when the newest verified backup is older than 13 minutes |
| Upload check | `get-bucket-versioning`, `generate-data-key-without-plaintext`, `head-object` |
| Escalation | On-call engineer, incident commander, database owner, or security owner |
| CI | Recreates containers with their data and proves a restore before a release |



It runs a restore drill each quarter in an isolated account:

```bash
python deploy/restore_drill.py \
  --backup /recovery/backup.sqlite3 \
  --report /recovery/restore-drill.json \
  --max-rpo-seconds 900 \
  --max-rto-seconds 3600
```

A rollback is a restore of a verified backup while the application is stopped. Stackemic has no downgrade command.

## Next steps

- Restore a backup or change the schema: [Migrations and Recovery](04-migrations-and-recovery.md).
- Make backups with `stackemic.databases.backups` and record evidence: [Observability](07-observability.md).
