# Persistence Boundary

Stackemic owns models, schema, `Session`, serialization, routes, and clients. Your services own
side effects: queues, subprocesses, files, notifications, provider calls.

## Put the boundary in the right place

The endpoint stores rows through `Session` and hands the side effect to a service in `ctx`.

```python title="app.py"
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Mapped, String, mapped_column

class Notifier:  # a side effect: your code, not persistence
    def ticket_opened(self, title: str) -> None:
        print(f"notify: {title}")

class Ticket(Stack(BaseModel)):
    __tablename__ = "tickets"

    title: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="open")

    @POST(auth=False)
    def create(self, title: str):
        ticket = Ticket(title=title)
        Session.add(ticket)
        Session.commit()  # commit first, then notify
        self.ctx.notifier.ticket_opened(ticket.title)
        return {"id": ticket.id, "status": ticket.status}

    @POST("{ticket_id}/close", auth=False)
    def close(self, ticket_id: str):
        Session.get(Ticket, ticket_id).status = "closed"  # the request commits

    @GET(auth=False)
    def listing(self):
        return [
            {"title": t.title, "status": t.status, "touched": t.updated_at != t.created_at}
            for t in Session.query(Ticket)
        ]

api = Stackemic(
    "support-api",
    stacks=[Ticket],
    database=SQLite("support.db"),
    prefix="/api",
    ctx={"notifier": Notifier()},
    mode="dev",
)
```

```python title="run.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import api

with LifespanTestClient(api.app) as client:  # runs the app without a server
    ticket = client.post("/api/tickets/create", json={"title": "Printer on fire"}).json()
    print(ticket["status"])
    client.post(f"/api/tickets/{ticket['id']}/close")
    print(client.get("/api/tickets/listing").json())  # a new request, a new Session
```

```text
notify: Printer on fire
open
[{'title': 'Printer on fire', 'status': 'closed', 'touched': True}]
```

Verify an update in a new request or `Session`, not from the changed response.

## Let only Alembic write the schema

`stackemic init` and `stackemic migrate init --app <module>:<attribute>` write `alembic.ini`,
`migrations/env.py`, `migrations/script.py.mako`, and `migrations/versions/`.

`env.py` imports `load_application`, `connect`, `stackemic_metadata`, and `stackemic_options` from
`stackemic.migrations`. Alembic offline (`--sql`) mode is not supported.

All heads are rows of `alembic_version`:



| Heads | Source |
| --- | --- |
| Application | `migrations/versions/` |
| Each merged application with its own revisions | Its versions directory |
| `durable_jobs` `jobs_0002`, `node_network` `mesh_0006`, `hotswap` `hotswap_0001` | `stackemic.databases.migrations:framework` |



`version_locations` in `alembic.ini` lists all of them, or Stackemic refuses with
`migration_alembic_config_invalid`. An upgrade to the heads creates the framework tables even when
the application does not use them.

Keep these invariants when you change schema code:



| Invariant | Meaning |
| --- | --- |
| Alembic is the only schema writer | State is `alembic_version` and revision files. Plain `alembic` works |
| One printed command | Each convenience equals one Alembic command. Only the revision hook adds behavior |
| Alembic errors stay | A failure keeps Alembic's message and names the next command |
| Reserved names | An application `_stackemic_` table fails with `migration_reserved_table_name` |
| One write path | Migration writes go through `migration_connection` |
| Checks only read | `verify` startup and readiness change no schema |
| Framework tables | They equal the framework head. A change needs a new framework revision |



The revision hook bases a new revision on the application head, and writes a complete first revision
from an empty schema. With two application heads it refuses and names `alembic merge`. Until the
merge, `alembic upgrade heads` applies both.

## Write the first revision

A development start builds the tables of the example without a revision. Record them once:

```bash
alembic revision --autogenerate -m "initial schema"
alembic stamp heads   # on the database that the start built
alembic check
```

```text
No new upgrade operations detected.
```

On a project with no database, do not stamp. Run `alembic upgrade heads` before and after the
`revision` command. Read and commit the revision file.

In CI, run `alembic upgrade heads && alembic check` on a new database.

## Know what startup does

A development application (`mode="dev"`, or `STACKEMIC_MODE=dev`) starts with `bootstrap`. Any
other starts with `verify`. With `mode="auto"`, the default, the environment decides, else `prod`.
`schema_management={"mode": ...}` changes the schema mode, but production refuses `bootstrap`.



| Start | Action |
| --- | --- |
| `bootstrap`, or any in-memory database | Runs `alembic upgrade heads` in process. A history without revision files gets tables, columns, and indexes from its models, with no record |
| `verify` | Reads only. Compares `alembic_version` with the heads of the revision files |





| You see | Why | Do this |
| --- | --- | --- |
| `ValueError: File-backed schema verification requires an explicit absolute existing project_root.` | `verify` start of a file database without `project_root` | Pass `project_root`, or set `mode="dev"` |
| `schema_not_ready` | `verify`: the database is not at the heads | `stackemic migrate upgrade` |
| `schema_revisions_missing` | `verify`: a history has no revision files | Write the first revision |
| `database_missing` | `verify`: no database file | Check the path, or upgrade |
| `schema_lock_failed` | A second process cannot get the bootstrap lock | Start one process for each database file |
| `The models differ from the revisions (1 changes). ...` | `bootstrap` warning. The start continues | `alembic revision --autogenerate -m "<change>"` |
| `table tickets already exists` | A revision creates a table that a development start built | `alembic stamp heads`, or `stackemic migrate reset` |



`verify` never compares models, and no start refuses on a model difference. Node state and hotswap rows are data: startup writes them in both modes.

## Build tables from models in code

Both `stackemic.databases.migrations` functions add only missing tables, columns, and indexes, and
record no revision.



| Function | Behavior |
| --- | --- |
| `build_from_models(target, connection)` | Takes a `MigrationTarget`. Skips each history that has revision files and the tables of other histories |
| `build_from_metadata(metadata, connection, exclude=...)` | Takes one `MetaData`. Reads no project |



`testing_database_for` calls `build_from_metadata`, so its in-memory database has the tables of the
given models in every working directory.

## Upgrade or reset with stackemic migrate

`stackemic migrate upgrade` works in this order:

```text
lifecycle lock and maintenance lease
  └▶ stop the running runtime (receipt["stop"])
      └▶ runtime fence and the lock of every database
          └▶ plan each database (_plan only reads)
              └▶ back up each database that changes
                  └▶ alembic upgrade heads, SQLite integrity check
```

- `process_databases` lists preserve children before their host. A child that starts in
  `bootstrap` mode or lives in memory is skipped.
- `receipt["stop"]` is the stop receipt. With several databases, a failure carries
  `details["receipt"]`.
- The runtime stays stopped until the next client call.
- A caller that passes `maintenance_lease` to `upgrade_application_database` owns the stop.
- Old version-table rows move into `alembic_version` first.

`stackemic migrate reset --yes` stops the runtime, deletes the database file and its `-wal`,
`-shm`, and `-journal` files, then runs the development start. It keeps preserve-child databases
and refuses `verify` mode (`migration_reset_refused`). `migrate init` refuses existing files
(`migration_project_exists`).

All options: [Migrations and Recovery](../../user/09-operate/04-migrations-and-recovery.md). Error codes:
[Schema Management Reference](../../user/10-reference/11-schema-management.md).

## Keep existing mappings when a plugin changes a model

Model augmentation reads the columns of the SQLAlchemy mapper. Existing primary keys, types,
defaults, and field attributes stay as they are.



| Change to a mapped model | Result |
| --- | --- |
| Same columns and relationships | The mapper and its field descriptors stay. Change tracking still works |
| Added column or relationship | The registry mappings are rebuilt |
| Removed column or relationship | `RuntimeError`: `Cannot remap <Model>; ...` |



So `Timestamps` or `Cache` can refresh metadata without a new column and keep change tracking.
`BaseModel.updated_at` changes on each update.
