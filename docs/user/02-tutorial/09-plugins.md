# Contribute behavior with a plugin

Each task gets a checkbox line such as `[x] Book dentist`. A **plugin** adds this as a
computed property on the model. No column and no migration are necessary.

```text
plugins=[TaskTools()]
        │  at startup: TaskTools.build(ctx)
        ▼
PluginContribution ──▶ ModelAugmentation.apply(model), for each model
                                     │
                                     └──▶ Task.label = property(...)
```

## Create the plugin module

A plugin is an object with a `name` and a `build(ctx)` method that returns a
`PluginContribution`. Create `plugins.py` next to `app.py`:

```python title="plugins.py"
from __future__ import annotations

from typing import Any

from stackemic.plugins.sdk import ModelAugmentation, PluginContext, PluginContribution

class TaskTools:
    name = "task_tools"

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            model_augmentations=(ModelAugmentation(name=self.name, apply=self._apply),)
        )

    def _apply(self, model: type[Any]) -> type[Any]:
        if model.__name__ != "Task":
            return model

        def label(task: Any) -> str:
            mark = "x" if task.done else " "
            return f"[{mark}] {task.title}"

        model.label = property(label)
        return model
```



| Part | Role |
| --- | --- |
| `name` | Identifies the plugin. It is required and must not be empty |
| `build(ctx)` | Returns what the plugin adds |
| `ModelAugmentation(name=..., apply=...)` | Stackemic calls `apply` once for each model. `_apply` changes only `Task` and returns the others unchanged |
| `property(label)` | A computed value, not a column: the database schema stays the same |



## Register the plugin

Replace the whole content of `app.py` with this file. It imports `TaskTools`, adds
`plugins=[TaskTools()]`, and puts the labels in the report:

```python title="app.py"
from __future__ import annotations

from stackemic import BaseModel, Constellation, GET, Orbit, POST, Session, Stack, Stackemic
from stackemic.errors import NotFoundError, ValidationError
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Boolean, Integer, Mapped, String, Text, mapped_column

from plugins import TaskTools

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
        labels = [getattr(task, "label", task.title) for task in tasks]
        return {
            "total": len(tasks),
            "done": done,
            "open": len(tasks) - done,
            "labels": labels,
        }

api = Stackemic(
    "tracker",
    stacks=[Tracker],
    orbits=[Orbit("reporting", ctx={"formatter": ReportFormatter()})],
    plugins=[TaskTools()],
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

`getattr(task, "label", task.title)` gives the plain title when the plugin is off.

## Run and verify the plugin's effect

Stop the listener (`Ctrl+C`) and the runtime, then start again. Keep `tracker.db`:

```bash
uv run stackemic runtime stop tracker
uv run tracker-serve
```

In a second terminal:

```bash
uv run tracker --application tracker task summary
```

```json
{
  "total": 3,
  "done": 1,
  "open": 2,
  "labels": [
    "[ ] Buy oat milk",
    "[x] Book dentist",
    "[ ] Fix the tap"
  ]
}
```

`GET /api/tasks/summary` and the MCP tool `task_summary` return the same labels. A task
row, for example from `GET /api/tasks`, does not contain `label`: your code reads the
property, as the formatter does.

## Turn the plugin off

In `app.py`, replace the line `plugins=[TaskTools()],` with this line:

```text
    plugins=[TaskTools()], disabled_plugins=[TaskTools()],
```

`disabled_plugins` takes plugin objects, not classes or strings. Stackemic matches them
by their `name`. Stop the runtime, start `tracker-serve` again and repeat the call. A
`STACKEMIC_PLUGIN_INACTIVE` warning at startup is expected:

```json
{
  "total": 3,
  "done": 1,
  "open": 2,
  "labels": [
    "Buy oat milk",
    "Book dentist",
    "Fix the tap"
  ]
}
```

No data changed. Restore `plugins=[TaskTools()],` and restart before you continue.

## If it fails



| You see | Why | Do this |
| --- | --- | --- |
| `disabled_plugins[0] must be an initialized Plugin object implementing build(ctx).` | You passed a string such as `"task_tools"` | Pass `TaskTools()` |
| `plugins[0] received a plugin class; instantiate it first.` | You passed `TaskTools` | Write `TaskTools()` |
| The labels are plain titles | The plugin is off, or it is not in `plugins=` | Check the line in `app.py` and restart |
| `No module named 'plugins'` | `plugins.py` is not next to `app.py` | Move the file there |



## The ownership map of the finished tracker



| Piece | Owns | From chapter |
| --- | --- | --- |
| `Task`, `Project`, hybrid `Tracker` | Entities, routes, transaction ownership | 1, 4 |
| Operator/audit CLI and support/admin MCP | Caller-specific surfaces over the same operations | 2, 3 |
| `Comment` constellation | Dependent records of one primary | 5 |
| `ReportFormatter` service | Shared logic without database access | 6 |
| `reporting` Orbit | A named subsystem of services | 7 |
| `task_tools` plugin | Computed behavior on models | 8 |
| The `Stackemic` host | Runtime, database, lifecycle, schema | 1 |



## Replay the track

The track is one application on one database. To start again, delete `tracker.db`,
begin at chapter 1 and follow the chapters in order.



| Chapter | What happens to the data |
| --- | --- |
| 1 | Creates the first task over HTTP |
| Frontend lesson or 2 | Adds "Book dentist"; chapter 2 completes it from the CLI |
| 3 | Creates "Water the plants" through MCP |
| 4 | Announced reset; builds Errands and Home |
| 5 | Adds comments without a reset |
| 6 to 8 | Change code only |



## Where to go next

- Frontend or generated clients: refresh declarations for the composed
  `TrackerStack` and update earlier `TaskStack` calls. Continue with
  [Generated JavaScript and TypeScript clients](../06-capabilities/10-generated-clients.md).
- Using plugins in depth:
  [Configure plugin activation and scope](../03-guides/01-plugin-activation.md).
- Everything a plugin can contribute:
  [Plugin contracts](../10-reference/16-plugin-contracts.md).

## The finished application

`examples/project_tracker/` in the repository is a variant of this tracker, in the layout
of `stackemic init --layout src`:



| In the tutorial | In `examples/project_tracker/src/tracker/` |
| --- | --- |
| Models and stacks in `app.py` | `domains/tasks/stack.py` |
| `ReportFormatter` and the Orbit in `app.py` | `reporting.py` |
| `plugins.py` | `plugins.py` |
| `Stackemic(...)` in `app.py` | `app.py` |
| `cli.py` | `cli.py` |
| `mcp.py` | `mcp.py` |



It differs from your result:

- `cli.py` is `api.typer.application()`: no `add`, `open` or `finish` commands and no
  audit CLI.
- `mcp.py` is one public server with every endpoint, so `task_complete` is public. It
  has no support or admin server and no review prompt.
- The models declare foreign keys. `read` of a missing task and `add` to a missing project also
  give `NotFoundError`.

Run it from a checkout with `uv sync` and `uv run tracker-serve` in its folder.
