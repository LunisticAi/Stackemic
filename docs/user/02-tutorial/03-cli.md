# Design operator and audit CLIs

You turn the `Task` endpoints of chapter 1 into two command line
applications. Operators add, list, and finish tasks. Scripts get an audit
application that only reads.

```text
tracker --application tracker  task add|open|finish ──┐
tracker --application audit    task all ──────────────┼─▶ Task ─▶ tracker.db
curl /api/tasks (chapter 1) ──────────────────────────┘
```

All three callers use the same methods and the same rows. You change `cli.py`
and `pyproject.toml`, not `app.py`. `uv run tracker` is your application CLI;
`uv run stackemic` is the framework CLI.

## Start with every command

The generated `cli.py` already is this module:

```python title="cli.py"
from app import api

cli = api.typer.application()
```

Look at the commands:

```bash
uv run tracker --help
uv run tracker task --help
uv run tracker task get --help
```

`task --help` ends with one command for each endpoint:

```text
╭─ Commands ───────────────────────────────────────────────────────────────╮
│ get       List tasks, optionally filtered by completion state.           │
│ post      Create one tracker task.                                       │
│ complete  Mark one task as complete.                                     │
╰──────────────────────────────────────────────────────────────────────────╯
```

You write no help text. Each piece comes from `app.py`:

| Help you see | Comes from |
| --- | --- |
| Root and `task` group | The docstring of `Task` |
| Command | The docstring of the method |
| `--done` | The `Args:` text of `get` |
| `--title` | The `doc=` of the model field |

## Customize operator and audit CLIs

Replace `cli.py` with this complete module:

```python title="cli.py"
from app import api

cli = api.typer.application(
    endpoints=[
        "Task.*",
        {
            "Task.post": {
                "name": "task.add",
                "arguments": {"title": {"flags": ["--title", "-t"]}},
            },
        },
        {
            "Task.get": {
                "name": "task.open",
                "summary": "List open tasks.",
                "arguments": {"done": {"hidden": True, "default": False}},
            },
        },
        {
            "Task.complete": {
                "name": "task.finish",
                "arguments": {"id": {"positional": True}},
            },
        },
    ],
    access="public",
    no_args_is_help=True,
)

audit = api.typer.application(
    "audit",
    endpoints=[
        {
            "Task.get": {
                "name": "task.all",
                "summary": "Return every task as JSON.",
                "output": "json",
                "arguments": {"done": {"hidden": True, "default": None}},
            },
        },
    ],
    access="public",
    no_args_is_help=True,
    groups={"task": {"help": "Inspect tracker data."}},
)
```

| You write | Effect |
| --- | --- |
| `"Task.*"` | Selects every `Task` endpoint, also one that you add later |
| `{"Task.post": {...}}` | Changes one endpoint; the string `"Task.post"` selects it unchanged |
| `"name": "task.add"` | Renames the command to `task add` |
| `"flags": ["--title", "-t"]` | Adds the short option `-t` |
| `"positional": True` | Takes the task id as `finish 2` |
| `"hidden": True` with `default` | Removes the option and fixes the value |
| `"output": "json"` | Sets the default format; `--output` overrides it |
| `"summary"` | Gives the command its own help line |
| `"description"` | Replaces only the longer text below that line |
| `access="public"` | Asks no sign-in for these commands; HTTP rules stay |
| `groups={...}` | Sets the help of a command group |
| A name, such as `"audit"` | Defines a second application with its own endpoint list |

`--help` is generated automatically for applications, groups, and commands.
With `no_args_is_help=True`, a bare invocation of an application (no command)
shows help and exits with code 2.

The hidden value stays in this CLI: `task open` always calls
`Task.get(done=False)`, and `task all` calls `Task.get(done=None)`. Stackemic
checks a hidden `default` against the parameter type when it builds the CLI.
For a value per call, use `default_factory`: a synchronous function with no
arguments.

To add terminal-only commands, such as local settings, pass `commands={...}`.
See the complete module-local example in
[Adapter output contracts](../10-reference/14-adapter-outputs.md).

## Publish both applications

In `pyproject.toml`, replace the adapter application entries. Keep the
`stackemic.apps` entry and the project scripts:

```toml title="pyproject.toml"
[project.entry-points."stackemic.adapter-applications"]
"7-tracker.cli" = "stackemic.runtime.application_service.file_exports:adapter_application"
"7-tracker.cli.audit" = "stackemic.runtime.application_service.file_exports:adapter_application"
"7-tracker.mcp" = "stackemic.runtime.application_service.file_exports:adapter_application"
```

| Key part | Meaning |
| --- | --- |
| `7-tracker` | The application name, after its length in characters |
| `.cli` | The `cli` variable of `cli.py` |
| `.cli.audit` | The `audit` variable of `cli.py` |

Every value is the same Stackemic resolver, which loads your file. Stop the
chapter 1 listener, then stop the runtime, install the new entries, and start
again:

```bash
uv run stackemic runtime stop tracker
uv sync
uv run tracker-serve
```

After a source change, the next command starts a new runtime from the new
source. A listener of the old runtime then ends with a message: start
`uv run tracker-serve` again when you need HTTP. A new file in a folder of the
project is a source change too, so write uploads and exports outside the
project folder.

## Run the operator commands

`cli.py` defines two applications, so every command names one with
`--application`. The unnamed one has the application name, `tracker`.

```bash
uv run tracker --application tracker task --help
```

```text
╭─ Commands ───────────────────────────────────────────────────────────────╮
│ open    List open tasks.                                                 │
│ add     Create one tracker task.                                         │
│ finish  Mark one task as complete.                                       │
╰──────────────────────────────────────────────────────────────────────────╯
```

Add a task. Skip this command if [Build the tracker frontend](02-frontend.md)
already created "Book dentist".

```bash
uv run tracker --application tracker task add -t "Book dentist"
```

```json
{
  "id": 2,
  "title": "Book dentist",
  "done": false,
  "created_at": "2026-12-23T15:15:07.916057",
  "updated_at": "2026-12-23T15:15:07.916064"
}
```

List the open tasks. The task of chapter 1 is complete, so only one remains:

```bash
uv run tracker --application tracker task open
```

```json
[
  {
    "id": 2,
    "title": "Book dentist",
    "done": false,
    "created_at": "2026-12-23T15:15:07.916057",
    "updated_at": "2026-12-23T15:15:07.916064"
  }
]
```

Finish it, then list again:

```bash
uv run tracker --application tracker task finish 2
uv run tracker --application tracker task open
```

```text
{
  "id": 2,
  "title": "Book dentist",
  "done": true,
  "created_at": "2026-12-23T15:15:07.916057",
  "updated_at": "2026-12-23T15:15:14.097793"
}
[]
```

A caller cannot widen `task open`, because `--done` does not exist:

```bash
uv run tracker --application tracker task open --done true
```

```text
Usage: tracker task open [OPTIONS]
Try 'tracker task open --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────╮
│ No such option: --done                                                   │
╰──────────────────────────────────────────────────────────────────────────╯
```

The exit code is 2 and the endpoint does not run.

## Read every task from a script

The audit application has one command, `task all`. It has no `add` or `finish`,
because its endpoint list names only `Task.get`. It prints one JSON array:

```bash
uv run tracker --application audit task all | jq -r '.[] | .title'
```

```text
Buy oat milk
Book dentist
```

## Verify shared state over HTTP

The chapter 1 server returns the same rows:

```bash
curl --fail http://127.0.0.1:8000/api/tasks | jq -c '.[] | {title, done}'
```

```text
{"title":"Buy oat milk","done":true}
{"title":"Book dentist","done":true}
```

## Choose what an application contains

| `endpoints` | The application has |
| --- | --- |
| Omitted, or `"*"` | Every endpoint of the application |
| `[]` | No endpoint |
| A list | Only the listed endpoints |

An override replaces the CLI options that `"Task.*"` generates for that
endpoint. A CLI command is one request with a text result, so a WebSocket or
file (`-> DownloadFile`) endpoint cannot be selected. If your application has
one, list the other endpoints: omitting `endpoints` fails.

## If it fails

| You see | Why | Do this |
| --- | --- | --- |
| `CLI application name is required. Available: [tracker, audit]` | No `--application` | Add `--application tracker` or `audit` |
| `CLI application 'audit' is not defined.` | The runtime did not load `audit` | Check `cli.py` and the `.cli.audit` entry, run `uv sync`, stop the runtime |
| `uv run tracker` is not found | The script is not installed | Run `uv sync` in `tracker` |
| `task open` accepts `--done` | The override lacks `"hidden": True` | Restore it in `"Task.get"` `arguments` |
| `Repeated cli surface ... expansion selector 'Task.*'.` | `"Task.*"` is listed twice | Keep one |
| `Duplicate cli endpoint selector 'Task.get' ...` | One endpoint is listed twice | Keep one entry |
| `Duplicate CLI command task post ...` | Two endpoints have one name | Change one `name` |
| `... cannot select WebSocket route ...` or `file route` | The endpoint has no text result | Remove it from the list |
| `Invalid default for argument 'done'.` | A hidden value has the wrong type | Use a value of the parameter type |
| `... default_factory must accept zero arguments.` | The factory has parameters | Remove them |
| `... default_factory must be synchronous.` | The factory is `async` | Use a normal function |

All builder options are in
[Endpoint projections](../10-reference/13-endpoint-projections.md). Framework runtime
commands are in [Runtime Tools and DevTools](../09-operate/09-runtime-tools.md).

## Next step

Chapter 3, [Design support and admin MCP personas](04-mcp.md), gives support and admin agents
separate MCP tools over the same `Task` endpoints.
