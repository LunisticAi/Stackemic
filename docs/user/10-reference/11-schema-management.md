# Schema management reference

`SchemaManagementConfig.mode` sets what an application start does to the database: upgrade it, or only check it. For the procedure, see [Schema Lifecycle](../09-operate/05-schema-lifecycle.md).

## Check the schema at start

```python title="app.py"
from pathlib import Path

from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.databases import SQLite

class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str

app = Stackemic(
    "users-api",
    stacks=[User],
    database=SQLite("users.db"),
    project_root=Path(__file__).resolve().parent,
    schema_management=SchemaManagementConfig(mode="verify"),
)
```

```python title="start.py"
from stackemic import SchemaValidationError
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

try:
    with LifespanTestClient(app.app):
        print(app.runtime_state.status)
except SchemaValidationError as error:
    print("refused:", error.code)
```

Run in the project folder. Only the output of `start.py` is shown.

```bash
python start.py                                      # no revision yet
stackemic migrate init --app app:app
alembic upgrade heads
alembic revision --autogenerate -m "initial schema"
python start.py                                      # revision not applied
alembic upgrade heads
python start.py
```

```text
refused: schema_revisions_missing
refused: schema_not_ready
ready
```

## Choose a mode

`SchemaManagementConfig` has one field. `Stackemic(mode=...)` is a different setting: it selects the runtime profile.



| Field | Values | Default |
| --- | --- | --- |
| `mode` | `"bootstrap"`, `"verify"` | `"verify"` |

| You pass to `Stackemic(...)` | Schema mode |
| --- | --- |
| No `schema_management`, and the runtime mode is `dev` | `bootstrap` |
| No `schema_management`, any other case | `verify` |
| `SchemaManagementConfig(mode="bootstrap")` or `{"mode": "bootstrap"}` | `bootstrap`; refused when the runtime mode is `prod` |



A mapping takes only the key `mode`: another key raises `TypeError`, and another value raises `ValueError`.

The runtime mode is `prod` unless you pass `mode="dev"` or set `STACKEMIC_MODE`, `STACKEMIC_ENV`, `APP_ENV`, or `ENV` to `dev`. Under `CI`, `GITHUB_ACTIONS`, or pytest, these variables are ignored. So tests that create tables need `mode="dev"` or an explicit `bootstrap`.



| At start | `bootstrap` | `verify` |
| --- | --- | --- |
| Runs `alembic upgrade heads` | Yes | No |
| Creates a missing database file and its folder | Yes | No |
| Creates or changes tables | Yes | No |
| Compares `alembic_version` with the heads of the revision files | No | Yes |
| Compares the models with the database | Yes, and only warns | No. CI runs `alembic check` |



An in-memory database is prepared at each start, in both modes.

## Develop before you write a revision

In `app.py`, add `email: str | None = None` to `User`, and replace the `schema_management` argument:

```python
    mode="dev",  # schema mode: bootstrap
```

`python start.py` starts, and warns that no revision has the new field:

```text
The models differ from the revisions (1 changes). Write a revision: alembic revision --autogenerate -m "<change>"
ready
```

- With no revision file, the start builds the tables, columns, and indexes from the models. It records no application revision.
- The framework branches `durable_jobs`, `node_network`, and `hotswap` upgrade to head, also when you do not use them.

## Set `project_root` for a file database

In `verify` mode, a SQLite file needs `project_root`: an absolute, existing folder, without symlinks. It is the folder of `alembic.ini`. Without it, `Stackemic(...)` raises:

```text
ValueError: File-backed schema verification requires an explicit absolute existing project_root.
```

## Catch a refused start

A refused start raises `SchemaValidationError`, a `RuntimeError` with two attributes:



| Attribute | Value |
| --- | --- |
| `code` | A schema code below, or a `migration_*` code when an Alembic step fails |
| `inspection` | `SchemaInspection`: `database_location` and `database_issue` (`code`, `location`, `details`). Both are `None` unless the database file is missing |

| Code | Where you see it | Meaning |
| --- | --- | --- |
| `schema_revisions_missing` | `verify` start | A revision history has no revision file |
| `database_missing` | `verify` start | The database file does not exist |
| `schema_not_ready` | `verify` start; readiness | `alembic_version` differs from the heads, or still has old version tables |
| `database_unavailable` | Readiness | The revision rows cannot be read, for example in a preserve child |
| `schema_lock_failed` | `bootstrap` start | The schema lock stays busy. A plain `RuntimeError` with this text, without `.code` |



Readiness (`/_stackemic/ready`) answers HTTP 503 for a failed check. If the session probe on the host database fails first, the code is `session_probe_failed`.

For an installed wheel, the `schema_not_ready` message names no folder: run its command with the Python environment of that application.

## Read the attestation

The attestation is a report of the schema state. An installed application runtime gives it as `schema_attestation` at `/_stackemic/runtime/ready`. After the first example:

```json
{
  "configured": true,
  "database_identity": "4c8929b16d0c1eef5510c0cfaf17c09c24f82070b11fe4f9d9cbfcd7bd43b3e8",
  "revisions": ["9c60f99179b7", "hotswap_0001", "jobs_0001", "mesh_0005"],
  "verified": true
}
```



| Key | Value |
| --- | --- |
| `configured` | Each revision history has revision files |
| `database_identity` | Opaque identity of the database file; `null` in memory |
| `revisions` | Sorted rows of `alembic_version` that the revision files contain: application, merged applications with `migrations=`, and framework |
| `verified` | The rows equal the heads; `false` when the file is missing |
| `applications` | Only with preserve children: one entry per application |



In `bootstrap` mode, and in memory, `revisions` is `[]` and `verified` is `true`: the start itself brings the database to head.

## Preserve children

Each application in `preserve` mode has its own database, `SchemaManagementConfig`, and `alembic_version` table. `verified` is `true` only when the host and every child are at their heads.



| Child database | Child in `verify` | Child in `bootstrap` |
| --- | --- | --- |
| Upgraded by | `stackemic migrate upgrade` of the host | The start of the child |
| Host starts while it is behind | `schema_not_ready` | The database is upgraded |



## Plugin tables and data rows



| What | At start |
| --- | --- |
| Plugin tables: `PluginContribution(tables=(PluginTable(table),))` | Treated like model tables: they need a revision before a `verify` start |
| `Idempotency()`, the one bundled plugin with a table | Adds `stackemic_request_idempotency` when an endpoint declares `idempotency` |
| Node state and hotswap rows | Written in both modes: data, not schema |



## Next steps

- Upgrade production: [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md).
- Revision files: [Migration Revisions Reference](12-migration-revisions.md).
