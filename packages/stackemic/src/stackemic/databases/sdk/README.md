# Database adapter SDK

Typed contracts shared by Stackemic runtime code and database implementations.

- `DatabaseAdapter` builds and closes the engine/session runtime and reports readiness,
  capabilities, and normalized errors.
- `DatabaseBuildResult` is the immutable runtime product consumed by boot and adapters.
- `SchemaAdapter` checks integrity with `check_integrity()`. Alembic revisions write every schema.
- Capability records describe constraint, index, and DDL behavior explicitly.

The SDK contains contracts only. SQLite implementation code belongs in
`stackemic.databases.sqlite` and `stackemic.databases.sqlite_schema`; core model/schema code must
not execute live database operations.

Stackemic calls `DatabaseAdapter.close()` after managed execution and request sessions stop at
ASGI lifespan shutdown. Implementations must release pooled connections and keep their built
runtime reusable for a later lifespan.

## Schema records (`schema.py`)

- `SchemaInspection` says why a database could not be inspected. It has `database_location` and
  `database_issue`. Its `is_current` property is `True` when no issue is set.
- `DatabaseInspectionIssue` reports a database that is missing or unavailable.
- `ForeignKeyViolation` and `IntegrityReport` report the result of `check_integrity()`.
