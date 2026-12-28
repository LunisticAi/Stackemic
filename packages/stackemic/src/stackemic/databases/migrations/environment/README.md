# `stackemic.databases.migrations.environment`

The packaged Alembic environment of a project that has no `migrations/env.py` of its own. It does
what the `env.py` template of `stackemic migrate init` does, with the migration target and the
connection that Stackemic passes.

## Files
- `env.py`
  - reads the migration target from `config.attributes["stackemic_migration_target"]`
  - runs migrations on the connection that Stackemic passes in (`../connection.py`)
  - passes `target_options(target)` (`../env_support.py`), which renders batch operations
    (`render_as_batch=True`)
  - imports nothing above the database layer, so the database layer stays below the runtime
- `script.py.mako`
  - the template for new revision files
