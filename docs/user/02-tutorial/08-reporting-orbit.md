# Give reporting its own Orbit

An **Orbit** is a named group of services with its own namespace. This chapter moves
`ReportFormatter` from the shared context into the Orbit `reporting`. Use an Orbit when
several services belong together, so that the context does not become one large bag.

```text
chapter 6                        chapter 7
self.ctx                         self.ctx.orbits
└── reports  (formatter)         └── reporting          the Orbit
                                     └── formatter      its service
```

## Replace the application

Replace the whole content of `app.py` with this file:

```python title="app.py"
from __future__ import annotations

from stackemic import BaseModel, Constellation, GET, Orbit, POST, Session, Stack, Stackemic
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
        formatter = self.ctx.orbits.reporting.formatter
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
    orbits=[Orbit("reporting", ctx={"formatter": ReportFormatter()})],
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

Two lines differ from chapter 6:



| Chapter 6 | Chapter 7 |
| --- | --- |
| `ctx={"reports": ReportFormatter()}` | `orbits=[Orbit("reporting", ctx={"formatter": ReportFormatter()})]` |
| `self.ctx.reports` | `self.ctx.orbits.reporting.formatter` |



The first argument of `Orbit` is its **slug**, the name under `ctx.orbits`. `cli.py` and
`mcp.py` stay as they are, because the summary endpoint is already in both.

## Run and verify: identical answers, no new machinery

Stop the listener (`Ctrl+C`) and the runtime, then start again. Keep `tracker.db`:

```bash
uv run stackemic runtime stop tracker
uv run tracker-serve
```

Repeat the three calls of chapter 6:

```bash
curl --fail http://127.0.0.1:8000/api/tasks/summary
```

```json
{"total":3,"done":1,"open":2}
```

```bash
uv run tracker --application tracker task summary
uv run fastmcp call --command "uv run tracker-mcp --server support" \
  --target task_summary --json
```

The CLI and MCP give the same three counts. Only the place of the formatter changed.

Then list the Orbits, from a third terminal in the `tracker` folder:

```bash
uv run python -c "from app import api; print(sorted(api.orbits), api.orbits['reporting'].slug)"
```

```text
['reporting'] reporting
```

## Why promote a service into an orbit



| Your need | Use |
| --- | --- |
| One shared helper | `ctx={"reports": ...}` on `Stackemic(...)` |
| Several services under one name, or addressed as a unit | `Orbit("reporting", ctx={...})` |
| Computed behavior on models | A plugin, in the next chapter |



The application still owns the database, the runtime and the lifecycle. The Orbit of
this chapter owns no table and no server. An Orbit can also carry Stacks, Factories and
plugins: see [Orbits](../05-composition/05-orbits.md).

## If it fails



| You see | Why | Do this |
| --- | --- | --- |
| `500` with message `orbits`; the log shows `AttributeError: orbits` | `Stackemic(...)` has no `orbits=` | Replace `ctx=` with `orbits=[Orbit("reporting", ...)]` |
| The inspection raises `KeyError: 'reporting'` | `app.py` on disk has no `orbits=` argument | Save the file above and run the command again |
| All counts are `0` | The application reads a new, empty database | Start in the folder that holds your `tracker.db` |



## Next step

Chapter 8, [Contribute behavior with a plugin](09-plugins.md), adds a computed `label` to every
task with a plugin, without a schema change.
