![Stackemic: your Python and TypeScript agentic app in seconds](.github/assets/stackemic-banner.svg)

**Write a data model and its operations once. Get an HTTP API, MCP tools for AI agents, terminal
commands, live API documentation, and typed TypeScript and Python clients.**

Stackemic is a Python framework on SQLAlchemy and SQLite. One class holds the fields and the
methods. Every interface reads that class, so names, types, documentation, validation,
transactions, and errors stay the same everywhere.

> **Stackemic is experimental.** Use it for local projects and prototypes. We do not recommend it
> for production deployments yet. SQLite is the only database engine today.

## See it work

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/getting-started/installation/).
Create a project with the MCP and CLI adapters:

```bash
uvx --from stackemic stackemic init tasks --packs agents terminal --yes
cd tasks
```

Replace `app.py`:

```python title="app.py"
from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.errors import NotFoundError
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column


class Task(Stack(BaseModel)):
    """Things to do."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), doc="What must be done.")
    done: Mapped[bool] = mapped_column(Boolean, default=False)

    def post(self, title) -> "Task":
        """Create a task."""
        task = Task(title=title)
        Session.add(task)
        Session.commit()
        return task

    def get(self, done: bool | None = None) -> list["Task"]:
        """List the tasks, or only the open or the completed ones."""
        query = Session.query(Task).order_by(Task.id)
        return query.all() if done is None else query.filter(Task.done == done).all()

    @POST
    def complete(self, id) -> "Task":
        """Mark a task as done."""
        task = Session.get(Task, id)
        if task is None:
            raise NotFoundError(f"task {id} does not exist")
        task.done = True
        Session.commit()
        return task


api = Stackemic(
    "tasks",
    stacks=[Task],
    database=SQLite("tasks.db"),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    adapters=[StarletteAdapter(), FastMCPAdapter(), TyperAdapter()],
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
```

Start it, then call it:

```bash
uv run tasks-serve
```

```bash
curl --json '{"title": "Water the plants"}' http://127.0.0.1:8000/api/tasks
curl --json '{"id": 1}' http://127.0.0.1:8000/api/tasks/complete
curl 'http://127.0.0.1:8000/api/tasks?done=true'
```

The same class is now also:

| For | You get | How |
| --- | --- | --- |
| AI agents | The MCP tools `task_post`, `task_get`, and `task_complete` | [Publish an MCP server](docs/user/02-tutorial/04-mcp.md) |
| Terminals | `uv run tasks`, with one command for each method, help, and typed options | [Publish a CLI](docs/user/02-tutorial/03-cli.md) |
| Browsers | `TaskStack` with TypeScript types, from one Vite plugin | [Build a frontend](docs/user/02-tutorial/02-frontend.md) |
| Python code | The same methods, in the process or over HTTP | [Python client](docs/user/06-capabilities/12-python-client.md) |

A frontend needs one plugin. The key is the name that you give to `Stackemic(...)`:

```ts title="vite.config.ts"
import { defineConfig } from "vite";
import { stackemic } from "@lunisticai/stackemic/vite";

export default defineConfig({ plugins: [stackemic({ projectKey: "tasks" })] });
```

```ts title="main.ts"
import { TaskStack } from "stackemic";

const open = await TaskStack.get({ done: false });
```

The [tutorial](docs/user/02-tutorial/01-first-app.md) builds a complete task tracker in eight
chapters. The finished application is in [`examples/project_tracker`](examples/project_tracker).

## Features

**Publish**

- HTTP on [Starlette](docs/user/08-adapters/01-starlette.md) or
  [FastAPI](docs/user/08-adapters/02-fastapi.md), with live
  [Swagger](docs/user/08-adapters/05-swagger.md) documentation.
- [MCP](docs/user/08-adapters/03-fastmcp.md) tools, resources, and prompts, with one server for each
  audience, and [WebMCP](docs/user/08-adapters/06-webmcp.md) tools for agents in the browser.
- A [terminal CLI](docs/user/08-adapters/04-typer.md), and generated
  [TypeScript](docs/user/06-capabilities/10-generated-clients.md),
  [React Query](docs/user/03-guides/03-react-query.md), and
  [Python](docs/user/06-capabilities/12-python-client.md) clients.

**Store and search**

- SQLAlchemy 2.0 [models](docs/user/04-basics/01-models-and-fields.md), one
  [`Session`](docs/user/04-basics/03-session-and-database.md) for each request, and
  [query helpers](docs/user/04-basics/06-query-helpers.md).
- Standard Alembic [migrations](docs/user/09-operate/04-migrations-and-recovery.md), with a verified
  backup before a production upgrade.
- [Vector search](docs/user/06-capabilities/04-vectors.md) in
  [SQLite](docs/user/08-adapters/09-sqlite-vectors.md) or
  [LanceDB](docs/user/08-adapters/07-lancedb.md), with
  [embeddings](docs/user/06-capabilities/18-embeddings.md) that Stackemic runs for you.
- Application [files](docs/user/06-capabilities/16-files.md) and checked
  [uploads](docs/user/06-capabilities/03-file-uploads.md).

**Run**

- [Durable jobs](docs/user/06-capabilities/05-durable-jobs.md) with retries, leases, and schedules.
- [Streaming and WebSockets](docs/user/06-capabilities/09-streaming-and-websockets.md),
  [time and concurrency limits](docs/user/06-capabilities/08-route-resilience.md), and
  [worker pools](docs/user/06-capabilities/23-worker-pools.md).
- A [node network](docs/user/06-capabilities/15-node-network.md): applications join with an invite
  ticket, call each other over encrypted connections, and replicate tables and files.

**Protect and observe**

- [Permissions, roles, and policies](docs/user/06-capabilities/06-request-policies.md) that apply on
  every interface.
- Plugins for [authentication](docs/user/07-plugins/02-auth.md),
  [rate limits](docs/user/07-plugins/08-ratelimit.md),
  [caching](docs/user/07-plugins/03-caching.md),
  [idempotency](docs/user/07-plugins/05-idempotency.md),
  [audit](docs/user/07-plugins/01-audit.md), [events](docs/user/07-plugins/04-events.md),
  [logging](docs/user/07-plugins/06-logging.md),
  [telemetry](docs/user/07-plugins/11-telemetry.md),
  [push notifications](docs/user/07-plugins/13-push.md),
  [soft delete](docs/user/07-plugins/10-soft_delete.md), and
  [timestamps](docs/user/07-plugins/12-timestamps.md).

**Compose**

- [Hybrid stacks](docs/user/05-composition/03-hybrid-stacks.md) for workflows over several models,
  [Constellations](docs/user/05-composition/04-constellations.md) for companion tables, and
  [Factories](docs/user/05-composition/05-factories.md) that make stacks from data.
- [Orbits](docs/user/05-composition/05-orbits.md): reusable parts of an application. Four are ready
  to use: [Git](docs/user/06-capabilities/19-git-orbit.md),
  [Commands](docs/user/06-capabilities/20-commands-orbit.md),
  [Files](docs/user/06-capabilities/21-files-orbit.md), and
  [Projects](docs/user/06-capabilities/22-projects-orbit.md).

**Develop**

- [DevTools](docs/user/06-capabilities/13-developer-tools.md) to browse and call a running
  application, a [language server](docs/user/06-capabilities/14-editor-diagnostics.md) with a VS Code
  extension, and an MCP server and skills for coding agents.
- [Installable applications](docs/user/01-start/01-install.md): `stackemic tool install .`
  gives your application its own commands and local service.

## Install the tools

`stackemic setup` installs the global command, the editor support, and the coding agent
integration, and shows the plan first:

```bash
uvx --from stackemic stackemic setup
```

To add Stackemic to an existing project, choose the extras that you need:

```bash
uv add "stackemic[starlette,mcp]>=0.3,<0.4"
```

Other extras add FastAPI (`fastapi`), async database sessions (`async`), and the HTTP client
(`http`); `all` installs every extra. The command line adapter is its own package:
`uv add stackemic-cli`.

## Documentation

- [Why Stackemic](docs/user/00-overview/01-index.md): the concepts, the limits, and a map of every
  section.
- [Install](docs/user/01-start/01-install.md), then the
  [tutorial](docs/user/02-tutorial/01-first-app.md).
- [Reference](docs/user/10-reference/01-stackemic-constructor.md) for exact options and contracts.
- [Examples](examples/README.md): small applications, one for each subject.
- [Changelog](CHANGELOG.md).

## Contribute

Read [CONTRIBUTING.md](CONTRIBUTING.md) for the setup and the checks, and the
[developer documentation](docs/developer/00-overview/01-index.md) for the architecture. Report a
security problem as [SECURITY.md](SECURITY.md) describes, not in a public issue.

## License

[Mozilla Public License 2.0](LICENSE). Copyright (c) 2026 Tib GL (Lunistic Labs).
