# Migration revisions reference

An application schema change is an Alembic revision: a Python file in your project. You write and apply it with the standard `alembic` commands. This page is the contract for the project files and the revision files.

## Create the first revision

```python title="app.py"
from stackemic import BaseModel, Stack, Stackemic
from stackemic.databases import SQLite

class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str

app = Stackemic("users-api", stacks=[User], database=SQLite("dev.sqlite3"), mode="dev")
```

```bash
stackemic migrate init --app app:app
alembic upgrade heads          # the database must be at the heads
alembic revision --autogenerate -m "initial schema"
alembic upgrade heads
```

The output shows the project at `/srv/users-api`, without most Alembic log lines:

```text
Wrote /srv/users-api/alembic.ini
Wrote /srv/users-api/migrations/env.py
Wrote /srv/users-api/migrations/script.py.mako
Wrote /srv/users-api/migrations/versions
Next: alembic revision --autogenerate -m "initial schema"
Then: alembic upgrade heads
Generating /srv/users-api/migrations/versions/091a6a26bec6_initial_schema.py ...  done
INFO  [alembic.runtime.migration] Running upgrade  -> 091a6a26bec6, initial schema
```

On a new project, run `alembic upgrade heads` before the first `alembic revision`, although `init` prints the two in the other order. For the `stackemic migrate` commands and options, see [Schema Lifecycle](../09-operate/05-schema-lifecycle.md).

## Add a column

In `app.py`, add two lines to `User`:

```python
    email: str | None = None
    __indexes__ = [("email",)]
```

```bash
alembic revision --autogenerate -m "add email"
alembic upgrade heads
alembic check
```

```text
Generating /srv/users-api/migrations/versions/e4e974d9481f_add_email.py ...  done
INFO  [alembic.runtime.migration] Running upgrade 091a6a26bec6 -> e4e974d9481f, add email
No new upgrade operations detected.
```

## Read a revision file

Revision files are `<project_root>/migrations/versions/*.py`. This is the generated file, without its comments and imports:

```python title="migrations/versions/e4e974d9481f_add_email.py"
"""add email

Revision ID: e4e974d9481f
Revises: 091a6a26bec6
Create Date: 2026-12-23 16:32:11.403418

"""
revision: str = 'e4e974d9481f'
down_revision: Union[str, Sequence[str], None] = '091a6a26bec6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('email', sa.String(length=255), nullable=True))
        batch_op.create_index('ix_users_email', ['email'], unique=False)

def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_index('ix_users_email')
        batch_op.drop_column('email')
```

- `-m` sets the first line of the docstring.
- `revision` and `down_revision` link the chain. Do not change them after a database applied the file.
- Table changes use `batch_alter_table`, which SQLite needs. Write your own changes in this form too.
- A custom column type gets the `import` of its module in the file.
- `alembic revision -m "<message>"` writes an empty revision that you fill by hand.

Read each file, and commit it with the model change. In CI, run `alembic upgrade heads && alembic check` on a new database.

## Know the project files

The layout is on [Schema Lifecycle](../09-operate/05-schema-lifecycle.md). `migrate init` sets `prepend_sys_path` to the folder that holds the top package of `--app`: `%(here)s/..` when the project folder is `src/shop/`.

One table, `alembic_version`, records the heads of every history. `alembic.ini` lists where the revision files are, one location per line:

```ini title="alembic.ini (fragment)"
revision_environment = true
version_locations =
    %(here)s/migrations/versions
    stackemic.databases.migrations:framework
```

`revision_environment = true` runs `env.py` for each `alembic revision`. The last line holds the framework branches, and is required:



| Framework branch | Head |
| --- | --- |
| `durable_jobs` | `jobs_0002` |
| `node_network` | `mesh_0006` |
| `hotswap` | `hotswap_0001` |



`env.py` uses four helpers from `stackemic.migrations`:

```python title="migrations/env.py (fragment)"
app = load_application(config, "app:app")
target_metadata = stackemic_metadata(app)

with connect(config, app) as connection:
    context.configure(
        connection=connection, target_metadata=target_metadata, **stackemic_options(app)
    )
    with context.begin_transaction():
        context.run_migrations()
```

Offline mode (`--sql`) does not work.

## What the revision hook sets

`stackemic_options(app)` adds a hook to `alembic revision`:



| Situation | Result |
| --- | --- |
| No `--head`, one application head | The revision follows that head, in `migrations/versions/`. The framework heads do not interfere |
| No application revision yet | The first revision creates every application table, also when a development start built them |
| Two or more application heads | No file. The error names the `alembic merge` command |



## Stamp a database that a start built

A development start builds the tables before you have a revision. Then `alembic revision --autogenerate` still writes the complete first revision, and prints:

```text
This database already holds the application tables. After you commit this revision, record it once with: alembic stamp heads
```

Run `alembic stamp heads` once on that database. It records the heads and changes no table. See [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md).

## Merge two heads

Two revisions with the same parent give two heads. After `alembic upgrade heads`, the next `alembic revision` answers:

```text
FAILED: The application revisions end in 2 heads. Join them with: alembic merge -m "merge" e4e974d9481f fe51032e207a
```

Run that command. The merge revision has both heads as its parents:

```python
down_revision: Union[str, Sequence[str], None] = ('e4e974d9481f', 'fe51032e207a')
```

## Keep revisions in a merged application

A package sets `migrations=Path(__file__).parent / "migrations"` on its application, so that its revisions ship with it.



| Merged application | Its revisions | Its tables |
| --- | --- | --- |
| With `migrations=` | `<migrations>/versions/`, which `migrate init` lists in the project `alembic.ini` | Left out of the root history. Its heads are rows of the same `alembic_version` |
| Without `migrations=` | The root history | Part of the root history |



## What `alembic check` compares

It compares the models with the database at the heads, and fails when they differ. `--autogenerate` uses the same comparison.



| Compared | Ignored |
| --- | --- |
| Tables, columns, types, nullability, comments | Column order |
| Indexes, unique constraints, foreign keys | `CHECK` constraints, server defaults |



Tables whose names start with `_stackemic_` belong to Stackemic. They are never read or changed by autogenerate or `check`.

## Fix a failed command



| You see | Why | Do this |
| --- | --- | --- |
| `Target database is not up to date.` | The database is not at the heads | `alembic upgrade heads` |
| `table users already exists` | A start built the table before the first revision | `alembic stamp heads`, or `stackemic migrate reset --app <module>:<attribute> --yes` |
| `New upgrade operations detected` | The models have changes without a revision | Write a revision |
| `Can't locate revision identified by 'mesh_0006'` | `alembic.ini` lacks the framework location | Add `stackemic.databases.migrations:framework` |
| `The alembic command needs a file database` | The application database is in memory | Use a SQLite file |



`stackemic migrate` and an application start report an Alembic failure as `migration_alembic_failed`: the Alembic message, and at most one line that names the next command. All `migration_*` codes: [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md).

## Next steps

- Deploy: [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md).
- Start modes: [Schema Management Reference](11-schema-management.md).
