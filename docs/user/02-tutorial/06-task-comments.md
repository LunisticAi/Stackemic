# Attach comments with a Constellation

Add comments to tasks with a Constellation: a companion table, with its own endpoints, attached to one
model. Use it for rows that have no life outside that model.

```text
┌──────────────┐   ┌──────────────┐   ┌───────────────────────────┐
│ Task         │   │ Project      │   │ Comment(Constellation)    │
│ tasks        │   │ projects     │   │ tasks_comments            │
└──────┬───────┘   └──────┬───────┘   └─────────────┬─────────────┘
       └──────────────────┴── Stack(...) ───────────┘
           primary = Task       ─▶  /api/tasks_comments/...
```

## Add the Comment constellation

Stop the listener (`Ctrl+C`) and the persistent runtime:

```bash
uv run stackemic runtime stop tracker
```

Replace the whole content of `app.py` with this file:

```python title="app.py"
from __future__ import annotations

from stackemic import BaseModel, Constellation, GET, POST, Session, Stack, Stackemic
from stackemic.errors import NotFoundError, ValidationError
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Boolean, Integer, Mapped, String, Text, mapped_column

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

class Comment(Constellation):
    __tablename__ = "{primary_table}_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(Integer, nullable=False)
    author: Mapped[str] = mapped_column(String(120), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)

    @POST
    def add(self, task_id, author, body) -> Comment:
        row = Comment(task_id=task_id, author=author, body=body)
        Session.add(row)
        Session.commit()
        return row

    @GET("for_task/{task_id}")
    def for_task(self, task_id: int):
        return (
            Session.query(Comment)
            .filter(Comment.task_id == task_id)
            .order_by(Comment.id)
            .all()
        )

class Tracker(Stack(Task, Project, Comment)):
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

Two changes, both additive:

- `Comment(Constellation)` declares the companion. `{primary_table}_comments` takes the table name of the
  primary, so it becomes `tasks_comments`.
- `Stack(Task, Project, Comment)` attaches it. Table, routes, and transactions come from the same runtime.

`cli.py` and `mcp.py` stay as they are: their `"Tracker.*"` selection includes the new routes. The
`audit` CLI and the `admin` MCP server list their endpoints, so they do not change.

## Restart without resetting

A new table leaves existing rows alone, so keep `tracker.db`. Write a revision:

```bash
uv run alembic revision --autogenerate -m "add comments"
```

```text
INFO  [alembic.autogenerate.compare.tables] Detected added table 'tasks_comments'
```

Read the new file in `migrations/versions/`, commit it, and start again. The start applies the revision:

```bash
uv run tracker-serve
```

## Add and read comments

In a second terminal, run `curl --fail http://127.0.0.1:8000/api/tasks`: the three tasks of chapter 4 are
still there. Then comment on the first one:

```bash
curl --fail --json '{"task_id":1,"author":"Ada","body":"Oat version only"}' \
  http://127.0.0.1:8000/api/tasks_comments/add
curl --fail --json '{"task_id":1,"author":"Grace","body":"Reminder set"}' \
  http://127.0.0.1:8000/api/tasks_comments/add
curl --fail http://127.0.0.1:8000/api/tasks_comments/for_task/1
```

Each `add` answers `201` with the stored row. The last call returns both rows in id order:

```json
[{"id":1,"task_id":1,"author":"Ada","body":"Oat version only","created_at":"2026-12-23T15:18:37.817248","updated_at":"2026-12-23T15:18:37.817255"},{"id":2,"task_id":1,"author":"Grace","body":"Reminder set","created_at":"2026-12-23T15:18:37.830553","updated_at":"2026-12-23T15:18:37.830558"}]
```

## Use comments from the CLI and MCP

The CLI and MCP names come from the class name `Comment`, not from the table name:



| Method | HTTP | CLI command | `support` MCP tool |
| --- | --- | --- | --- |
| `add` | `POST /api/tasks_comments/add` | `comment add` | `comment_add` |
| `for_task` | `GET /api/tasks_comments/for_task/{task_id}` | `comment for-task 1` | `comment_for_task` |



```bash
uv run tracker --application tracker comment add \
  --task-id 1 --author Linus --body "From the terminal"
```

```json
{
  "id": 3,
  "task_id": 1,
  "author": "Linus",
  "body": "From the terminal",
  "created_at": "2026-12-23T15:18:39.407654",
  "updated_at": "2026-12-23T15:18:39.407658"
}
```

An agent does the same with a tool call:

```bash
uv run fastmcp call \
  --command "uv run tracker-mcp --server support" \
  --target comment_add \
  --input-json '{"task_id":2,"author":"Bot","body":"From an agent"}' \
  --json
```

The result holds the stored row, with `id` 4 and `task_id` 2.

## Constellation or hybrid?



| The record | Example | Use |
| --- | --- | --- |
| Has its own identity and lifecycle | `Project` | A peer model in a hybrid stack |
| Depends on one primary record | `Comment` | A Constellation |



[Constellations](../05-composition/04-constellations.md) covers table names, several companions, and calls
from Python.

## If it fails



| You see | Why | Do this |
| --- | --- | --- |
| `no such table: tasks_comments` | No revision creates the table | Stop, write the revision, start |
| `404` on a comment route | `Comment` is not in the stack | Use `Stack(Task, Project, Comment)` |
| `422` `missing_required_parameters` | A field is missing | Send `task_id` as a number, and send `author` and `body` |
| A comment on task `999` answers `201` | The model has no foreign key, and `add` does not check the task | Use an id from the task list, or add that check |



## Next step

Chapter 6, [Share one report formatter](07-shared-report-service.md), gives every surface one shared report
formatter through the application context.
