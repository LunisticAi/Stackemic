# Migrations

Use this skill when a database that holds records must gain or change tables, columns, types, or indexes while the records stay valid. Write a revision with `alembic revision --autogenerate`, check it in CI with `alembic check`, and apply it in production with `stackemic migrate upgrade`. Upgrade writes the schema. Startup only verifies it.

A revision is one Python file that describes one schema change. Yours are in `migrations/versions/`.

## Add a column and keep the rows

```python title="app.py"
from stackemic import BaseModel, Stack, Stackemic
from stackemic.databases import SQLite

class User(Stack(BaseModel)):
    __tablename__ = "users"
    id: str
    email: str

app = Stackemic("users-api", stacks=[User], database=SQLite("data/users.sqlite3"), mode="dev")
```

Set up once. A project from `stackemic init` already has the files that `migrate init` writes.

```bash
stackemic migrate init --app app:app
alembic upgrade heads                                   # creates the database
alembic revision --autogenerate -m "initial schema"
alembic upgrade heads
```

Then add one field to `User`, under `email`:

```python
    name: str | None = None
```

```text
$ alembic check
FAILED: New upgrade operations detected: [('add_column', None, 'users', ...)]

$ alembic revision --autogenerate -m "add name"
Generating migrations/versions/26f41ece25fb_add_name.py ...  done

$ stackemic migrate upgrade --app app:app
Running: alembic upgrade heads
Backup: data/users.sqlite3.backups/users-20261223T153237381158Z-39cbf1a2.sqlite3
Database: data/users.sqlite3 at 26f41ece25fb, hotswap_0001, jobs_0002, mesh_0006
```

The rows stay. Outputs on this page show relative paths, no `INFO` lines, and `...` for cuts.

Every schema change takes four steps (all commands: [Schema Lifecycle](05-schema-lifecycle.md)):

1. Change the models and run `alembic revision --autogenerate -m "<change>"` in the project directory. Read the file and commit it with the model change.
2. In CI, run `alembic upgrade heads && alembic check` on a new database. Do not merge while `alembic check` fails.
3. Stop every server process that you run yourself on the target database. Run `stackemic migrate upgrade --app A`. It stops a running application runtime itself, and prints `Running: alembic upgrade heads`.
4. Start the application in verify mode. With health routes on, confirm that `/_stackemic/ready` returns HTTP 200.

## Create the first revision

Without the files of `migrate init`, `alembic` fails with `No 'script_location' key found in configuration`.



| Your development database | Do this |
| --- | --- |
| None yet | `alembic upgrade heads`, then `alembic revision --autogenerate`, then `alembic upgrade heads` |
| Built by a development start | `alembic revision --autogenerate`, then `alembic stamp heads` once |



Alembic autogenerates only at heads (else `Target database is not up to date`). A development start builds the tables from the models, so an upgrade fails until you stamp it. `stackemic migrate upgrade` prints:

```text
error[migration_alembic_failed]: Alembic failed: OperationalError: ...
table users already exists
...
A development start built these tables from the models before the first revision.
Record the revisions once with: alembic stamp heads. Or delete the development
database with: stackemic migrate reset --app <module>:<attribute> --yes
```

Stamp keeps data; reset drops it. A `verify` application needs a revision before its first deployment.

## Edit a revision

Read each generated file before you commit it. `--autogenerate` sees a rename as a drop and an add, which loses the data. Replace those operations by hand, and use `batch_alter_table` for every change to an existing SQLite table.

```python
# upgrade() of a revision file
def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        # rename a column and keep its data
        batch.alter_column("email", new_column_name="contact_email")
        # a required column on a table with rows needs a server default
        batch.add_column(sa.Column("plan", sa.String(20), nullable=False, server_default="free"))
    # change data: keep the statement safe to run twice
    op.execute("UPDATE users SET plan = 'pro' WHERE contact_email LIKE '%@example.com'")
```

Without a server default, add the column as nullable, fill it with `op.execute(...)`, then make it required in a second batch step. Data and schema changes share one transaction, so a failure rolls both back.

Two revisions with one parent give two heads, and `alembic revision` then prints the `alembic merge` command to run. Merging, and the revisions of a merged application (`migrations=`): [Migration Revisions Reference](../10-reference/12-migration-revisions.md).

## Upgrade at deployment

`stackemic migrate upgrade --app A` is the only command that writes the schema of a production database. It stops a running application runtime itself and leaves it stopped. A client call during the upgrade waits; the next one starts the runtime on the new heads. Stop the server processes that you run yourself first.

```bash
stackemic migrate upgrade --app users.app:app --lock-timeout 30
stackemic migrate upgrade --app users.app:app --stop-timeout 60 --backup-directory /var/backups/users
stackemic migrate upgrade --app users.app:app --json
alembic current
alembic heads
alembic check
```



| Option | Default | Effect |
| --- | --- | --- |
| `--app module:attribute` | `app:app` | The application to upgrade |
| `--lock-timeout SECONDS` | `0` | Extra wait for the maintenance lease (the lock that allows one upgrade) |
| `--stop-timeout SECONDS` | `30` | Limit for the stop of a running runtime |
| `--backup-directory PATH` | `<database directory>/<database file name>.backups/` | Where the backup goes |
| `--json` | off | Prints the receipt, or the failure, as one JSON object |



The command runs these steps in order:



| Step | What happens | Failure code |
| --- | --- | --- |
| 1 | Takes the maintenance lease | `migration_maintenance_active` |
| 2 | Stops a running runtime | `migration_runtime_active` |
| 3 | Takes the runtime lock and the database lock | `migration_runtime_lock_invalid`, `migration_database_owned` |
| 4 | Checks revisions; backs up a database that has data and will change | `migration_alembic_failed`, `backup_source_missing` |
| 5 | Opens one transaction; moves old version tables, if any, into `alembic_version`, and prints the SQL | `migration_revision_unknown` |
| 6 | Runs `alembic upgrade heads`, foreign keys suspended | `migration_alembic_failed` |
| 7 | Checks foreign keys; a violation rolls back everything | `migration_foreign_key_violation` |
| 8 | Commits, then runs `PRAGMA integrity_check` | `migration_integrity_failed` |



Exit code: 0 on success, 2 on failure. A failure prints `error[<code>]: <message>` on standard error. With `--json` it is an object on standard output, with `operation`, `outcome: "failed"`, `code`, `message`, and usually `details`.

### Read the receipt

The `--json` receipt has these keys:



| Key | Value |
| --- | --- |
| `operation`, `application`, `database` | `upgrade`, the application name, the database file |
| `database_identity` | Opaque identity of the database file |
| `outcome`, `changed` | `applied` and `true` when something changed, else `noop` and `false` |
| `backup` | `null` for a new database or no pending revision. Otherwise `path`, `sha256`, `size`, `created_at`, `source` |
| `before`, `after` | `current` (at heads), `heads`, `recorded`, `unknown` (in no file) |
| `moved` | `revisions`, `removed`, `retired`, `tables`, `statements` of the old-table move. The lists are empty when no old version table moves |
| `stop` | The runtime stop. `outcome` is `stopped` or `absent` |
| `databases` | One entry per database of the process |



Plain `alembic upgrade heads` does not read old version tables (`_stackemic_framework_version`, `_stackemic_version_<name>`). Run `stackemic migrate upgrade --app A` on such a database. Until then, a `verify` start fails with `schema_not_ready`, and the message names the tables and `stackemic migrate upgrade`. A development start moves the old tables in the same way. A row that no revision file contains stops the upgrade with `migration_revision_unknown` before any write. A second upgrade finds no old tables and changes nothing.

## Upgrade a host with preserve children

A host can mount an application in `preserve` mode, where the child keeps its own database. The same command upgrades all of them, at any depth. It locks, checks, and backs up every database before it changes the first one.

```text
lock all ─▶ check all ─▶ back up all ─▶ upgrade billing ─▶ upgrade shop
                                        (child first)      (host last)
```

A running host runtime also locks its children, so an upgrade of a child alone fails with `migration_database_owned`. With a child `billing` and `--backup-directory bk`, after a change to `billing` only:

```text
Running: alembic upgrade heads
Application billing (/apps/billing): applied
Backup: bk/billing/billing-20261223T153051891943Z-ad88a252.sqlite3
Database: billing/billing.sqlite3 at 945c4e9a534c, hotswap_0001, jobs_0002, mesh_0006
Application shop: noop
Backup: none (no pending revision)
Database: shop/shop.sqlite3 at f3a357d6548a, hotswap_0001, jobs_0002, mesh_0006
```

The host backup goes to `PATH`, a child backup to `PATH/<child>`, a grandchild to `PATH/<child>/<grandchild>`. In the JSON receipt, the top-level keys describe the host; `outcome` and `changed` are `applied` and `true` when any database changed. Each `databases` entry adds `mount_path`.

An entry `outcome` is `applied`, `noop`, `failed`, `pending` (the command stopped before it), or `skipped`. A `skipped` entry has a `reason`: `bootstrap` (the child upgrades itself at start) or `in_memory`.

The databases do not share a transaction. A failure stops the command and keeps the databases already upgraded. The error names the application, and `details.receipt` holds the receipt. Fix the cause and run again, or restore the backup of each `applied` entry.

## Restore a backup

Stop the application. Copy the backup file over the database file. This script does it after `stackemic.databases.backups.verify_backup` checks size, SHA-256, and `PRAGMA integrity_check` (`backup_invalid`).

```python title="restore.py"
import shutil
from pathlib import Path

from stackemic.databases.backups import list_backups, verify_backup

backup = list_backups(Path("data/users.sqlite3.backups"))[-1]  # the newest
verify_backup(backup)
for suffix in ("-wal", "-shm", "-journal"):  # leftovers of the replaced database
    Path("data/users.sqlite3" + suffix).unlink(missing_ok=True)
shutil.copy(backup.path, "data/users.sqlite3")
print("restored", backup.path.name)
```

```text
$ python restore.py
restored users-20261223T153237381158Z-39cbf1a2.sqlite3
$ alembic current
1b155386a3ae
hotswap_0001 (head)
jobs_0002 (head)
mesh_0006 (head)
```

The application revision has no `(head)` mark: the database is behind, and `stackemic migrate upgrade` applies the newer ones again. An upgrade whose backup fails its check changes nothing (`backup_integrity_failed`).

## Move, copy, or roll back a database

The migration state is in the table `alembic_version`, not in a file.



| Case | You see | Do this |
| --- | --- | --- |
| You copy or move the database file | It works | Nothing |
| The database records a revision that your files do not contain: another project, or a newer release upgraded it | `upgrade`: `migration_alembic_failed`, `Can't locate revision identified by '...'`. `verify` start: `schema_not_ready` | Use the matching revision files: deploy that release, or restore the backup its upgrade took |



A crash during `stackemic migrate upgrade` leaves the database at its old revisions. SQLite rolls back its journal at the next open, and the backup stays. Run `alembic current`, then upgrade again.

## Reset a development database

```bash
stackemic migrate reset --app app:app --yes
```

It deletes the database and builds it again: see [Schema Lifecycle](05-schema-lifecycle.md). It also takes `--lock-timeout`, `--stop-timeout`, and `--json`. It refuses `verify` applications and keeps the databases of preserve children.

What a start does in `bootstrap` and `verify` mode: [Schema Management Reference](../10-reference/11-schema-management.md).

## Add seed rows

Seed rows are explicit input of the application:

```text
Stackemic(..., seeds={User: [{"id": "admin", "name": "Admin"}]})
```

The runtime never derives seed data, and a seed is not a migration. See [Stackemic Constructor](../10-reference/01-stackemic-constructor.md).

Keep schema changes separate from endpoint ownership. Use [Production](03-production.md) for readiness and deployment startup. Use `stackemic-production` for operational evidence. 

Schema commands are these only: `alembic revision --autogenerate`, `alembic upgrade heads`, `alembic check`, `alembic stamp`, `alembic current`, `alembic heads`, `alembic history`, `alembic merge`, and `stackemic migrate upgrade` (production), `stackemic migrate reset --yes` (development only), and `stackemic migrate init`. Run no other `stackemic migrate` subcommand. Use `alembic check` for the model check and `alembic stamp heads` for the first revision of a development database. A destructive reset is explicit operator work, limited to development. It is never an implicit fallback of startup.

## Before you ship

Confirm these facts:

- `alembic upgrade heads && alembic check` passes in CI on a new database.
- No model uses a table name that starts with `_stackemic_` (`migration_reserved_table_name`).
- Production startup never runs DDL. Only `stackemic migrate upgrade` writes the schema.

## API key locator migration

To change how API keys are stored, revoke and remove all existing api-key rows before the cutover. Add a unique index on `key_locator`, then issue replacement keys with `generate_api_key()`. See [Auth](../07-plugins/02-auth.md).

## Error codes



| Code | Why | Do this |
| --- | --- | --- |
| `migration_arguments_invalid` | Bad or missing argument (always JSON) | `--help` |
| `migration_alembic_failed` | Alembic failed; its message and a hint follow | Follow the hint |
| `migration_alembic_config_invalid` | `alembic.ini` lacks a `version_locations` line | Add the printed lines |
| `migration_project_exists` | `init` found Alembic files | Keep them |
| `migration_database_not_file` | In-memory database | Use a SQLite file |
| `migration_reserved_table_name` | A table starts with `_stackemic_` | Rename it, write a revision |
| `migration_foreign_key_violation` | Broken foreign keys; nothing applied | Fix the data or revision |
| `migration_integrity_failed` | The check after commit failed | [Restore the backup](#restore-a-backup) |
| `migration_runtime_active` | The runtime did not stop (`details.runtime_code`) | `stackemic runtime status`, then `runtime stop` |
| `migration_runtime_lock_invalid` | The runtime lock is not valid | Fix the cause in the message |
| `migration_database_owned` | Another process uses the database (`details.owner`) | Stop it |
| `migration_upgrade_failed` | Unexpected error on a host with children | Read `details.receipt` |
| `migration_maintenance_active` | Another upgrade runs | Wait, or `--lock-timeout` |
| `migration_revision_unknown` | An old version table has an unknown revision | Deploy the release that wrote it, or restore |
| `migration_lock_timeout_invalid`, `migration_stop_timeout_invalid` | Out of range | Lock: 0 or more. Stop: above 0 |
| `migration_reset_refused` | `reset` on a `verify` application | Development only |
| `migration_internal_error` | Only the error type is shown. `ValueError` can mean the app does not load | `python -c "import app"` |
| `backup_source_missing` | No database to back up | Check `database=` |
| `backup_integrity_failed` | The new copy fails its check | Check the storage, run again |
| `backup_invalid` | A backup differs from its record | Use an older one |
| `schema_revisions_missing` | `verify` start with no revisions | `migrate init` if needed, then `alembic revision --autogenerate -m "initial schema"` |
| `schema_not_ready` | `verify` start: behind, old version tables, or unknown revisions | `stackemic migrate upgrade`; unknown: [see the cases](#move-copy-or-roll-back-a-database) |
| `schema_lock_failed` | A `bootstrap` start waited too long | Start again |
| `database_missing` | `verify` start with no database file | Check `database=`, or upgrade |
| `database_unavailable` | Readiness cannot reach the database | Check the path |
