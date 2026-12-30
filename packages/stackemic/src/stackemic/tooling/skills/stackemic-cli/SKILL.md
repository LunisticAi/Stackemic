---
name: stackemic-cli
description: Publish and customize graph-derived Stackemic terminal CLIs with safe endpoint selection, argument binding, help, and installed exports.
---

<!-- docsdoc:managed-skill -->

<!-- docsdoc:skill-dependencies {"references":[],"skill":"stackemic-cli","version":1} -->

# Stackemic Cli

## Overview

Use this to publish fewer commands, rename them, or install another CLI.

Start from an application that
exports `api` from `app.py`, with `cli = api.typer.application()` in `cli.py`, as in
[Design operator and audit CLIs](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/03-cli.md). Do not create a second endpoint registry or
copy domain methods. Every command calls the same authorized graph endpoint. For all
selector and field rules, use [Endpoint projections](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/10-reference/13-endpoint-projections.md).

## Workflow

Keep `Stackemic(...)` as the runtime owner, with `TyperAdapter()` registered. Omission
selects all managed routes; `endpoints=[]` selects none. An explicit selection is
exhaustive.

```python title="cli.py"
from app import api

cli = api.typer.application(endpoints=["Task.post", "Task.get"])
```

`uv run tracker task --help` then lists only these commands:

```text
│ get   List tasks, optionally filtered by completion state.                   │
│ post  Create one tracker task.                                               │
```

To keep all commands and change one, add an exact override to `"*"`:

```python title="cli.py"
from app import api

cli = api.typer.application(
    endpoints=["*", {"Task.post": {"name": "task.add"}}],
)
```

```text
│ get       List tasks, optionally filtered by completion state.               │
│ add       Create one tracker task.                                           │
│ complete  Mark one task as complete.                                         │
```

Override only the CLI differences.

Use `name` for a logical name and `command` for a
CLI-only command path. Key `arguments` by the original parameter names. Types, defaults,
descriptions, and endpoint policies are inherited. A hidden argument needs a fixed
default, and hiding it grants no permission. Do not install a custom parser or callback
to bypass managed argument binding.

Typer generates `--help`. `no_args_is_help=True` changes only the bare invocation and
adds no `help` command. A bare group still exits 2 with `Missing command.`

To add a listing-only application, export a second variable:

```python title="cli.py"
from app import api

cli = api.typer.application()
audit = api.typer.application("audit", endpoints=["Task.get"])
```

Add this key to `[project.entry-points."stackemic.adapter-applications"]`:

```toml
"7-tracker.cli.audit" = "stackemic.runtime.application_service.file_exports:adapter_application"
```

The suffix `audit` names the variable, not a permission. Then run:

```bash
uv run stackemic runtime stop tracker
uv sync
uv run tracker --application audit task --help
uv run tracker --application tracker task --help
```

With two applications, every command needs `--application`,
also for the default one. Without it the command fails with
`CLI application name is required. Available: [tracker, audit]`.

## Checks

A command of an endpoint that declares `idempotency` has the option `--idempotency-key`:

| Run | Result |
| --- | --- |
| `tracker orders apply` | A new key: each run is a new change. |
| `tracker orders apply --idempotency-key k1`, two times | One change. The second run prints the stored result. |
| The same key with other arguments | The run fails with `idempotency_key_conflict`. |

When an installed command loses the runtime before the result arrives, the change can be
applied or not. The error then prints the key of that run. Run the command again with
`--idempotency-key <key>` to retry it safely.

An endpoint parameter with the name `idempotency_key` stops the application definition. Rename
it with `"arguments": {"idempotency_key": {"name": "request_key"}}`.

A command that always lists open tasks needs a fixed `done` value:

```python title="cli.py"
from app import api

cli = api.typer.application(
    endpoints={
        "Task.get": {
            "name": "task.open",
            "summary": "List open tasks.",
            "arguments": {"done": {"hidden": True, "default": False}},
        },
    },
)
```

`uv run tracker task open` calls `Task.get(done=False)`. Help has no `--done` option, and
`uv run tracker task open --done` exits 2 with `No such option: --done`. Endpoint policy
still applies. An unknown selector or argument name, or a duplicate flag, fails when
`cli.py` loads.

The environment of one command is limited to 1 MiB. Module code sees the runtime
environment, so read a variable that depends on the caller at call time. `STACKEMIC_*`
values come from the runtime.

A failed command prints its code and status. It exits 2 for
status 400 or 422, and 1 for any other failure.

## Examples

Select two commands and add a short flag for the title:

```python title="cli.py"
from app import api

cli = api.typer.application(
    endpoints=[
        "Task.get",
        {
            "Task.post": {
                "name": "task.add",
                "arguments": {"title": {"flags": ["--title", "-t"]}},
            },
        },
    ],
)
```

`uv run tracker task add --help` then lists `--title   -t`.

## Body

For a terminal-only handler, see
[Adapter output contracts](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/10-reference/14-adapter-outputs.md). Do not add a fake graph
selector. When the caller is an agent rather than a terminal user, use the
separate [FastMCP](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/08-adapters/03-fastmcp.md).
