# Design support and admin MCP personas

Give two kinds of agents two different sets of tools over the same tasks. A
`support` agent creates, lists, and reads tasks; only an authenticated `admin`
agent completes them.

```text
                        ┌──▶ support  task_post, task_get, task_read
┌──────────────┐        │             review-task prompt      public
│ Task         │────────┤
│  post  get   │        └──▶ admin    task_complete
│  read        │                                  authentication required
│  complete    │
└──────────────┘
   app.py                    mcp.py
```

MCP (Model Context Protocol) is how agent clients call tools. A persona here is
one named FastMCP server of the same `tracker` application.

## Start with inherited MCP tools

Keep the `app.py` of chapter 1 and replace the generated `mcp.py`:

```python title="mcp.py"
from app import api

mcp = api.fastmcp.server()
```

Every managed route becomes a tool. List them through the installed command:

```bash
uv run fastmcp list --command "uv run tracker-mcp"
```

```text
Tools (3)

  task_get(done: bool | None = ...)
    List tasks, optionally filtered by completion state.

  task_post(title: str)
    Create one tracker task.

  task_complete(id: int)
    Mark one task as complete.
```

You write no tool declarations. Add `--json` to see the input schemas:



| The agent sees | It comes from |
| --- | --- |
| Tool name `task_post` | `<owner>_<method>`: stack `Task`, method `post` |
| Tool description | The method docstring |
| Description of `title` | `doc=` on the `Task.title` field |
| Description of `done` | The `Args:` entry of `get` |
| Server `instructions` | The docstring of each stack that owns a selected tool |



`Task.title` is task data, not the MCP display label `title`. That label is
optional and unset by default. To change these values, see
[Endpoint projections](../10-reference/13-endpoint-projections.md).

## Add a tool that reads one task

Stop the listener (`Ctrl+C`) and the persistent runtime:

```bash
uv run stackemic runtime stop tracker
```

Replace `app.py`. The only domain change is `Task.read`:

```python title="app.py"
from __future__ import annotations

from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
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

api = Stackemic(
    "tracker",
    stacks=[Task],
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

`FastMCPAdapter()` enables MCP. `mcp.py` decides which tools each server has,
who can call them, and over which transports. It does not call `run()`.

### Give the server to your agent

Every tracker route is public, so one command registers the server in your coding agents. Run it
in the tracker project:

```bash
stackemic mcp setup
```

The command asks which agents, then shows the plan. This is the plan of an example run with
Claude Code:

```text
tracker (checkout /home/ada/tracker)
Agents:
  claude    create   mcp:tracker-tracker-dev  /home/ada/.claude.json
```

Confirm it, restart the agent, and ask it:

```text
List my open tracker tasks with the tracker-tracker-dev tools.
```

```text
tracker project ── stackemic mcp setup ──▶ your coding agent ── calls a tool ──▶ tracker runtime
```

The next section adds a closed `admin` server. A closed server needs a user of an
authentication plugin, or a `credential=` function ([FastMCP](../08-adapters/03-fastmcp.md)).
The tracker has neither, so `stackemic mcp setup` then stops with that message and changes no
agent. `stackemic mcp remove` takes out the entry that you created here.

## Build two MCP applications

Replace `mcp.py` again:

```python title="mcp.py"
from app import api

support = api.fastmcp.server(
    "support",
    endpoints=[
        "Task.*",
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



| You write | Effect | Default when omitted |
| --- | --- | --- |
| `"support"`, `"admin"` | The server name | the application name, `tracker` |
| `endpoints=["Task.*", ...]` | `"Task.*"` selects every `Task` route | every managed route |
| `{"Task.complete": {"enabled": False}}` | Removes one tool from the expansion | enabled |
| `access="public"` / `"required"` | No sign-in / authenticated callers only | `"inherit"`: the route policy. The tracker routes are public, so `support` is public. |
| `transports=(...)` | How clients can connect | `in-process`, `streamable-http`, `sse`, `stdio` |
| `@support.prompt` | A native FastMCP prompt, not an HTTP route | no prompt |



`support` is a real `FastMCP` object, so its native decorators work. Stackemic's
tool catalog does not list the native prompt; FastMCP inspection does. All
server options are in [FastMCP](../08-adapters/03-fastmcp.md).

A task needs no resource URI: `task_read` runs through the same executor and
access policy as HTTP and CLI. Add a resource only for clients that need a stable
read-only URI.

## Publish both exact server exports

In `pyproject.toml`, replace the adapter application entries. The single
`7-tracker.mcp` entry becomes two:

```toml title="pyproject.toml"
[project.entry-points."stackemic.adapter-applications"]
"7-tracker.cli" = "stackemic.runtime.application_service.file_exports:adapter_application"
"7-tracker.cli.audit" = "stackemic.runtime.application_service.file_exports:adapter_application"
"7-tracker.mcp.support" = "stackemic.runtime.application_service.file_exports:adapter_application"
"7-tracker.mcp.admin" = "stackemic.runtime.application_service.file_exports:adapter_application"
```

```text
7-tracker.mcp.support
│ │       │   └── variable `support` in mcp.py
│ │       └────── the interface module: mcp.py
│ └────────────── the application: tracker
└──────────────── length of "tracker"
```

The suffix only picks a Python variable; it grants no access. Every entry uses
the same loader value, which keeps your `mcp.py` from hiding the installed `mcp`
package.

## Inspect each persona

Update the installed metadata and start the listener:

```bash
uv sync
uv run tracker-serve
```

In a second terminal, list the support server. Prompts appear only with
`--prompts`:

```bash
uv run fastmcp list \
  --command "uv run tracker-mcp --server support" \
  --prompts
```

```text
Tools (3)

  task_get(done: bool | None = ...)
    List tasks, optionally filtered by completion state.

  task_post(title: str)
    Create one tracker task.

  task_read(id: int)
    Return one task by id.

Prompts (1)

  review-task(task_id)
    Guide an agent through reviewing one task.
```

`task_complete` is absent. Now try the admin server:

```bash
uv run fastmcp list --command "uv run tracker-mcp --server admin"
```

```text
Error: MCP server 'admin' requires an application credential context before the installed proxy can start.
Error: Connection closed
```

The installed command reads credentials from
`STACKEMIC_APPLICATION_CONTEXT_FILE` or `STACKEMIC_APPLICATION_CONTEXT_FD`.
This tutorial has no authentication provider, so inspect `admin` with native
FastMCP, which runs `mcp.py` in its own process:

```bash
uv run fastmcp list --command "uv run fastmcp run mcp.py:admin"
```

```text
Tools (1)

  task_complete(id: int)
    Mark one task as complete.
```

Listing a tool gives no permission to run it:

```bash
uv run fastmcp call \
  --command "uv run fastmcp run mcp.py:admin" \
  --target task_complete \
  --input-json '{"id":1}'
```

```text
Error: complete failed with status 403: mcp_auth_context_missing: FastMCP auth
is required but no request headers/context were provided.
```

To connect a signed-in agent, see [FastMCP](../08-adapters/03-fastmcp.md).

## Create and read through support

Create the third tutorial task:

```bash
uv run fastmcp call \
  --command "uv run tracker-mcp --server support" \
  --target task_post \
  --input-json '{"title":"Water the plants"}'
```

```json
{
  "id": 3,
  "title": "Water the plants",
  "done": false,
  "created_at": "2026-12-23T15:17:44.761666",
  "updated_at": "2026-12-23T15:17:44.761674"
}
```

The tool writes the same rows that HTTP and the CLI read:

```bash
uv run tracker --application audit task all
curl --fail http://127.0.0.1:8000/api/tasks
```

Both include "Water the plants" as task 3. Read it with `task_read`:

```bash
uv run fastmcp call \
  --command "uv run tracker-mcp --server support" \
  --target task_read \
  --input-json '{"id":3}'
```

The result is the same object as the one `task_post` returned. Then render the
prompt:

```bash
uv run fastmcp call \
  --command "uv run tracker-mcp --server support" \
  --target review-task \
  --input-json '{"task_id":"3"}' \
  --prompt
```

```text
user:
  Call task_read with id 3. Summarize the task, then ask whether it should be 
completed.
```

A tool result above 32 KiB comes back as a link to a snapshot resource of the
session. It adds no tool to your catalog.

## Use native FastMCP tooling

Both exports are real FastMCP servers, so native commands accept them:

```bash
uv run fastmcp inspect mcp.py:support
uv run fastmcp run mcp.py:support
```

```text
tracker-mcp --server support ──▶ persistent runtime ◀── HTTP, CLI
fastmcp run mcp.py:support   ──▶ its own process and objects
```

Both run the same endpoint code. They do not share in-memory state.

## Selection and failure rules



| Rule | Detail |
| --- | --- |
| `endpoints` omitted | Selects every managed route |
| `"*"`, `"Task.*"` | All routes, or all `Task` routes |
| A mapping such as `{"Task.complete": {...}}` | Overrides the options of an expansion |
| The same selector twice | Refused: `Duplicate mcp endpoint selector`, or `Repeated ... expansion selector` |
| Unknown route or option | Refused: `Unknown mcp endpoint selector`, or `has unknown option` |
| WebSocket and file (`-> DownloadFile`) routes | Cannot be MCP tools. If `"*"` or an omitted `endpoints` selects one, startup fails: list the other endpoints |
| Two tools with one name | Refused: `Duplicate MCP tool identity` |
| A hidden `default` of the wrong type | Refused: `Invalid default for argument` |



A refused definition stops startup before a partial server is published.

## If it fails



| You see | Why | Do this |
| --- | --- | --- |
| `exposes multiple MCP servers; select one with --server` | Two servers are exported | Add `--server support` |
| `MCP server '...' is not exposed by app 'tracker'` | Wrong name, or stale metadata | Check the entries, run `uv sync` |
| `requires an application credential context` | The server has `access="required"` | Set `STACKEMIC_APPLICATION_CONTEXT_FILE`, or use `support` |
| `Tool task_complete not found` | `support` disables it | Use `admin` |
| `Missing required arguments: title` | Wrong JSON key | Use the argument name of the method |
| `task_read` returns `{"result": null}` | No task has that id | Raise `NotFoundError` from `stackemic.errors` in `read` |
| `No server named 'support' found in source 'mcp.py'` | `fastmcp list mcp.py:support` does not take a variable | Use `--command "uv run fastmcp run mcp.py:support"` |



To let a coding agent inspect the project itself, use the separate
`stackemic-mcp` server, described in
[Use developer tools](../06-capabilities/13-developer-tools.md).

## Next step

Chapter 4, [Group tasks into projects](05-project-task-hybrid.md), adds projects
and a transaction across two resources.
