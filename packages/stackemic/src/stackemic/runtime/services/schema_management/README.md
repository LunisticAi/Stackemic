# `stackemic.runtime.services.schema_management`

Startup schema policy. At startup, the application either bootstraps its database (development)
or verifies it (production). This package never runs a production migration. The command
`stackemic migrate upgrade` does that work.

## Modules

- `config.py`: `SchemaManagementConfig(mode=...)`. The only option is `mode`, with the values
  `bootstrap` and `verify`. The development default is `bootstrap`. The production default is
  `verify`, and production rejects `bootstrap`. The mapping form `schema_management={"mode": ...}`
  accepts only `mode`.
- `policy.py`: `enforce_schema_management_policy` applies the mode.
  - `bootstrap` (and every in-memory database) runs `alembic upgrade heads` in-process. A history
    without revisions gets its missing tables, columns, and indexes built from the models by additive
    Alembic operations, and no record is kept. When the models differ from the revisions, the start
    logs one warning (logger `stackemic.schema`) that names `alembic revision --autogenerate -m
    "<change>"`. A bootstrap that cannot get the schema lock fails with `schema_lock_failed`.
  - `verify` only reads. It fails with `database_missing` when the database file is absent. It fails
    with `schema_revisions_missing` when a history has no revisions. It fails with `schema_not_ready`
    unless the rows of `alembic_version` equal the heads of the revision files.
  - A `MigrationError` becomes a `SchemaValidationError` with the same code.
- `target.py`: `migration_target(instance)` builds the migration target of the application.
  `collect_application_tables(instance)` returns the models and plugin tables of the application.
  `sqlite_database_path(instance)` returns the database file, or `None` for another database.
- `attestation.py`: `build_schema_attestation(instance)` builds the readiness attestation. It
  does not open a missing database file, and it reads an existing file through its own `mode=rw`
  connection, not through the engine of the application. See `runtime/application_service/README.md`.
- `errors.py`: `SchemaValidationError` carries `code` and `inspection`. `migration_not_current`
  builds the `schema_not_ready` error. `render_schema_runtime_error` builds the startup message.
- `messages.py`: the remediation commands. The upgrade remediation names the project root as the
  directory to run from. When the project root is in the installed packages of the Python
  environment (`sysconfig` `purelib` or `platlib`), it names that environment instead.
  - `stackemic migrate upgrade --app <module>:<attribute>` (runs `alembic upgrade heads`)
  - `alembic upgrade heads`
  - `alembic revision --autogenerate -m "initial schema"` and `stackemic migrate init --app
    <module>:<attribute>` (in the `schema_revisions_missing` refusal)
- `environment.py`: `stackemic_metadata`, `stackemic_options`, and `connect` for the
  application of a project `env.py`. They find its migration target and call
  `stackemic.databases.migrations.env_support`. `stackemic.migrations` re-exports them and adds
  `load_application`, which imports the application through the tooling loader.
- `project_files.py`: `write_project_files` writes `alembic.ini`, `migrations/env.py`,
  `migrations/script.py.mako`, and `migrations/versions/`.
- `constants.py`, `context.py`, `locking.py`, and `log_rendering.py` hold the stable codes, the
  schema context, the bootstrap lock, and the colorized startup log card.

## Codes

- `schema_not_ready`: the rows of `alembic_version` are not the heads of the revision files.
  Readiness (`/_stackemic/ready`) reports the same code with HTTP 503 when they no longer match.
- `database_missing`: verify mode found no database file.
- `schema_revisions_missing`: a verify start finds a history with no revisions. Nothing is written.
  The message names `alembic revision --autogenerate`.
- `schema_lock_failed`: bootstrap could not take the schema lock.
- `migration_alembic_failed`: Alembic refused. The message is Alembic's own, plus at most one hint line.
- `migration_alembic_config_invalid`: `alembic.ini` lacks a required `version_locations` line.

## Does not own

- Production upgrades, backups, and receipts: `stackemic.tooling.migrations`.
- The Alembic environment, revisions, and version tables: `stackemic.databases.migrations`.
- Schema writes: `stackemic.databases.migrations`.
