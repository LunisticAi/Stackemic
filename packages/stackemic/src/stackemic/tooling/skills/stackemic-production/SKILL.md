---
name: stackemic-production
description: Operate a deployed Stackemic application with verified schema, readiness, capacity, shutdown, observability, and recovery evidence.
---

<!-- docsdoc:managed-skill -->

<!-- docsdoc:skill-dependencies {"references":[],"skill":"stackemic-production","version":1} -->

# Stackemic Production

## Overview

Run a Stackemic application for real users: verify the schema at startup, probe readiness, bound requests and shutdown, and diagnose incidents. You need a project root, a database, a migration step, a process supervisor, and your own backup and log destinations. Keep the development profile for local learning. Full guide: [Production](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/09-operate/03-production.md).

## Workflow

1. Set `mode="prod"`, an absolute existing `project_root`, an explicit database, and `SchemaManagementConfig(mode="verify")`.
2. Stop the server processes that you run yourself. Run `stackemic migrate upgrade --app module:attribute`.
3. Start the application. Probe liveness and readiness separately.
4. Set request, shutdown, startup, worker, and queue limits.
5. Stop with SIGTERM. Keep the backup receipts and the logs.
6. For schema changes and restore order, see [Schema Lifecycle](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/09-operate/05-schema-lifecycle.md).

#### Run migrations as a deployment phase

Run from the project root:

```bash
cd /srv/users-api
stackemic migrate upgrade --app app:app
alembic current
alembic heads
```

`upgrade` stops the runtime of an installed application (the background process of `stackemic runtime`) itself.

A server that you start yourself (`stackemic run`, Uvicorn, a container) takes no database lock and is not detected, so stop it first. The command backs up a database that has a pending revision, applies all revisions in one transaction, and checks the result.

`--json` prints the receipt. Start the application only when `alembic current` and `alembic heads` print the same revisions. All options and failure codes: [Migrations](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/09-operate/04-migrations-and-recovery.md).

When a deployment also replaces an installed application, call `stackemic.tooling.migrations.upgrade_candidate_application()` from the new environment. It stops the runtime, upgrades, starts the new application, and compares its readiness attestation with the receipt.

## Checks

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

## Examples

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

### Diagnose before you escalate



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
