# Schema Lifecycle

Change your models, let Alembic write the revision, and apply it. You use the standard `alembic` commands in the project directory. Stackemic adds `stackemic migrate` for production upgrades and development resets.

One revision file carries a model change to every database:

```text
models in app.py
  │  alembic revision --autogenerate
  ▼
revision file, committed
  ├─▶ alembic upgrade heads       development database
  ├─▶ upgrade heads, then check   CI, on a new database
  └─▶ stackemic migrate upgrade   production: backup, then upgrade
```

## Change the schema in development

```python title="app.py"
from stackemic import BaseModel, Stack, Stackemic
from stackemic.databases import SQLite

class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str

app = Stackemic("users-api", stacks=[User], database=SQLite("dev.sqlite3"), mode="dev")
```

Create the Alembic files and the first revision. The outputs on this page leave out most Alembic log lines, and show the project at `/srv/users-api`.

```bash
stackemic migrate init --app app:app
alembic upgrade heads          # creates the database
alembic revision --autogenerate -m "initial schema"
alembic upgrade heads
alembic check
```

```text
INFO  [alembic.autogenerate.compare.tables] Detected added table 'users'
Generating /srv/users-api/migrations/versions/4c4531346529_initial_schema.py ...  done
INFO  [alembic.runtime.migration] Running upgrade  -> 4c4531346529, initial schema
No new upgrade operations detected.
```

Then add `email: str | None = None` to `User`, and repeat the loop.

```bash
alembic revision --autogenerate -m "add email"
stackemic migrate upgrade --app app:app    # or: alembic upgrade heads
```

```text
Running: alembic upgrade heads
Backup: /srv/users-api/dev.sqlite3.backups/dev-20261223T152647890985Z-ac74a43f.sqlite3
Database: /srv/users-api/dev.sqlite3 at 8c73d7eea183, hotswap_0001, jobs_0002, mesh_0006
```

Read each generated file and commit it with the model change. If a development start built the tables before your first revision, record it with `alembic stamp heads`: see [Migrations and Recovery](04-migrations-and-recovery.md).

## Find the command for a task



| Task | Command |
| --- | --- |
| Write the Alembic files | `stackemic migrate init --app <module>:<attribute>` |
| Write a revision | `alembic revision --autogenerate -m "<change>"` |
| Write an empty revision, to fill by hand | `alembic revision -m "<change>"` |
| Apply every revision | `alembic upgrade heads` |
| Check that the models match the revisions | `alembic check` |
| Check in CI, on a new database | `alembic upgrade heads && alembic check` |
| See the recorded revisions, the file heads, the history | `alembic current`, `alembic heads`, `alembic history` |
| Join two heads | `alembic merge -m "merge" <head1> <head2>` |
| Record revisions without running them | `alembic stamp heads` or `alembic stamp <revision>` |
| Upgrade production, with a backup | `stackemic migrate upgrade --app <module>:<attribute>` |
| Delete and rebuild a development database | `stackemic migrate reset --app <module>:<attribute> --yes` |



Run `alembic` from the project directory. `--app` is `module:attribute`, `app:app` by default; `init` requires it. No command takes a database path: the target is the `database=` setting.

Options, exit codes, and error codes of `stackemic migrate`: [Migrations and Recovery](04-migrations-and-recovery.md).

## Read the project files

`stackemic init` and `stackemic migrate init` write these files:

```text
project/
  alembic.ini              version locations and import path
  migrations/
    env.py                 loads your application
    script.py.mako         template of each revision file
    versions/              your revisions: commit every file
```

Every upgraded database also has the framework tables. Their names start with `_stackemic_`, so your models must not use that prefix. What each file holds: [Migration Revisions Reference](../10-reference/12-migration-revisions.md).

## Choose what the application start does

The database records its revisions in one table, `alembic_version`. `SchemaManagementConfig.mode` sets how a start treats it. It is separate from `Stackemic(mode=...)`.



| Database | Start mode | Tables come from |
| --- | --- | --- |
| File, development | `bootstrap` | The revision files. Without any, the models. |
| In memory | `bootstrap` | The same. No file is written. |
| File, production | `verify` | The revision files only. The database must be at the heads. |



`mode="dev"` selects `bootstrap` by default, and you can state it as `SchemaManagementConfig(mode="bootstrap")`. Every other runtime mode selects `verify`. Production rejects `bootstrap`.

The full contract and the errors: [Schema Management Reference](../10-reference/11-schema-management.md).

## Run in production

Change these lines in `app.py`. A file database in `verify` mode needs `project_root`, the absolute folder that holds `alembic.ini`.

```python
from pathlib import Path

from stackemic import SchemaManagementConfig

app = Stackemic(
    "users-api",
    stacks=[User],
    database=SQLite("data/users.sqlite3"),
    mode="prod",
    project_root=Path(__file__).resolve().parent,
    schema_management=SchemaManagementConfig(mode="verify"),
)
```

```python title="start.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

with LifespanTestClient(app.app):
    print(app.runtime_state.status)
```

Before the upgrade, `python start.py` fails. Two lines of its error:

```text
Reason: database_missing
Database issue: The database file does not exist.
```

Upgrade, then start:

```bash
stackemic migrate upgrade --app app:app
python start.py
```

```text
Running: alembic upgrade heads
Backup: none (new database)
Database: /srv/users-api/data/users.sqlite3 at 8c73d7eea183, hotswap_0001, jobs_0002, mesh_0006
ready
```

The last line follows the JSON startup report. A database behind the heads fails the start with `schema_not_ready`: run the same upgrade. For the upgrade steps, the receipt, and the restore of a backup, see [Migrations and Recovery](04-migrations-and-recovery.md).

## Reset a development database

`reset` stops a running application runtime, deletes the database file with its `-wal`, `-shm`, and `-journal` files, and runs the development start.

```bash
stackemic migrate reset --app app:app --yes
```

```text
Deleted /srv/users-api/dev.sqlite3
Running: alembic upgrade heads
Database: /srv/users-api/dev.sqlite3 at 8c73d7eea183, hotswap_0001, jobs_0002, mesh_0006
```

An application that starts in `verify` mode gets `migration_reset_refused`.

## Add the columns of a plugin release

A model that extends a plugin base model, such as `BaseUser`, gets its columns from your revisions. A new plugin release can add a column. Run these after you upgrade the package:

```bash
alembic check
alembic revision --autogenerate -m "<change>"    # when check reports operations
```

A production start never compares the models with the database. Only `alembic check`, in CI, finds the missing column.

## Next steps

- Deploy and recover: [Migrations and Recovery](04-migrations-and-recovery.md).
- Edit revision files and fix a failed command: [Migration Revisions Reference](../10-reference/12-migration-revisions.md).
- Mounted applications with their own database (`preserve` mode): write their revisions in their own project directory, then see [Migrations and Recovery](04-migrations-and-recovery.md).
