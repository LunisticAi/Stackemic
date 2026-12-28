# Group tasks into projects

Add a `Project` model and one operation that creates a project and its first task in one transaction.
Use this shape when two records are peers, each with its own table and identity.

```text
┌──────────────┐  ┌──────────────┐
│ Task         │  │ Project      │
│ table tasks  │  │ table        │
│ /api/tasks   │  │ projects     │
└──────┬───────┘  └──────┬───────┘
       └────────┬────────┘
                ▼
  Tracker(Stack(Task, Project))
  POST /api/board/with_project
  find or create project ─▶ add task ─▶ one commit
```

## Know the schema change first

Each task gets a required `project_id` column. SQLite cannot add such a column to a table that holds
rows, so this chapter deletes `tracker.db` and seeds it again.

That is safe only because the tutorial data is disposable. For real data, follow
[Migrations and Recovery](../09-operate/04-migrations-and-recovery.md) instead.

Stop the listener (`Ctrl+C`), then stop the persistent runtime:

```bash
uv run stackemic runtime stop tracker
```

## Replace the application

Replace the whole content of `app.py` with this file:

```python title="app.py"
from __future__ import annotations

from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.errors import NotFoundError, ValidationError
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column

class Task(BaseModel):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(
        String(200), nullable=False, doc="Short title identifying the task."
    )
    done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    project_id: Mapped[int] = mapped_column(Integer, nullable=False)

    def post(self, project_id, title) -> Task:
        """Create one tracker task."""
        row = Task(project_id=project_id, title=title)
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

    @GET("{id}")
    def read(self, id) -> Task:
        """Return one task by id."""
        return Session.get(Task, id)

    @POST
    def complete(self, id) -> Task:
        """Mark one task as complete."""
        row = Session.get(Task, id)
        if row is None:
            raise NotFoundError(f"task {id} does not exist")
        row.done = True
        Session.commit()
        return row

class Project(BaseModel):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)

class Tracker(Stack(Task, Project)):
    """Coordinate tracker projects and tasks.

    Owns shared workflows across the tracker models.
    """

    __route__ = "board"

    @POST("with_project")
    def create_with_project(self, project_name, title):
        """Create a project and its first task.

        Args:
            project_name (str): Name of the project that will own the task.
        """
        if not title.strip():
            raise ValidationError(
                "title cannot be empty",
                details={"field": "title"},
            )
        project = Session.query(Project).filter(Project.name == project_name).first()
        if project is None:
            project = Project(name=project_name)
            Session.add(project)
            Session.flush()
        task = Task(project_id=project.id, title=title)
        Session.add(task)
        Session.commit()
        return {"project": project.name, "task": task}

api = Stackemic(
    "tracker",
    stacks=[Tracker],
    database=SQLite("tracker.db"),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    adapters=[
        StarletteAdapter(),
        FastMCPAdapter(),
        TyperAdapter(),
    ],
    policy_defaults={"auth": {"enabled": False, "required": False}},
)

app = api.app
```



| Part | What it does |
| --- | --- |
| `Task` | A plain model with `project_id`. Its endpoints keep the `/api/tasks` routes |
| `Project` | A second model with a table and no endpoints |
| `Stack(Task, Project)` | Joins both. The first model is the primary: its fields win argument inference |
| `__route__ = "board"` | Route base of the endpoints of `Tracker` |
| `Tracker` docstring | Describes the whole stack in client catalogs and CLI group help |
| `Session.flush()` | Sends the project `INSERT` early, so `project.id` exists. Still one commit |
| `Args:` entry | Help for `project_name` on CLI, MCP, and HTTP. `title` takes its field's `doc=` |
| `(str)` in `Args:` | A label for readers. It sets no type |
| `ValidationError` | HTTP `422`, `validation_failed`, and everything staged rolls back |
| `NotFoundError` | HTTP `404` when `complete` gets an unknown id |



A second call with the same project name reuses the project row.

## Move external membership to the hybrid

`Tracker` owns the routes, so `cli.py` and `mcp.py` select `"Tracker.*"`. The overrides still name the
`Task` methods.

Replace `cli.py` with this checkpoint:

```python title="cli.py"
from app import api

cli = api.typer.application(
    endpoints=[
        "Tracker.*",
        {
            "Task.post": {
                "name": "task.add",
                "arguments": {"title": {"flags": ["--title", "-t"]}},
            },
        },
        {
            "Task.get": {
                "name": "task.open",
                "summary": "List open tasks.",
                "arguments": {"done": {"hidden": True, "default": False}},
            },
        },
        {
            "Task.complete": {
                "name": "task.finish",
                "arguments": {"id": {"positional": True}},
            },
        },
    ],
    access="public",
    no_args_is_help=True,
)

audit = api.typer.application(
    "audit",
    endpoints=[
        {
            "Task.get": {
                "name": "task.all",
                "summary": "Return every task as JSON.",
                "output": "json",
                "arguments": {"done": {"hidden": True, "default": None}},
            },
        },
    ],
    access="public",
    no_args_is_help=True,
    groups={"task": {"help": "Inspect tracker data."}},
)
```

Replace `mcp.py` with the matching checkpoint:

```python title="mcp.py"
from app import api

support = api.fastmcp.server(
    "support",
    endpoints=[
        "Tracker.*",
        {"Task.complete": {"enabled": False}},
    ],
    transports=("in-process", "streamable-http", "stdio"),
)

@support.prompt(
    name="review-task",
    description="Guide an agent through reviewing one task.",
)
def review_task(task_id: int) -> str:
    return (
        f"Call task_read with id {task_id}. Summarize the task, "
        "then ask whether it should be completed."
    )

admin = api.fastmcp.server(
    "admin",
    endpoints=["Task.complete"],
    access="required",
    transports=("in-process", "streamable-http", "stdio"),
)
```

The new operation gets one name on each surface:



| Surface | Name | Comes from |
| --- | --- | --- |
| HTTP | `POST /api/board/with_project` | `@POST("with_project")` and `__route__` |
| CLI | `tracker --application tracker tracker create-with-project` | CLI application, stack group, method |
| MCP | `tracker_create_with_project` | Stack and method |



The `support` server lists `task_get`, `task_post`, `task_read`, `tracker_create_with_project`, and the
`review-task` prompt. `admin` lists only `task_complete`, and the `audit` CLI application only `task all`.

## Reset, restart, reseed

With the three files saved, write a revision while `tracker.db` still exists:

```bash
uv run alembic revision --autogenerate -m "add projects"
```

The output names both changes. Read the new file in `migrations/versions/` and commit it.

```text
INFO  [alembic.autogenerate.compare.tables] Detected added table 'projects'
INFO  [alembic.autogenerate.compare.tables] Detected added column 'tasks.project_id'
```

Delete the database and start the listener. The start applies the revisions, and ids begin at 1:

```bash
rm tracker.db
uv run tracker-serve
```

In a second terminal, seed the data through the CLI:

```bash
uv run tracker --application tracker tracker create-with-project \
  --project-name Errands \
  --title "Buy oat milk"
uv run tracker --application tracker task add --project-id 1 -t "Book dentist"
uv run tracker --application tracker task finish 2
```

The first command prints:

```json
{
  "project": "Errands",
  "task": {
    "id": 1,
    "title": "Buy oat milk",
    "done": false,
    "project_id": 1,
    "created_at": "2026-12-23T15:15:31.721119",
    "updated_at": "2026-12-23T15:15:31.721125"
  }
}
```

`task add` has `--project-id` although the `Task.post` override names only `title`: other parameters
keep their generated options. Create the second project over HTTP:

```bash
curl --fail --json '{"project_name":"Home","title":"Fix the tap"}' \
  http://127.0.0.1:8000/api/board/with_project
```

The status is `201`:

```json
{"project":"Home","task":{"id":3,"title":"Fix the tap","done":false,"project_id":2,"created_at":"2026-12-23T15:15:39.630861","updated_at":"2026-12-23T15:15:39.630869"}}
```

Check the data with both list requests:

```bash
curl --fail http://127.0.0.1:8000/api/tasks
curl --fail "http://127.0.0.1:8000/api/tasks?done=false"
```



| Task | `project_id` | `done` | In `?done=false` |
| --- | --- | --- | --- |
| 1 `Buy oat milk` | 1 | `false` | Yes |
| 2 `Book dentist` | 1 | `true` | No |
| 3 `Fix the tap` | 2 | `false` | Yes |



## Watch the boundary reject bad input

Send an empty title. Leave out `--fail`, so curl prints the body of the `422`:

```bash
curl --json '{"project_name":"Home","title":"   "}' \
  http://127.0.0.1:8000/api/board/with_project
```

```json
{"detail":{"code":"validation_failed","message":"title cannot be empty","http_method":"POST","route":"/api/board/with_project","method":"create_with_project","details":{"field":"title"}}}
```

Nothing was written. You choose `message` and `details`; the runtime sets the other keys. To map your own
exception classes to status codes, see [Transport context and endpoint errors](../04-basics/05-transport-context-and-errors.md).

## If it fails



| You see | Why | Do this |
| --- | --- | --- |
| `Target database is not up to date.` | `tracker.db` was deleted before the revision | Run `uv run alembic upgrade heads`, then the revision |
| `Cannot add a NOT NULL column with default value NULL` | The revision met existing rows | Run `rm tracker.db`, then start again |
| A `models_differ_from_revisions` warning, then `no such column: tasks.project_id` | There is no revision | Stop, write the revision, delete `tracker.db`, start |
| `create-with-project` is missing from `tracker --application tracker tracker --help` | `cli.py` does not select the stack | Put `"Tracker.*"` in `endpoints` |



## Next step

Chapter 5, [Attach comments with a Constellation](06-task-comments.md), adds comments that belong to a task. It needs
**no reset**.
