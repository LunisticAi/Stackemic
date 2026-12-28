# Why Stackemic

Stackemic is a Python framework for applications that keep their data in SQLite and serve it through
ASGI. You write a data model and its operations once. People, programs, and AI agents then call the same code.

> **Stackemic is experimental.** We do not recommend it for production
> deployments yet. It is fully usable for local projects and prototypes.
> SQLite is its only database today. Support for more databases is planned.

## One class, many ways to call it

A **stack** is one class that holds a data model and its operations.

```python title="app.py"
from __future__ import annotations

from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Mapped, String, mapped_column

class Task(Stack(BaseModel)):
    __tablename__ = "tasks"

    title: Mapped[str] = mapped_column(String(200), nullable=False)

    @POST
    def add(self, title: str) -> Task:
        """Add a task."""
        task = Task(title=title)
        Session.add(task)
        Session.flush()
        return task

    @GET
    def titles(self) -> list[str]:
        """List the task titles."""
        return [task.title for task in Session.query(Task)]

api = Stackemic(
    "tracker",
    stacks=[Task],
    database=SQLite("tracker.db"),
    mode="dev",
    adapters=[StarletteAdapter(), FastMCPAdapter(), TyperAdapter()],
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # public, for a local demo
)
app = api.app
```

```python title="call.py"
import asyncio
import json

from app import api, app
from fastmcp import Client
from stackemic.tooling.testing.helpers import LifespanTestClient
from typer.testing import CliRunner

with LifespanTestClient(app) as http:
    http.post("/tasks/add", json={"title": "Book dentist"})
    print("HTTP", http.get("/tasks/titles").json())

cli = api.typer.application()  # the terminal command
result = CliRunner().invoke(cli, ["task", "add", "--title", "Buy milk"])
print("CLI ", json.loads(result.output)["title"])

async def agent():
    async with Client(api.fastmcp.server()) as mcp:  # the MCP server
        print("MCP ", [tool.name for tool in await mcp.list_tools()])
        print("MCP ", (await mcp.call_tool("task_titles")).data["result"])

asyncio.run(agent())
```

`python call.py` prints these lines among the startup logs:

```text
HTTP ['Book dentist']
CLI  Buy milk
MCP  ['task_add', 'task_titles']
MCP  ['Book dentist', 'Buy milk']
```

A browser frontend gets the same two methods, typed, from the
[JavaScript and TypeScript client](../04-basics/02-javascript-client.md). This fragment goes into a Vite project with the `stackemic` plugin:

```ts
import { TaskStack } from "stackemic";

await TaskStack.add({ title: "Book dentist" });
const titles = await TaskStack.titles();
```

The class is written once, and every caller goes through one runtime:

```text
                  ┌───────────────────┐
HTTP, TypeScript ▶│ Runtime           │
Terminal ────────▶│ policies, errors, │──▶ Task methods ──▶ SQLite
MCP agent ───────▶│ transaction       │
                  └───────────────────┘
```

Routes refuse anonymous calls by default. Without the `policy_defaults` line,
`GET /tasks/titles` answers `403` `Authentication required`. See [Auth](../07-plugins/02-auth.md).

## The six parts



| Concept | What it does for you | More |
| --- | --- | --- |
| Stack | One class holds a model and its operations, so they are easy to test. | [Stack](../04-basics/00-stacks.md) |
| Application graph | Collects fields, operations, types, documentation, and policies. Every interface reads it. | [Adapter output contracts](../10-reference/14-adapter-outputs.md) |
| Adapters | Publish the graph to HTTP, MCP, a CLI, Swagger, browser agents, or generated clients. | [Adapters](../06-capabilities/01-adapters.md) |
| Runtime | Opens the `Session`, owns the transaction, applies policies, and maps errors. | [Runtime Ownership](../05-composition/10-runtime-ownership.md) |
| Plugins | Add timestamps, authentication, logging, caching, rate limits, or audit by configuration. | [Plugins](../06-capabilities/00-plugins.md) |
| Composition | Reuses and combines stacks: hybrid stacks, Constellations, Factories, Orbits. | [Application Composition](../05-composition/06-application-composition.md) |



## What Stackemic handles for you



- **Live API documentation.** Swagger serves OpenAPI and a dashboard.
  [Swagger](../08-adapters/05-swagger.md)
- **SQLAlchemy models.** SQLAlchemy 2.0 fields.
  [Models and Fields](../04-basics/01-models-and-fields.md)
- **Types without copies.** Types follow the Python signatures.
  [Generated JavaScript and TypeScript clients](../06-capabilities/10-generated-clients.md)
- **Documentation written once.** Docstrings and field `doc=` text feed MCP,
  CLI help, and client catalogs.
- **One error model.** One status map for HTTP and MCP.
  [Error Mapping](../10-reference/08-error-mapping.md)
- **Ready for agents.** One MCP tool set per audience, and local vector search.
  [FastMCP](../08-adapters/03-fastmcp.md) and [Add vector retrieval](../06-capabilities/04-vectors.md)
- **Peer-to-peer nodes.** Encrypted connections between your applications.
  [Node Network](../06-capabilities/15-node-network.md)
- **Safe schema changes.** Alembic revisions with verified backups.
  [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md)



You also get these features:



| Feature | Effect | Page |
| --- | --- | --- |
| Durable and scheduled jobs | Work resumes from a checkpoint after a crash, or starts on a schedule. | [Durable Jobs](../06-capabilities/05-durable-jobs.md) |
| Streaming and WebSockets | Endpoints send events or hold a connection. | [Streaming and WebSockets](../06-capabilities/09-streaming-and-websockets.md) |
| File uploads and downloads | Accept files with an upload policy, and return them. | [File Uploads](../06-capabilities/03-file-uploads.md) |
| Files and file sync | Named locations for reports and exports, shared between nodes. | [Files](../06-capabilities/16-files.md) |
| Embeddings | Turn text into vectors inside an endpoint. | [Embed text](../06-capabilities/18-embeddings.md) |
| Web Push and mobile push | Network members send encrypted notifications to phones and browsers. | [Push](../07-plugins/13-push.md) |
| Network tasks and leases | Loops that run on one node or on each node. | [Network tasks and leases](../06-capabilities/17-network-tasks-and-leases.md) |
| Python client | Call a stack in process or over HTTP. | [Python Client](../06-capabilities/12-python-client.md) |
| Route watcher | Run code when a file or folder changes. | [Route Watcher](../06-capabilities/14-route-watcher.md) |
| Permissions and roles | Declare them in code, and name them on routes. | [Auth](../07-plugins/02-auth.md) |



## Tooling for people and agents



- **Project initializer.** `stackemic init` creates a uv project with the
  features you select.
  [Install Stackemic](../01-start/01-install.md)
- **DevTools.** Browse running applications, their graph and plugins, and send
  requests. A cached view stays readable when the app is stopped.
  [Use developer tools](../06-capabilities/13-developer-tools.md)
- **Editor support.** A VS Code extension with the `stackemic-lsp` language
  server. [Read editor diagnostics](../06-capabilities/14-editor-diagnostics.md)
- **Developer MCP.** `stackemic-mcp` lets coding agents inspect and validate
  your project. [Use developer tools](../06-capabilities/13-developer-tools.md)
- **Typed frontend in one import.** Import `TaskStack` from `stackemic`.
  [JavaScript and TypeScript client](../04-basics/02-javascript-client.md)
- **Tests at the real boundary.** Tests call the routes that users call.
  [Test an application](../09-operate/01-testing.md)



## Start here

[Install Stackemic](../01-start/01-install.md), then build a task tracker in
[Build your first application: the task tracker](../02-tutorial/01-first-app.md). [Build the tracker frontend](../02-tutorial/02-frontend.md) adds a typed
browser interface. The finished code is in `examples/project_tracker/`.

## Find your way

| Section | What it covers | Start with |
| --- | --- | --- |
| Start | Install the tooling | [Install Stackemic](../01-start/01-install.md) |
| Tutorial | One task tracker, chapter by chapter | [Build your first application: the task tracker](../02-tutorial/01-first-app.md) |
| Guides | One procedure for one task | [Configure plugin activation and scope](../03-guides/01-plugin-activation.md) |
| Basics | Stacks, records, endpoints, queries, transactions | [Stack](../04-basics/00-stacks.md) |
| Composition | Inheritance, hybrid stacks, Constellations, Factories, Orbits | [Stack Inheritance](../05-composition/02-stack-inheritance.md) |
| Capabilities | Jobs, files, vectors, embeddings, streaming, clients, node network, developer tools | [Plugins](../06-capabilities/00-plugins.md) |
| Plugins | Named plugin packages | [Audit](../07-plugins/01-audit.md) |
| Adapters | HTTP, MCP, CLI, Swagger, and vector packages | [Starlette](../08-adapters/01-starlette.md) |
| Operations | Test, secure, deploy, observe, diagnose | [Test an application](../09-operate/01-testing.md) |
| Reference | Exact contracts and options | [Stackemic Constructor](../10-reference/01-stackemic-constructor.md) |

## Limits

| Limit | Do this |
| --- | --- |
| Only the endpoint methods you write become routes. There are no generated CRUD routes. | [Collection Endpoints](../06-capabilities/02-collection-endpoints.md) |
| SQLite is the only database engine. | [Session and Database](../04-basics/03-session-and-database.md) |
| Stackemic ships no rate-limit backend: you provide the counter. A `rate_limit` without it enforces nothing. | [Rate Limiting](../06-capabilities/07-rate-limiting.md) |
| No guarantee of availability or disaster recovery. | [Production](../09-operate/03-production.md) |
