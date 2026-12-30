---
name: stackemic-schema-lifecycle
description: Change Stackemic stored structure with the standard alembic commands (revision --autogenerate, upgrade heads, check, stamp), and upgrade production with stackemic migrate upgrade, which backs up the database and fences the runtime.
---

<!-- docsdoc:managed-skill -->

<!-- docsdoc:skill-dependencies {"references":["stackemic-production"],"skill":"stackemic-schema-lifecycle","version":1} -->

# Stackemic Schema Lifecycle

## Overview

Use this skill when a database that holds records must gain or change tables, columns, types, or indexes while the records stay valid. Write a revision with `alembic revision --autogenerate`, check it in CI with `alembic check`, and apply it in production with `stackemic migrate upgrade`. Upgrade writes the schema. Startup only verifies it.

## Workflow

1. Change the models and run `alembic revision --autogenerate -m "<change>"` in the project directory. Read the file and commit it with the model change.
2. In CI, run `alembic upgrade heads && alembic check` on a new database. Do not merge while `alembic check` fails.
3. Stop every server process that you run yourself on the target database. Run `stackemic migrate upgrade --app A`. It stops a running application runtime itself, and prints `Running: alembic upgrade heads`.
4. Start the application in verify mode. With health routes on, confirm that `/_stackemic/ready` returns HTTP 200.

## Checks

Confirm these facts:

- `alembic upgrade heads && alembic check` passes in CI on a new database.
- No model uses a table name that starts with `_stackemic_` (`migration_reserved_table_name`).
- Production startup never runs DDL. Only `stackemic migrate upgrade` writes the schema.

## Examples

```bash
stackemic migrate upgrade --app users.app:app --lock-timeout 30
stackemic migrate upgrade --app users.app:app --stop-timeout 60 --backup-directory /var/backups/users
stackemic migrate upgrade --app users.app:app --json
alembic current
alembic heads
alembic check
```

## Body

Keep schema changes separate from endpoint ownership. Use [Production](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/09-operate/03-production.md) for readiness and deployment startup. Use [stackemic-production](../stackemic-production/SKILL.md) for operational evidence. 

Schema commands are these only: `alembic revision --autogenerate`, `alembic upgrade heads`, `alembic check`, `alembic stamp`, `alembic current`, `alembic heads`, `alembic history`, `alembic merge`, and `stackemic migrate upgrade` (production), `stackemic migrate reset --yes` (development only), and `stackemic migrate init`. Run no other `stackemic migrate` subcommand. Use `alembic check` for the model check and `alembic stamp heads` for the first revision of a development database. A destructive reset is explicit operator work, limited to development. It is never an implicit fallback of startup.
