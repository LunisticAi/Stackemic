# Observability

Find out why a running application fails: its request, adapter, database, provider, or lifecycle. Stackemic gives you request IDs, structured log events, health and readiness routes, and optional telemetry.

```python title="app.py"
import logging

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite

FIELDS = ("request_id", "status_code", "failure_code")

class Line(logging.Formatter):
    def format(self, record):  # the message and its fields, no traceback
        values = [f"{key}={getattr(record, key)}" for key in FIELDS if hasattr(record, key)]
        return f"{record.levelname} {record.getMessage()}\n  {' '.join(values)}"

handler = logging.StreamHandler()
handler.setFormatter(Line())
logging.basicConfig(level=logging.WARNING, handlers=[handler])

class Item(Stack(BaseModel)):
    __tablename__ = "items"

    @GET
    def broken(self):
        raise RuntimeError("price feed is down")

api = Stackemic(
    "observability-docs",
    stacks=[Item],
    database=SQLite("app.db"),
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
```

```python title="call.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    ready = client.get("/_stackemic/ready").json()
    print(ready["ok"], ready["code"], ready["sync_workers"]["detached"])
    reply = client.get("/items/broken", headers={"X-Request-ID": "report-42"})
    print(reply.status_code, reply.headers["x-request-id"])
```

`python call.py` prints this, and writes the two log records to stderr:

```text
True ok 0
500 report-42
```

```text
ERROR stackemic.request.error: price feed is down
  request_id=report-42 status_code=500 failure_code=unhandled_exception
ERROR Request completed
  request_id=report-42 status_code=500 failure_code=unhandled_exception
```

The caller's `X-Request-ID` comes back in the response and appears in both records. Framework SQL engines hide statement parameters, so a logged statement shows placeholders, not values. Your application sets up the process loggers: Stackemic does not rewrite root or `uvicorn*` handlers. Log options are in [Logging](../07-plugins/06-logging.md).

## Find the signal for your question



| Question | Signal | Where |
| --- | --- | --- |
| Is the process alive? | `status`, `name`, `activations`, `sync_workers` | `GET /_stackemic/health` |
| Can it take requests? | `ok`, `code`, `checked_at`, `activations`, `sync_workers`; also `jobs`, `network`, `hint` when they apply | `GET /_stackemic/ready`; 503 when not ready |
| What started? | Startup report ([Runtime Tools and DevTools](09-runtime-tools.md)), event `stackemic.startup_report` | Terminal or logger `stackemic.runtime.startup` |
| Why did a request fail? | `stackemic.request.error`: `failure_code`, `phase`, `exception_type`, `request_id`, route | Your logs |
| How long did it take? | `Request completed`: `duration_ms`, `status_code` | Logger `stackemic.requests` |
| Which handler still runs after its request ended? | `stackemic.sync_workers.detached` warning with its thread stack | Your logs; `sync_workers.detached` in health |
| Who holds the SQLite write lock? | `SQLite database is locked` warning with the open transactions | Logger `stackemic.databases.sqlite` |
| Is the server loop blocked? | `event loop stalled` warning; `event_loop` | Installed runtime log and status |
| What is an installed runtime doing? | `stackemic runtime status <app>`, `stackemic runtime stack <app>` (thread stacks) | Terminal |



The two `/_stackemic/` routes exist when runtime tools ([Runtime Tools and DevTools](09-runtime-tools.md)) enable health, as in `mode="dev"`. Production disables them by default.

## Diagnose in order

```text
1. Readiness and dependencies ──▶ is the lifecycle or a provider down?
2. Capacity, timeouts, streams ─▶ is the server out of workers?
3. Logs for one request_id ─────▶ route, runtime, database, provider
4. Schema against the release ──▶ does the database match the code?
5. Verified backup ─────────────▶ before recovery, if data is in doubt
```

Before you restart or change anything, record the application, release, environment, route, request ID, database identity, and schema revision. Keep the error details, with secrets removed. A successful HTTP status does not prove that a write committed.

## Check the schema of a running process

```bash
alembic current   # revisions that the database records
alembic heads     # revisions that the project files define; the two must match
```

The public `/_stackemic/ready` has no schema details. An installed runtime gives them to its clients as `schema_attestation`: see [Schema Management Reference](../10-reference/11-schema-management.md).

## Back up before you repair

```python title="backup.py"
from pathlib import Path

from stackemic.databases.backups import (
    create_backup,
    default_backup_directory,
    list_backups,
    prune_backups,
    verify_backup,
)

database = Path("app.db")
directory = default_backup_directory(database)
backup = create_backup(database, directory)
verify_backup(backup)
prune_backups(directory, keep_newest=3)
print(directory, len(list_backups(directory)), sorted(backup.to_dict()))
```

```text
app.db.backups 1 ['created_at', 'path', 'sha256', 'size', 'source']
```



| Function in `stackemic.databases.backups` | Effect |
| --- | --- |
| `create_backup(database, destination)` | Online SQLite backup with integrity check, SHA-256, private JSON sidecar. Returns `DatabaseBackup`. |
| `verify_backup(backup)` | Checks size, digest, and integrity |
| `list_backups(destination)` | The backups, oldest first |
| `prune_backups(destination, keep_newest=N)` | Removes all but the newest N |
| `discard_backup(backup)` | Removes one backup and its sidecar |
| `default_backup_directory(database)` | `<database file name>.backups` beside the database, as `stackemic migrate upgrade` uses |



A failure raises `DatabaseBackupError` with code `backup_source_missing`, `backup_integrity_failed`, or `backup_invalid`.

## Add traces and metrics

Telemetry is off until you add the plugin. Install it with `uv add stackemic-telemetry`, then change `app.py`:

```python
from stackemic.plugins.telemetry import Telemetry

# a new argument of Stackemic(...)
plugins=[Telemetry()],
```

Your application sets the OpenTelemetry providers and exporters: without them, nothing is sent. Use `Telemetry(enabled=True, required=True)` when a start must fail without OpenTelemetry. Stackemic adds no automatic database tracing. It does not trace caches or third-party SDKs either.

Alert on `stackemic.errors.by_failure_code` to count failures. The setup, options, and full metric list are in [Telemetry](../07-plugins/11-telemetry.md).

## Run the example dashboards

`deploy/docker-compose.yml` in the Stackemic repository runs a collector, dashboards, and alerts next to the production example:

```text
application ─▶ OpenTelemetry Collector ─┬─▶ Prometheus ─▶ Alertmanager
                                        ├─▶ Tempo
                                        └─  Grafana reads Prometheus and Tempo
```

Prometheus, Alertmanager, and Grafana start only with the `observability` profile. Two of them stop at once when their variable is not set:



| Service | Address | Required variable |
| --- | --- | --- |
| Grafana | `http://127.0.0.1:3000` | `GRAFANA_ADMIN_PASSWORD`, the password of the `admin` user |
| Alertmanager | `http://127.0.0.1:9093` | `ALERTMANAGER_WEBHOOK_URL`, the address that receives the alerts |
| Prometheus | `http://127.0.0.1:9090` | none |



Set these variables, and the ones that the application service requires, then start the profile:

```bash
docker compose -f deploy/docker-compose.yml --profile observability up -d
```

## Next steps

- [Troubleshooting](08-troubleshooting.md): ordered diagnosis
- [Migrations and Recovery](04-migrations-and-recovery.md): schema recovery and backup restore
