# `stackemic.databases.migrations`

Alembic integration for Stackemic SQLite databases, run in-process. The project is a standard
Alembic project; this package adds only a thin ergonomic layer.

## Modules
- `components.py`
  - `VERSION_TABLE` (`alembic_version`), `FRAMEWORK_VERSION_LOCATION`, the reserved table prefix
  - the autogenerate hooks: `include_application_object`, `include_object_excluding`, `render_item`
- `target.py`
  - `MigrationTarget`: one revision history, its SQLite database, and its tables
  - `application_metadata`: the application's model metadata
- `config.py`
  - `project_config`: the Alembic `Config` of a project, from its `alembic.ini` or in code
  - `required_version_locations`: the project, merged, and framework version locations
- `connection.py`
  - `migration_connection`: the one write-transaction recipe
  - `database_engine`: the SQLite engine used by migrations
- `operations.py`
  - `upgrade_database` (`alembic upgrade heads`), `prepare_database` (the development start),
    `build_from_models`, `model_differences`, `create_revision`, `alembic_failure`
- `status.py`
  - `migration_status`: read-only comparison of `alembic_version` with the revision scripts
  - `script_revisions`: every revision of the scripts and their heads
- `version_rows.py`
  - `move_version_rows`: `upgrade_database` calls it first, in its transaction. It copies the rows
    of the version tables of earlier releases (`_stackemic_framework_version`,
    `_stackemic_version_<name>`) into `alembic_version`, drops those tables and
    `_stackemic_model_schema`, and returns the SQL that it ran. A row that no script contains
    stops it with `migration_revision_unknown`; the retired `core_0001` row is dropped.
  - `old_version_tables`: the old tables of a database; a `verify` start names them
- `errors.py`
  - `MigrationError`, with a stable `code`
- `env_support.py`
  - the env.py helpers of one migration target: `target_options` (the keyword arguments of
    `context.configure`), `target_connection`, and the `process_revision_directives` hook
    `revision_directives` (rule R4)
  - `project_config` passes the target in `config.attributes["stackemic_migration_target"]`, so
    the packaged `env.py` imports nothing above this layer
- `environment/`
  - the packaged Alembic environment and revision template (see its README)
- `framework/`
  - Stackemic's own revisions, shipped in the wheel (see its README)

## Rules (frozen)
- R1. State lives only in `alembic_version` and in revision files. No other `_stackemic_*` table
  records schema state. `version_rows.py` only removes the tables of earlier releases.
- R2. Each Stackemic convenience equals one standard Alembic command and prints it. Example:
  `stackemic migrate upgrade` prints `Running: alembic upgrade heads`.
- R3. Without the `stackemic` command on the PATH, the project still works with `alembic` alone:
  `alembic upgrade heads`, `alembic revision --autogenerate`, `alembic check`.
- R4. The only behavior that Stackemic adds to an Alembic command is the
  `process_revision_directives` hook from `stackemic_options(app)` (`env_support.revision_directives`). It sets only documented hook
  fields:
  1. When the user gave no `--head`, it sets `head` to the one head whose file is in the project
     `migrations/versions/`, and `version_path` to that directory. So `alembic revision` works
     although the framework branches are other heads. `alembic.ini` sets
     `revision_environment = true`, so the hook also runs for `alembic revision` without
     `--autogenerate`.
  2. When the project has no application revision yet, it sets `head = "base"` and
     `version_path`, and replaces `upgrade_ops` and `downgrade_ops` with the operations that
     create every application table from an empty schema. So the first revision is complete even
     when a development start already built the tables.
  3. When the project versions directory has two or more heads, it raises `CommandError` with the
     command `alembic merge -m "merge" <head1> <head2>`.
- R5. An error is Alembic's own message plus at most one hint line that names the next command
  (`operations.py::alembic_failure`).

`packages/stackemic/tests/integration/test_alembic_native_project.py` guards R1-R3. A change that
needs a new `_stackemic_*` state table, a new startup refusal, or a Stackemic command in place of an
`alembic` command breaks this design. Write it as an Alembic hook or as a printed `alembic`
command.

## Design rule
Stackemic opens the connection and the transaction. The Alembic environment uses that
connection and never opens or commits one.
