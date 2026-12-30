---
name: stackemic-mcp
description: Publish graph-derived Stackemic MCP tools, resources, prompts, and named servers with safe transport and access rules.
---

<!-- docsdoc:managed-skill -->

<!-- docsdoc:skill-dependencies {"references":[],"skill":"stackemic-mcp","version":1} -->

# Stackemic Mcp

## Overview

The sections below restrict the tool set, publish resources and prompts, and add servers.
They continue [Design support and admin MCP personas](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/04-mcp.md) from its first inherited `mcp.py`,
before it adds `Task.read`. Keep the installed `tracker-mcp` script.

Register `FastMCPAdapter()` once, on the one `Stackemic(...)` application in `app.py`. Export
servers from `mcp.py`. Do not create a second endpoint graph. For parameters, selector
grammar, and fields, see [Endpoint projections](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/10-reference/13-endpoint-projections.md).

## Workflow

Replace `mcp.py`:

```python title="mcp.py"
from app import api

mcp = api.fastmcp.server(endpoints=["Task.post", "Task.get"])
```

The list is exhaustive: only creation and listing are tools. Each string inherits the
name, input schema, descriptions, defaults, and policies.

```bash
uv run fastmcp list --command "uv run tracker-mcp" --json
```

To keep every tool and rename one, combine `"*"` with an exact override:

```python title="mcp.py"
from app import api

mcp = api.fastmcp.server(
    endpoints=["*", {"Task.post": {"name": "tasks.create"}}],
)
```

The tools are now `task_get`, `tasks_create`, and `task_complete`.

### Expose data as a resource

A tool is an operation that an agent calls. A resource is data that an agent reads at a URI.
A URI with `{id}` makes a resource template; without placeholders, a fixed resource. Each
required exposed argument needs a placeholder. A resource or prompt replaces the tool unless
`"tool": True`.

```python title="mcp.py"
from app import api

mcp = api.fastmcp.server(
    endpoints=[
        "Task.post",
        {
            "Task.get": {
                "resource": "tracker://tasks",
                "arguments": {"done": {"hidden": True, "default": None}},
            },
        },
    ],
)
```

The hidden `done` argument fixes the resource to all tasks. Arguments use the original
parameter names. Never use a hidden argument to bypass authorization. Restart, then read:

```bash
uv run fastmcp call --command "uv run tracker-mcp" \
  --target tracker://tasks --json
```

## Checks

A tool of an endpoint that declares `idempotency` has one more required argument,
`idempotency_key`. The adapter removes it before the endpoint runs:

- Send a new UUID for each new change.
- To retry a call with no result, send the same key and arguments. The change is applied once,
  and the result metadata has `stackemic.idempotency_replayed: true`.
- The same key with other arguments gives the tool error `idempotency_key_conflict`.
- No key gives `idempotency_key_required`. A key over 255 characters gives
  `idempotency_key_too_long`.
- The `Idempotency-Key` header of the MCP connection is ignored.
- An endpoint parameter named `idempotency_key` stops the server definition. Rename it with
  `"arguments": {"idempotency_key": {"name": "request_key"}}`.

- Without a `name`, a tool or prompt is `<owner>_<method>`. The owner is lowercased, not
  split: `Task.post` is `task_post`, `AdminJob.list` is `adminjob_list`.
- In a `name`, MCP changes each dot and hyphen to `_`. The CLI reads a dot as a command
  level: `tasks.create` is the command `tasks create` and the tool `tasks_create`.
- Two endpoints with one published name stop the definition: `Duplicate MCP tool identity`.
- A name should start with a letter and have at most 32 characters. Other names publish with
  an `MCPNameWarning` at the `api.fastmcp.server(...)` line; the editor shows
  `STACKEMIC_MCP_NAME_NOT_PORTABLE`. To fail tests or CI, run with
  `-W error::stackemic.adapters.fastmcp.MCPNameWarning`.
- `stackemic mcp setup` registers a server as `<app>-<server>`, with `-dev` added for a
  source checkout. It warns when the key is over 25 characters or contains a dot.

Inspect each named server:

```bash
uv run fastmcp list --command "uv run tracker-mcp --server support" --json
```

Then check tools, resources, templates, and prompts, and call one permitted endpoint.
An excluded tool must be absent.

An `access="required"` operation rejects anonymous calls. Configure an authenticator
([Policies](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/06-request-policies.md)). Installed stdio takes application
headers from `STACKEMIC_APPLICATION_CONTEXT_FILE` or `STACKEMIC_APPLICATION_CONTEXT_FD`.
Never put credentials into arguments, URLs, or generated metadata.

Publication fails for an
unsupported component option, for `role`, `roles`, `uri`, or `uri_template`, and for an
unknown argument name.

MCP tools run in the shared runtime and see the runtime environment, not the
environment of the MCP client. Put the variables that a tool needs in a private
`KEY=VALUE` file and give it to `stackemic mcp setup --environment-file PATH`: the
runtime reads the file at each start.

```text
shell that starts the runtime ──environment──▶ app runtime ──▶ MCP tool
MCP client environment        ──not passed──▶
```

| What you see after the setup | Cause | Fix |
| --- | --- | --- |
| Each call is refused | The credential expired, or the password of the user changed | `stackemic mcp setup APP --renew` |
| A tool misses a variable | The runtime has no environment file | `stackemic mcp setup APP --environment-file PATH` |
| A new value has no effect | The app still runs with its old variables | `stackemic runtime stop APP` |
| The app does not start and names the environment file | The file moved or others can read it | Restore it with mode 600, or run `stackemic mcp setup APP --no-environment-file` |

## Examples

To keep the list tool beside the resource, add `"tool": True`:

```python title="mcp.py"
from app import api

mcp = api.fastmcp.server(
    endpoints={
        "Task.get": {
            "tool": True,
            "resource": "tracker://tasks",
            "arguments": {"done": {"hidden": True, "default": None}},
        },
    },
)
```

The server has one tool, `task_get()`, and one resource, `tracker://tasks`.

## Body

A prompt returns text only; the client decides to read the resource. Native FastMCP
components (`@mcp.prompt`, `@mcp.tool`, providers, mounts, transforms) are not managed
endpoints and get no endpoint policy or access rules. See
[Endpoint projections](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/10-reference/13-endpoint-projections.md) for component selection.
