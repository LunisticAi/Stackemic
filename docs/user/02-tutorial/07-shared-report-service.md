# Share one report formatter

This chapter adds a summary of the tasks: total, done and open. The counting lives in a
**service**, a plain object that every endpoint reaches through `self.ctx`. HTTP, the CLI
and MCP then give the same answer.

```text
curl ─────────┐
tracker CLI ──┼──▶ Task.summary ──▶ Task.get(self) ──▶ tasks table
MCP client ───┘         │
                        └──▶ self.ctx.reports ──▶ ReportFormatter
```

## Add the service and the summary endpoint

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

    @GET
    def summary(self) -> dict:
        tasks = Task.get(self)
        formatter = self.ctx.reports
        return formatter.summary(tasks)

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

class ReportFormatter:
    def summary(self, tasks) -> dict:
        done = sum(1 for task in tasks if task.done)
        return {"total": len(tasks), "done": done, "open": len(tasks) - done}

api = Stackemic(
    "tracker",
    stacks=[Tracker],
    ctx={"reports": ReportFormatter()},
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



| New line | What it does |
| --- | --- |
| `class ReportFormatter` | Takes rows and returns a dict. It never uses `Session` |
| `ctx={"reports": ReportFormatter()}` | Shares the object with the application under the name `reports` |
| `def summary` with `@GET` | Adds `GET /api/tasks/summary` |
| `Task.get(self)` | Calls another endpoint. `self` keeps the same request and transaction |
| `self.ctx.reports` | Reads the shared object |



A service without database access is safe to share between requests.

## Publish the summary

You do not edit `cli.py` or `mcp.py`. The operator CLI and the support MCP server select
`Tracker.*`, which includes `Task.summary`. The audit CLI and the admin server list their
endpoints one by one, so they do not get it.

## Run and verify: one report, three surfaces

Stop the listener (`Ctrl+C`) and the runtime, then start again. The schema does not
change, so you keep `tracker.db`:

```bash
uv run stackemic runtime stop tracker
uv run tracker-serve
```

In a second terminal, ask over HTTP:

```bash
curl --fail http://127.0.0.1:8000/api/tasks/summary
```

```json
{"total":3,"done":1,"open":2}
```

Ask with the CLI:

```bash
uv run tracker --application tracker task summary
```

```json
{
  "total": 3,
  "done": 1,
  "open": 2
}
```

Ask through MCP. The tool name is `task_summary`, and the `structured_content` of the
result holds the same three counts:

```bash
uv run fastmcp call --command "uv run tracker-mcp --server support" \
  --target task_summary --json
```

Add a task and ask again: the counts change. Each request computes them from the rows.

## What the context buys you

Use `ctx={"name": object}` for helpers that are not models:



| Helper | Example use in an endpoint |
| --- | --- |
| Report formatter | `self.ctx.reports.summary(tasks)` |
| Notification sender | Send a message after a task is complete |
| Clock | Give tests a fixed time |



The endpoint stays thin: it loads rows, gives them to the service and returns the result.
The transaction rule of chapter 1 applies: one request, one transaction, committed when
the endpoint succeeds. See [Endpoints](../04-basics/02-endpoints.md) for nested calls
and idempotency.

## If it fails



| You see | Why | Do this |
| --- | --- | --- |
| `404` on `/api/tasks/summary` | `summary` is not on `Task`, or the server runs the earlier code | Check `app.py`, stop the runtime and start again |
| `500` with code `stackemic_error` and message `reports`; the log shows `AttributeError: reports` | `Stackemic(...)` has no `ctx=` | Add `ctx={"reports": ReportFormatter()}` |
| `Tool task.summary not found` | MCP tool names use underscores | Use `task_summary` |
| MCP has no `task_summary` tool | The server does not select the endpoint | Keep `"Tracker.*"` in the `endpoints` of the support server |



## Next step

Chapter 7, [Give reporting its own Orbit](08-reporting-orbit.md), moves the formatter into
a named subsystem, an Orbit.
