# Stack

A Stack groups saved data and the operations on it. Use one for each resource of your API. The
application publishes the methods of the class as routes.

## Serve a resource

This application has two Stacks. `Task` is one class that holds a table and its endpoints. `Board` puts
two tables, `Project` and `Label`, behind one set of endpoints.

```python title="app.py"
from stackemic import BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column

class Task(Stack(BaseModel)):
    """Store tasks and expose their operations."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)

    def post(self, title) -> "Task":
        task = Task(title=title)
        Session.add(task)
        Session.commit()
        return task

    def get(self) -> list["Task"]:
        return Session.query(Task).order_by(Task.id).all()

class Project(BaseModel):  # a model: a table, no routes of its own
    __tablename__ = "projects"

    name: Mapped[str] = mapped_column(String(80), nullable=False)

class Label(BaseModel):
    __tablename__ = "labels"

    name: Mapped[str] = mapped_column(String(40), nullable=False)

class Board(Stack(Project, Label)):  # one surface over two tables
    def post(self, name, label: str):
        Session.add_all([Project(name=name), Label(name=label)])  # both rows, or none
        return {"project": name, "label": label}

    def get(self):
        return {"projects": Session.query(Project).count(), "labels": Session.query(Label).count()}

api = Stackemic(
    "stack-basics",
    stacks=[Task, Board],
    database=SQLite("tasks.db"),
    prefix="/api",
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},
    schema_management=SchemaManagementConfig(mode="bootstrap"),
)
app = api.app
```

Save the file in a Stackemic project (see [Install Stackemic](../01-start/01-install.md)), then run it:

```bash
uv run stackemic run app:app --reload
```

In another terminal:

```bash
curl --fail --json '{"title":"Read the guide"}' http://127.0.0.1:8000/api/tasks
curl --fail http://127.0.0.1:8000/api/tasks
curl --fail --json '{"name":"Docs","label":"urgent"}' http://127.0.0.1:8000/api/projects
curl --fail http://127.0.0.1:8000/api/projects
```

The answers, with statuses `201`, `200`, `201`, and `200`:

```json
{"id":1,"title":"Read the guide","created_at":"2026-12-23T15:13:43.647245","updated_at":"2026-12-23T15:13:43.647254"}
[{"id":1,"title":"Read the guide","created_at":"2026-12-23T15:13:43.647245","updated_at":"2026-12-23T15:13:43.647254"}]
{"project":"Docs","label":"urgent"}
{"projects":1,"labels":1}
```

This demonstration creates its schema and turns authentication off. Before you deploy, read [Security](../09-operate/02-security.md) and [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md).

## Know what each part does

The diagram shows who owns what.

```text
Stackemic("stack-basics")      database, startup, shutdown, outputs
 ├─ Task                       table tasks      POST, GET /api/tasks
 └─ Board                      primary Project  POST, GET /api/projects
     ├─ Project  (model)       table projects
     └─ Label    (model)       table labels
```

- A route exists only for a method that you declare. `Task` has no `delete`, so `DELETE /api/tasks`
  answers `405`.
- `Stack(BaseModel)` with `__tablename__` is also a model: `Task(title="x")` builds a row. Without
  `__tablename__`, it holds operations and has no table.
- Inside an endpoint, `self` is the request context, not a row. See
  [Endpoint Context](07-endpoint-context.md).

## Put several models in one Stack

Pass the **primary** model first, then the others. The primary names the routes of the Stack itself:
`Board` answers under `/api/projects`.

| What you pass after the primary | Effect |
| --- | --- |
| A model with no endpoints, such as `Label` | Its table belongs to the Stack |
| A model with endpoints | Its routes are published too, under its own route base |
| A `Constellation` | A companion table: [Constellations](../05-composition/04-constellations.md) |
| A plugin instance | The plugin applies to this Stack: [Configure plugin activation and scope](../03-guides/01-plugin-activation.md) |

Pass models, not a composed Stack such as `Board`: the routes of its inner models are lost. With a
primary other than `BaseModel`, the other models are also its attributes, here `Project.label`. See
[Hybrid Stacks](../05-composition/03-hybrid-stacks.md) for endpoints that work across models.

## Look up the arguments of Stack

`Stack(primary, *items, ...)` returns a base class for your `class` statement.



| Argument | Values | Default | Effect |
| --- | --- | --- | --- |
| `primary` | `BaseModel` subclass | required | Names the Stack routes |
| `*items` | Models, Constellations, plugin instances | none | Adds them to the Stack |
| `parents=` | Models | `()` | Same effect as positional models |
| `constellations=` | `Constellation` subclasses | `()` | Same effect as positional Constellations |
| `plugins=` | Plugin instances | `()` | Same effect as positional plugins |
| `disabled_plugins=` | Plugin instances | `()` | Turns these plugins off for this Stack |
| `namespace_collision_policy=` | `"error"`, `"fallback"`, `"skip"` | `"error"` | For a name such as `Project.label` that is taken or reserved: fail, rename with a warning, or add no name |



For `Artefact(...)`, which builds Stacks from source data, see
[Factories and Artefacts](../05-composition/05-factories.md).

## Fix a construction error

| You see | Why | Do this |
| --- | --- | --- |
| `TypeError: Stack primary must be a BaseModel subclass` | The first argument is not a model | Pass a model first |
| `TypeError: ... received a plugin class; instantiate it first.` | `Timestamps` instead of `Timestamps()` | Create the instance |
| `TypeError: plugins[0] must be a Plugin instance implementing build(ctx).` | An item is no model, Constellation, or plugin | Remove or replace it |
| `ValueError: Duplicate explicit plugin name` | One plugin name appears twice | Pass each plugin once |
| `RuntimeError: ... namespace alias 'item' already exists` | Two models ask for one name | Set `__namespace__` or the collision policy |
| `RuntimeError: ... namespace alias 'jobs' is reserved` | The name belongs to the framework | Set `__namespace__` or the collision policy |
| `TypeError: ... accepts Stack classes, not raw model/base_model classes.` | `stacks=[Project]` | Pass `stacks=[Stack(Project)]` |
| `ValueError: Duplicate route transport: POST /api/tasks` | `Task` is registered and also part of another Stack | Keep one of the two |

## Generate a starting file

`stackemic generate` writes a model file with a `get` and a `post` endpoint:

```bash
uv run stackemic generate Article --fields title:str
```

```text
Generated model: models/article.py

Model includes:
  - Table: articles
  - Fields: title
  - Endpoints: GET (list), POST (create)
```

The generated `post(self, **kwargs)` answers `422` `Unknown body fields.` to every field. Before you use
it, name the parameters, for example `def post(self, title: str):` and `Article(title=title)`.

| Argument | Default | Effect |
| --- | --- | --- |
| `name` | required | Class name |
| `--fields name:type ...` | none | Annotated fields |
| `--tablename` | `name` in lowercase plus `s` | Table name |
| `--output`, `-o` | `models/<name in lowercase>.py` | File to write |
| `--timestamps`, `--soft-delete` | off | Imports the plugin and adds a comment that shows the wiring |

## Next step

Declare the data in [Models and Fields](01-models-and-fields.md), then the operations in
[Endpoints](02-endpoints.md). To reuse the endpoints of one Stack in another, see
[Stack Inheritance](../05-composition/02-stack-inheritance.md).
