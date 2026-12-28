# Build your first application: the task tracker

You build a `Task` application: create, list, and complete tasks over HTTP. The
same file also gives you a terminal command and MCP tools. The saved rows
survive a restart.

This is chapter 1 of an eight-chapter tutorial. All chapters use one project
(`tracker`) and one SQLite database (`tracker.db`). Keep your rows: only chapter
4 starts the data again, and it says so first.

```text
                     ┌──▶ HTTP  GET, POST /api/tasks
┌──────────────┐     │          POST /api/tasks/complete
│ Task         │     │
│  post        │─────┼──▶ CLI   tracker task get | post | complete
│  get         │     │
│  complete    │     └──▶ MCP   task_get, task_post, task_complete
└──────┬───────┘
       ▼
   tracker.db
```

One class with three operations is published on three surfaces over one database.

## Create the project

Complete [Install Stackemic](../01-start/01-install.md). Then create the project:

```bash
uvx --from stackemic stackemic init tracker \
  --adapter starlette \
  --adapters cli fastmcp \
  --package-manager uv \
  --yes
cd tracker
```

```text
tracker/
├── app.py          you replace this file now
├── cli.py          terminal export, chapter 2
├── mcp.py          MCP export, chapter 3
├── access.py       permissions of the generated app (not used here)
├── alembic.ini     schema revisions
├── migrations/
└── pyproject.toml  scripts: tracker-serve, tracker, tracker-mcp
```

The three scripts share one **persistent runtime**, a background process that
runs your application until you stop it. Do not add a second Starlette
application or database object.

## The complete application

Replace the whole content of `app.py` with this file:

```python title="app.py"
from __future__ import annotations

from stackemic import BaseModel, POST, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.errors import NotFoundError
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column

class Task(Stack(BaseModel)):
    """Manage saved tracker tasks.

    Owns task records and operations in this application.
    """

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(
        String(200), nullable=False, doc="Short title identifying the task."
    )
    done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    def post(self, title) -> Task:
        """Create one tracker task."""
        row = Task(title=title)
        Session.add(row)
        Session.commit()
        return row

    def get(self, done: bool | None = None) -> list[Task]:
        """List tasks, optionally filtered by completion state.

        Args:
            done: Filter tasks by completion state.
                Omit to include every task.
        """
        query = Session.query(Task).order_by(Task.id)
        if done is not None:
            query = query.filter(Task.done == done)
        return query.all()

    @POST
    def complete(self, id) -> Task:
        """Mark one task as complete."""
        row = Session.get(Task, id)
        if row is None:
            raise NotFoundError(f"task {id} does not exist")
        row.done = True
        Session.commit()
        return row

api = Stackemic(
    "tracker",
    stacks=[Task],
    database=SQLite("tracker.db"),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    adapters=[StarletteAdapter(), FastMCPAdapter(), TyperAdapter()],
    policy_defaults={"auth": {"enabled": False, "required": False}},
)

app = api.app
```

`policy_defaults` turns authentication off, so the first requests stay simple.

## Run and verify

Start the app from `tracker`:

```bash
uv run tracker-serve
```

Keep that terminal open. In a second terminal, create a task:

```bash
curl --fail --json '{"title":"Buy oat milk"}' http://127.0.0.1:8000/api/tasks
```

```json
{"id":1,"title":"Buy oat milk","done":false,"created_at":"2026-12-23T15:10:27.396971","updated_at":"2026-12-23T15:10:27.396979"}
```

The status is `201`. Your timestamps differ; Stackemic adds `created_at` and
`updated_at`. List the tasks:

```bash
curl --fail http://127.0.0.1:8000/api/tasks
```

```json
[{"id":1,"title":"Buy oat milk","done":false,"created_at":"2026-12-23T15:10:27.396971","updated_at":"2026-12-23T15:10:27.396979"}]
```

Complete the task:

```bash
curl --fail --json '{"id":1}' http://127.0.0.1:8000/api/tasks/complete
```

```json
{"id":1,"title":"Buy oat milk","done":true,"created_at":"2026-12-23T15:10:27.396971","updated_at":"2026-12-23T15:10:27.590827"}
```

Now list only the open tasks. The only task is complete, so the list is empty:

```bash
curl --fail "http://127.0.0.1:8000/api/tasks?done=false"
```

```json
[]
```

Complete a task that does not exist:

```bash
curl --json '{"id":99}' http://127.0.0.1:8000/api/tasks/complete
```

```json
{"detail":{"code":"not_found","message":"task 99 does not exist","http_method":"POST","route":"/api/tasks/complete","method":"complete"}}
```

The status is `404`. `complete` raises `NotFoundError` before it writes anything.

## The rows survive a restart

Stop the listener with `Ctrl+C`. Stop the persistent runtime, then start again:

```bash
uv run stackemic runtime stop tracker
uv run tracker-serve
```

In the second terminal, `curl --fail http://127.0.0.1:8000/api/tasks` returns the
same task, still complete. The rows are in `tracker.db`, not in server memory.

## Anatomy of this stack

`Task(Stack(BaseModel))` is one class that holds both the saved fields and the
operations. `Stackemic(..., stacks=[Task])` registers it with the database and
the adapters. `app = api.app` is the ASGI application.



| You write | Stackemic uses it as |
| --- | --- |
| `__tablename__ = "tasks"` with `prefix="/api"` | The path `/api/tasks` |
| Method `post` or `get` | `POST` or `GET` on that path |
| `@POST` on `complete` | `POST /api/tasks/complete`; the method name is the route segment |
| `done: bool \| None = None` | An optional query parameter; omit it to list all tasks |
| `id` as an `Integer` primary key | Short IDs; the `BaseModel` default is a UUID string |
| `doc=` on `title` | Help for `title` in CLI, MCP, and OpenAPI; the column does not change |
| Method docstring | The description of that endpoint |
| `Args:` block in `get` | Help for `done`, removed from the description |



The `Task` docstring is class-level documentation: a CLI group that holds only
`Task` commands and its help inherits the class summary and body, and MCP server
`instructions` default to it. Overrides are in
[Endpoint projections](../10-reference/13-endpoint-projections.md).

### One request, one transaction

```text
request ──▶ bind Session ──▶ your method ──┬─ returns ──▶ commit, reply
                                           └─ raises  ──▶ roll back
```

Each request has its own database work, and an error discards the staged writes.

- `Session` is imported from `stackemic` and always means the current request.
- `Session.add` stages a row. `Session.commit()` marks the work for commit.
- `self` is the request context, not a saved row. Chapter 6 uses it.
- Stackemic owns serialization and the transaction. You own the fields and rules.

The full rules are in [Endpoints](../04-basics/02-endpoints.md) and
[Session and Database](../04-basics/03-session-and-database.md).

### What the constructor sets



| Argument | Effect here |
| --- | --- |
| `"tracker"` | The `project_key`. Later chapters, clients, and caches use it. |
| `database=SQLite("tracker.db")` | The one database of the application |
| `prefix="/api"` | The start of every route |
| `mode="dev"` | Permits the local schema bootstrap |
| `schema_management={"mode": "bootstrap"}` | Builds tables from the models, or applies the revisions when the project has them |
| `adapters=[...]` | Publishes HTTP, MCP, and CLI from this one runtime |
| `policy_defaults` | Turns authentication off |



All arguments are in [Stackemic Constructor](../10-reference/01-stackemic-constructor.md).

## Create the first revision

A revision is a file that records a schema change. Development does not need one.
A production (`verify`) start fails without one, with `schema_revisions_missing`.

```bash
uv run alembic revision --autogenerate -m "initial schema"
uv run alembic stamp heads
```

- `revision` writes one file in `migrations/versions/` that creates the `tasks`
  table. Read it, and commit it with `app.py`.
- `stamp heads` records the revision in the database that your first run built.
- With no database yet, run `uv run alembic upgrade heads` before `revision`.
- After a later model change, write a new revision.

## If it fails



| You see | Why | Do this |
| --- | --- | --- |
| `uv run` cannot import `stackemic` | Dependencies are not installed | Run `uv sync` in `tracker`, then repeat the import check of the installation page |
| `curl` reports connection refused | The server does not run, or the port is wrong | Keep `tracker-serve` open and use port 8000 |
| `404` on each request | The URL or the application entry is wrong | Use `/api/tasks`; keep the `tracker` entry under `stackemic.apps` in `pyproject.toml` |
| `422` with `missing_required_parameters` | A required value is missing, such as `title` | Send the field |
| `404` with `not_found` from `complete` | No task has that `id` | Send the `id` of a task from the list |
| Startup reports a schema conflict | `tracker.db` is from an older experiment | Delete it only if you can lose the data; else read [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md) |



## Next step

Continue with [Build the tracker frontend](02-frontend.md) to call these operations
from a browser. Chapter 2, [Design operator and audit CLIs](03-cli.md), adds a terminal
interface over the same rows.
