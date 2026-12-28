# Stackemic

**Write a data model and its operations once. Get an HTTP API, MCP tools for AI agents, terminal
commands, live API documentation, and typed TypeScript and Python clients.**

Stackemic is a Python framework on SQLAlchemy and SQLite. One class holds the fields and the
methods, and every interface reads that class.

> **Stackemic is experimental.** Use it for local projects and prototypes. We do not recommend it
> for production deployments yet.

## Start a project

```bash
uvx --from stackemic stackemic init tasks --packs agents terminal --yes
cd tasks
uv run tasks-serve
```

## What an application looks like

```python
from stackemic import BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Mapped, String, mapped_column


class Task(Stack(BaseModel)):
    """Things to do."""

    __tablename__ = "tasks"

    title: Mapped[str] = mapped_column(String(200))

    def post(self, title) -> "Task":
        """Create a task."""
        task = Task(title=title)
        Session.add(task)
        Session.commit()
        return task

    def get(self) -> list["Task"]:
        """List the tasks."""
        return Session.query(Task).all()


api = Stackemic(
    "tasks",
    stacks=[Task],
    database=SQLite("tasks.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
```

## Add it to an existing project

```bash
uv add "stackemic[starlette]"
```

| Extra | Adds |
| --- | --- |
| `starlette`, `fastapi` | The HTTP output |
| `mcp` | MCP servers for AI agents |
| `http` | The Python HTTP client |
| `async` | Async database sessions |
| `compression` | Compressed HTTP responses |
| `production` | Circuit breakers |
| `all` | All of these |

This package installs `stackemic-core` and the standard plugins. Other adapters, plugins, and Orbits
have their own packages, for example `stackemic-cli`, `stackemic-lancedb`, and `stackemic-git`.

## Learn more

- [Features and documentation](https://github.com/LunisticAi/Stackemic#readme)
- [Tutorial](https://github.com/LunisticAi/Stackemic/blob/main/docs/user/02-tutorial/01-first-app.md)
- [Changelog](https://github.com/LunisticAi/Stackemic/blob/main/CHANGELOG.md)

License: MPL-2.0.
