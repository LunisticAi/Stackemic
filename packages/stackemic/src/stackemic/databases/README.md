# Database adapters

`stackemic.databases` owns the framework boundary between Stackemic runtime code and a
database implementation. SQLite is the only supported database.

The SDK contracts are:

- `DatabaseAdapter`: builds and closes the engine/session runtime, reports capabilities and
  readiness, and classifies database errors.
- `DatabaseBuildResult`: the immutable runtime handle returned by `build(...)`.
- `SchemaAdapter`: checks the integrity of the database. Alembic revisions write every schema.
- `DatabaseCapabilities`: an explicit declaration of supported constraints, indexes, and
  DDL behavior.

Modules:

- `migrations/`: the Alembic integration and the only schema writer of a Stackemic database.
  - `environment/`: the packaged Alembic environment. It renders batch operations
    (`batch_alter_table`) so SQLite can alter tables.
  - `framework/`: Stackemic's own revisions, shipped in the wheel. The branches are
    `durable_jobs` (`jobs_0001`, `jobs_0002`), `node_network` (`mesh_0001`, `mesh_0002`, `mesh_0003`, `mesh_0004`, `mesh_0005`, and `mesh_0006`), and `hotswap`
    (`hotswap_0001`). They are one version location that is always listed in `version_locations`.
  - `components.py`: the version table name, the framework version location, and the autogenerate hooks.
  - `config.py`: `project_config`, the Alembic `Config` of the project.
  - `connection.py`: `migration_connection`, the one write-transaction recipe, and
    `database_engine`.
  - `operations.py`: `upgrade_database`, `prepare_database`, `build_from_models`,
    `model_differences`, and `create_revision`.
  - `status.py`: `migration_status`, which reads `alembic_version`.
  - `version_rows.py`: `move_version_rows`, which moves the version tables of earlier releases
    into `alembic_version` at the start of `upgrade_database`.
  - `errors.py`: `MigrationError`, with a stable `code`.
- `backups.py`: SQLite database backups. `create_backup` writes an online backup, runs an
  integrity check, computes a SHA-256 digest, writes a JSON sidecar, and sets private file modes.
  `verify_backup`, `list_backups`, `prune_backups`, `discard_backup`, and
  `default_backup_directory` manage the backups.
- `sqlite_schema.py`: `SQLiteSchemaAdapter`. It checks integrity and writes nothing.
- `sql_canonical.py`: `canonicalize_sql_predicate`, the predicate canonicalizer.

Runtime application code passes the adapter object directly:

```python
from stackemic import Stackemic
from stackemic.databases import SQLite

api = Stackemic("users", stacks=[User], database=SQLite("app.db"))
```

Framework and tooling code can build the typed runtime explicitly:

```python
runtime = SQLite("app.db").build()

assert runtime.db_url == "sqlite:///app.db"
assert runtime.backend_name == "sqlite"
assert runtime.capabilities.constraints.foreign_key is True
assert runtime.schema.check_integrity().ok
```

SQLite enables `PRAGMA foreign_keys=ON` on every connection. File-backed databases support
typed lock-wait and bounded-pool configuration:

```python
database = SQLite(
    "app.db",
    busy_timeout_seconds=300,
    pool_size=2,
    max_overflow=0,
    pool_timeout_seconds=300,
)
```

SQLite supports concurrent reads but serializes writes. The busy timeout applies to every new
physical connection, and exhausted SQLite `BUSY` or `LOCKED` waits are classified as
`database_busy`. `engine_options` remains available for advanced settings, but cannot duplicate
typed timeout or pool settings. Stackemic does not enable WAL, force a single connection, or add
an application-level write lock.

Runtime lifespan shutdown calls `database.close()` after managed execution stops. SQLite disposes
its connection pool, releases file handles, and keeps the same built runtime reusable when a later
lifespan starts.

Core model-graph code must remain database-neutral.

Alembic is the only schema writer. A file database gets its tables from the revision files of the
project: create them with `alembic revision --autogenerate`, apply them with `alembic upgrade heads`
(or `stackemic migrate upgrade` in production, or a bootstrap start in development). An in-memory
database applies the revisions, or the Alembic operations of its models when the project has no
revisions.
