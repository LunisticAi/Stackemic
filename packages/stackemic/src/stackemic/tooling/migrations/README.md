# `stackemic.tooling.migrations`

Operator flows for the Alembic migration integration. The Alembic environment, the revision
files, the comparison, and the version tables live in `stackemic.databases.migrations`. This
package runs the production steps around them.

## Modules

- `upgrade.py`
  - `upgrade_application_database(instance)` runs `alembic upgrade heads` on the database of one
    application. It holds the maintenance lease and the runtime fence, backs up an existing
    non-empty database, runs every pending revision in one transaction, runs
    `PRAGMA integrity_check` after the commit, and returns the upgrade receipt. A project without
    application revisions gets only the framework tables.
  - `reset_development_database(instance)` deletes the development database and its `-wal`,
    `-shm`, and `-journal` files, then runs the development start operation. It refuses an
    application that starts in verify mode with `migration_reset_refused`.
  - `upgrade_candidate_application(instance, timeout_seconds=...)` stops the running runtime,
    upgrades the database, starts the candidate application, and compares its readiness
    attestation with the upgrade receipt. It raises `CandidateApplicationUpgradeError` on failure.
- `runtime_fence.py`
  - `application_runtime_fence(application)` holds the service lock of the application for the
    length of a migration. It refuses with `migration_runtime_active` while the application
    runtime runs.

## CLI surface

The `stackemic migrate` command calls these modules. The command is documented in
`tooling/commands/README.md`.

```text
stackemic migrate init    --app module:attribute
stackemic migrate upgrade --app module:attribute [--lock-timeout SECONDS] [--backup-directory PATH] [--json]
stackemic migrate reset   --app module:attribute [--lock-timeout SECONDS] --yes [--json]
```

- `--app` defaults to `app:app` (`init` requires it).
- The target database always comes from the application's own `database=` configuration.
  No command takes a database path, a project key, or an application name.
- Each command prints the standard Alembic command that it runs (`Running: alembic upgrade heads`)
  and text lines. `--json` prints the receipt as one JSON object. Success exits with `0`.
- A failure prints `error[<code>]: <message>` on standard error and exits with `2`. With
  `--json`, a failure object with the keys `operation`, `outcome` (`failed`), `code`, `message`,
  and `details` is printed on standard output.
- Revisions, checks, and stamps use the standard `alembic` command from the project directory.

## Layering

- `stackemic.databases.migrations` is the only schema writer. Every migration write goes through
  `migration_connection`.
- `stackemic.databases.backups` creates, verifies, and prunes the backups that `upgrade` takes.
- `stackemic.runtime.services.schema_management` reads `alembic_version` at startup. It
  never writes it in verify mode.
- This package adds the lease, the fence, the receipts, and the candidate upgrade around the
  database layer.

## Usage

```python
from stackemic.tooling.migrations import upgrade_application_database

receipt = upgrade_application_database(instance)
print(receipt["outcome"])  # "applied" or "noop"
```
