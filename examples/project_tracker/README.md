# Project tracker

The finished application of the Stackemic tutorial. One application, `tracker`, serves HTTP, a
CLI, and an MCP server from the same endpoints.

The tutorial keeps the code in a few files at the project root. This project has the same
application in the `src` layout:

| File in `src/tracker/` | Role |
| --- | --- |
| `domains/tasks/stack.py` | `Task`, `Project`, the `Comment` Constellation, and the `Tracker` workflow |
| `reporting.py` | The `reporting` Orbit with its formatter |
| `plugins.py` | `TaskTools`, a plugin that adds a `label` to each task |
| `app.py` | `Stackemic(...)` |
| `cli.py` | `cli = api.typer.application()` |
| `mcp.py` | `mcp = api.fastmcp.server(...)` |

## Run

```bash
cd examples/project_tracker
uv sync
uv run tracker-serve
```

In a second terminal, use the CLI on the same data:

```bash
uv run tracker tracker create-with-project --project-name Errands --title "Buy oat milk"
uv run tracker comment add --task-id 1 --author Ada --body "Oat version only"
uv run tracker task complete --id 1
uv run tracker task summary
```

Read the same summary over HTTP, and through the MCP server:

```bash
curl http://127.0.0.1:8000/api/tasks/summary
uv run fastmcp list --command "uv run tracker-mcp"
uv run fastmcp call --command "uv run tracker-mcp" task_summary
```

Both answers contain the label `[x] Buy oat milk`, the task that the CLI completed.

## What to look at

- `Tracker.create_with_project` calls `Task.post(self, ...)`. The project and its task commit
  together, or not at all.
- `Task.complete` and `Comment.add` call `Task.read(self, ...)`, so an unknown task gives one
  `not_found` error on every surface.
- `Task.summary` passes the tasks to `self.ctx.orbits.reporting.formatter`, the object that the
  `reporting` Orbit adds to the request context. The `[x]` mark comes from the `TaskTools` plugin.
- `cli.py` and `mcp.py` select no endpoint, so they publish all of them. Names, help, and tool
  descriptions come from the docstrings and from `doc=` on the columns.
