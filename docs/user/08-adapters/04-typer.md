# Typer

## Purpose and ownership

The Typer adapter turns endpoints into terminal commands. You select and rename the commands in `cli.py`. HTTP, MCP, and terminal call the same method in the application runtime, a process that starts if needed.

```text
tracker task post --title "Write docs"
  │  launcher ──▶ application runtime ──▶ Task.post()
  ▼
{"id": 1, "title": "Write docs", "done": false, ...}
```

## Install

```bash
uv add stackemic stackemic-cli
```

## Configure

A CLI needs three files. `app.py` enables the adapter, `cli.py` selects the commands, and `pyproject.toml` installs the executable. `stackemic init --adapters cli` writes a starter of all three.

```python title="app.py"
from __future__ import annotations

from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.databases import SQLite
from stackemic.errors import NotFoundError
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column

class Task(Stack(BaseModel)):
    """Manage saved tracker tasks."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), doc="Short title of the task.")
    done: Mapped[bool] = mapped_column(Boolean, default=False)

    def post(self, title) -> Task:
        """Create one tracker task."""
        row = Task(title=title)
        Session.add(row)
        Session.commit()
        return row

    def get(self, done: bool | None = None) -> list[Task]:
        """List tasks, optionally filtered by completion state."""
        query = Session.query(Task).order_by(Task.id)
        if done is not None:
            query = query.filter(Task.done == done)
        return query.all()

    @POST
    def complete(self, id) -> Task:
        """Mark one task as complete."""
        row = Session.get(Task, id)
        if row is None:
            raise NotFoundError("Task not found.")
        row.done = True
        Session.commit()
        return row

api = Stackemic(
    "tracker",
    stacks=[Task],
    database=SQLite("tracker.db"),
    adapters=[TyperAdapter()],
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
```

```python title="cli.py (generated)"
from app import api

cli = api.typer.application()
```

```toml title="pyproject.toml (excerpt)"
[project.scripts]
"tracker" = "stackemic.adapters.cli.launcher:main"

[project.entry-points."stackemic.apps"]
"tracker" = "stackemic.runtime.application_service.file_exports:application"

[project.entry-points."stackemic.adapter-applications"]
"7-tracker.cli" = "stackemic.runtime.application_service.file_exports:adapter_application"
```

Install, then run:

```bash
uv sync
uv run tracker task post --title "Write docs"
```

```json
{
  "id": 1,
  "title": "Write docs",
  "done": false,
  "created_at": "2026-12-23T15:26:47.933955",
  "updated_at": "2026-12-23T15:26:47.933961"
}
```

| Item | Rule |
| --- | --- |
| Entry key | `<length of the application name>-<application name>.cli` loads the `cli` variable of `cli.py` |
| src layout | Files in `src/<package>/`. Entry values: `<package>.app:api` (`stackemic.apps`), `<package>.cli:cli` (CLI) |
| Tables | `mode="dev"` creates them at start. For revisions, see [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md) |
| Sign-in | `policy_defaults` turns it off for this local example. See [Auth](../07-plugins/02-auth.md) |

After you change `cli.py`, stop the runtime; the next command starts it. Run `uv sync` first when you change an entry point.

```bash
uv run stackemic runtime stop tracker
```

Command environment: "Environment of installed commands" in [Adapter output contracts](../10-reference/14-adapter-outputs.md).

### Read help and errors

```bash
uv run tracker task post --help
```

```text
│ *  --title         <str>   Short title of the task. [required]               │
│    --output        <str>   [default: json]                                   │
│    --help          <bool>  Show this message and exit.                       │
```

The method docstring is the command help. The field's `doc=` or the `Args:` entry is the option help, and the class docstring is the group help. Full rules: [Endpoint projections](../10-reference/13-endpoint-projections.md), section "Documentation ownership and precedence".

`uv run tracker task complete --id 99` exits with code 1. It prints this line, then the JSON details:

```text
Error [not_found, status 404]: Task not found.
```

A wrong value type, such as `--id abc`, exits 2.

### Set options for one run

| Option | Where | Effect |
| --- | --- | --- |
| `--output json` | Each endpoint command | Indented JSON. The default is the endpoint's `output` field, then `json` |
| `--output ndjson` | Each endpoint command | Each list item as its own indented JSON block, without the list brackets |
| `--output text` | Each endpoint command | Same output as `json` |
| `--idempotency-key KEY` | Idempotent endpoints | Key of this change |
| `--application NAME` | Before the command | Selects one of several CLI applications |

A string result prints as plain text in every format. An unknown `--output` value prints JSON without an error.

```bash
uv run tracker task get --done --output ndjson
```

```json
{
  "id": 1,
  "title": "Write docs",
  "done": true,
  "created_at": "2026-12-23T15:26:47.933955",
  "updated_at": "2026-12-23T15:26:50.528512"
}
```

A boolean parameter is a flag pair (`--done`, `--no-done`). Other input types:

| Parameter type | You type |
| --- | --- |
| Dictionary | One quoted JSON value: `--environment '{"MODE":"test"}'`. `null` passes `None`, `'{}'` an empty dictionary. Bad JSON fails with `invalid_cli_json` |
| `Literal` | A choice; help lists the values |
| List | The option once per item: `--ports 8000 --ports 8001` |

Full rules: [Endpoint projections](../10-reference/13-endpoint-projections.md), sections "Dictionary input" and "Choice input".

### Idempotent commands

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

### Options of `api.typer.application`

| Parameter | Default | Effect |
| --- | --- | --- |
| `name` | The `Stackemic` name | A separate, named CLI application. Defining one name twice fails |
| `endpoints` | All | Which endpoints become commands |
| `common` | None | Endpoint fields to share with the MCP builder |
| `extend` | None | CLI-only fields, applied after `common` |
| `command_name` | The application name | The Typer root name |
| `access` | `"inherit"` | `"inherit"`, `"public"`, `"required"`; the last two replace each endpoint `access` |
| `run_in` | `"worker"` | `"worker"` or `"service"`: the process that runs the endpoints. See [Choose the process of a command](#choose-the-process-of-a-command) |
| `commands` | None | Terminal-only commands |
| `groups` | None | Typer options for each command group, keyed by group path |
| `callback`, `callback_options` | None | Root callback and its Typer options |
| Other keywords | | Native `typer.Typer` keywords: `help`, `epilog`, `no_args_is_help`, and so on |

Full rules: [Endpoint projections](../10-reference/13-endpoint-projections.md), section "`api.typer.application(...)`".

Use this to publish fewer commands, rename them, or install another CLI.

Start from an application that
exports `api` from `app.py`, with `cli = api.typer.application()` in `cli.py`, as in
[Design operator and audit CLIs](../02-tutorial/03-cli.md). Do not create a second endpoint registry or
copy domain methods. Every command calls the same authorized graph endpoint. For all
selector and field rules, use [Endpoint projections](../10-reference/13-endpoint-projections.md).

## Select commands without redefining them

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

| `endpoints` value | Selects |
| --- | --- |
| Omitted | Every managed endpoint |
| `"Task.post"` | One endpoint, inheriting everything |
| `"Task.*"`, `"<Factory>.*"`, `"*"` | One Stack, one Factory's current revision, or everything. No options allowed |
| A list of strings and single-entry dictionaries | The union of the entries |
| A mapping from selector to options | The same, for many overrides |
| `[]` or `{}` | Nothing |

Unknown, ambiguous, or repeated selectors, and WebSocket or file routes, are errors. Full rules: [Endpoint projections](../10-reference/13-endpoint-projections.md), section "Selection grammar".

## Override only what needs to change

Override only the CLI differences.

Use `name` for a logical name and `command` for a
CLI-only command path. Key `arguments` by the original parameter names. Types, defaults,
descriptions, and endpoint policies are inherited. A hidden argument needs a fixed
default, and hiding it grants no permission. Do not install a custom parser or callback
to bypass managed argument binding.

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

### Endpoint dictionaries

| Field | Effect |
| --- | --- |
| `name` | Logical dotted name; `task.add` becomes `task add` |
| `command` | CLI only: space-separated command path |
| `summary`, `description` | Replace the inherited help text; `{"append": text}` adds to it; `""` clears it |
| `short_help` | CLI only: line in the command list (default: the summary) |
| `tags` | Add catalog tags |
| `group` | CLI only: catalog category. The command path still sets the nesting |
| `output` | CLI only: `json` (default), `ndjson`, or `text` |
| `run_in` | CLI only: `worker` or `service`; overrides the value of the application |
| `enabled` | `False` keeps a catalog entry with no command |
| `access` | `inherit`, `required`, or `public` |
| `arguments` | Per-parameter fields, below |
| CLI only: native keywords | `cls`, `context_settings`, `epilog`, `options_metavar`, `add_help_option`, `no_args_is_help`, `hidden`, `deprecated`, `rich_help_panel` |

| Field under `arguments` | Effect |
| --- | --- |
| `name` | Public name of the parameter |
| `description` | Replace the parameter help |
| `default` | New default, validated against the annotation |
| `default_factory` | Zero-argument callable for a hidden parameter |
| `hidden` | Remove the option; needs `default`, `default_factory`, or a Python default |
| `flags` | Option flags such as `["--title", "-t"]`; `--output` is reserved |
| `positional` | `True` makes a positional argument. Not with `flags` |
| Prompts and input | `prompt`, `prompt_required`, `confirmation_prompt`, `hide_input`, `envvar`, `allow_from_autoenv` |
| Help display | `metavar`, `show_default`, `show_choices`, `show_envvar`, `rich_help_panel` |
| Values | `min`, `max`, `clamp`, `case_sensitive`, `is_flag`, `flag_value`, `count` |

`parser`, `click_type`, `type`, and `callback` are refused. A CLI field in the MCP builder, or an MCP field here, fails and names the key. Full rules: [Endpoint projections](../10-reference/13-endpoint-projections.md), sections "Common endpoint fields", "Argument overrides", and "CLI endpoint fields".

### Shared common and extend layers

`common` holds what the CLI and MCP share. `extend` adds the CLI-only fields.

```python title="cli.py (shared fields)"
from app import api

SHARED = {"Task.get": {"summary": "List tasks.", "tags": ["tasks"]}}

cli = api.typer.application(
    endpoints=["Task.get"],
    common=SHARED,
    extend={"Task.get": {"command": "tasks list"}},
)
```

The command is `tracker tasks list`. The order is graph, `endpoints` entry, `common`, `extend`. Tags append, text replaces, and `access`, `enabled`, and `name` take the last value. Full rules: [Endpoint projections](../10-reference/13-endpoint-projections.md), section "Shared common dictionary".

### Choose the process of a command

An installed command runs in a CLI worker process. The worker does not run the node network, the durable job worker, or the `on_start` hooks. Set `run_in="service"` when an endpoint needs what only the running service holds: connected peers, blobs, or an object that a hook loaded.



| Step of one command | `run_in="worker"` (default) | `run_in="service"` |
| --- | --- | --- |
| Arguments, `--help`, usage errors | CLI worker | CLI worker |
| The endpoint | CLI worker | Runtime service |
| Environment that the endpoint sees | The caller, with the runtime `STACKEMIC_*` values | The runtime |
| `self.network` | `state` is `stopped` | The live node network |
| CPU-bound work | Uses its own process | Shares the process that serves HTTP and MCP |
| `print()` in the endpoint | Goes to the terminal | Goes to the log of the service |
| Result, errors, and exit code | Printed in the terminal | The same |



In an application with `network=Network(...)`, this endpoint stores a file in the blob store of the node:

```python title="app.py (excerpt)"
from pathlib import Path

from stackemic import POST, BaseModel, Stack
from stackemic.adapters.cli import current_cli_workspace

class Artifact(Stack(BaseModel)):
    @POST("")
    async def store(self, file: Path) -> dict:
        """Store one file and print its reference."""
        ref = await self.network.blobs.put(current_cli_workspace() / file)
        return {"sha256": ref.sha256, "size": ref.size}
```

```python title="cli.py"
from app import api

cli = api.typer.application(
    endpoints=["Artifact.store", "Task.get"],
    extend={"Artifact.store": {"run_in": "service"}},
)
```

```bash
uv run tracker artifact store --file report.txt
```

```json
{
  "sha256": "0e4ab7734cca19155d6d73d4f04defe5381f3376d6c237ea52087aab31f2ccab",
  "size": 11
}
```

- `api.typer.application(run_in="service")` sets the value for every command of the application.
- `current_cli_workspace()` returns the directory of the caller in both processes. A relative path without it starts at the directory of the runtime.
- `Ctrl+C` makes the service cancel the endpoint, as for an HTTP request that the client closes.
- A CLI that runs without the runtime service, such as a test with `CliRunner`, runs the endpoint in its own process.

## Bind a filter that callers cannot change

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

## Configure help output

Typer generates `--help`. `no_args_is_help=True` changes only the bare invocation and
adds no `help` command. A bare group still exits 2 with `Missing command.`

```python title="cli.py (help text)"
from app import api

cli = api.typer.application(
    help="Tracker from the terminal.",
    no_args_is_help=True,
    groups={"task": {"help": "Work with tasks."}},
    callback_options={"epilog": "Docs: README.md"},
)
```

`uv run tracker` then prints this help, with `Work with tasks.` for the `task` group and the epilog, and exits 2.

## Change the installed command name

```python title="cli.py"
from app import api

cli = api.typer.application(command_name="taskctl")
```

```toml title="pyproject.toml"
[project.scripts]
taskctl = "stackemic.adapters.cli.launcher:main"
```

Run `uv sync`, then `uv run taskctl --help`. `[project.scripts]` names the executable, and the application stays `tracker`, also in the usage line of help. Use lowercase letters, numbers, and hyphens.

## Add a command without a managed endpoint

`commands` adds terminal-only functions, with no route or MCP tool.

```python title="cli.py (terminal commands)"
from stackemic.adapters.cli import CliCommandResult, current_cli_workspace

from app import api

def ping():
    """Check that the CLI answers."""
    return {"ok": True}

def check(strict: bool = False):
    """Look for a pyproject.toml where the command runs."""
    found = (current_cli_workspace() / "pyproject.toml").is_file()
    return CliCommandResult({"found": found}, exit_code=0 if found or not strict else 3)

cli = api.typer.application(
    commands={
        "ops ping": ping,
        "ops check": {"handler": check, "read_only": True},
    },
)
```

`uv run tracker ops ping` prints:

```json
{
  "ok": true
}
```

In a folder without `pyproject.toml`, `tracker ops check --strict` prints `"found": false` and exits 3.

| Part | Rule |
| --- | --- |
| Key | Lowercase segments (letters, digits, hyphens) split by single spaces. No overlap with another command |
| Value | A callable, or a mapping with `handler` and optional `read_only` (`False`), `output` (`json`), `description` (docstring), `tags` |
| Handler | Sync or async. No positional-only, `*args`, or `**kwargs` parameters |
| Result | `CliCommandResult(data, exit_code)` sets the exit code |
| `current_cli_workspace()` | The folder where the caller ran the command |
| Failure | Raise `CliInvocationError(message, status=..., code=...)` |

For a terminal-only handler, see
[Adapter output contracts](../10-reference/14-adapter-outputs.md). Do not add a fake graph
selector. When the caller is an agent rather than a terminal user, use the
separate [FastMCP](03-fastmcp.md).

## Add a second installed CLI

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

## Use the CLI through `stackemic`

`tool cli` needs a uv-tool installation, which `install` creates.

| Command | Does |
| --- | --- |
| `stackemic cli commands tracker` | Lists commands (`--json` for JSON) |
| `stackemic cli run tracker -- task get` | Runs one command |
| `stackemic tool cli install .` | Installs a project's CLI as a uv tool |
| `stackemic tool cli commands tracker` | Lists commands as JSON |
| `stackemic tool cli run tracker -- task get` | Runs one command |
| `stackemic tool cli help tracker "task get"` | Shows help for a command path |

## Verify

List the installed commands:

```bash
uv run stackemic cli commands tracker
```

```text
task get
task post
task complete
```

## Limits and failure behavior

| Exit code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Any other failure: refused access, missing record, conflict, server error |
| 2 | Usage error, or status 400 or 422 |
| 70 | A CLI worker cannot reproduce the application's Factory revision (`factory_revision_mismatch`) |
| Other | The `exit_code` of a `CliCommandResult` |

| You see | Why | Do this |
| --- | --- | --- |
| `Error [permission_denied, status 403]: Authentication required` | Endpoints need a signed-in caller by default | See [Auth](../07-plugins/02-auth.md) |
| `Application runtime closed the connection before the response ended` | The runtime stopped or was replaced | The command may have run. Check its effect, then run it again |
| `CLI application name is required.` | Two or more CLI applications | Add `--application NAME` to the executable. `stackemic cli run` cannot select one |
| `does not export 'audit'` at start | An entry key names a variable that `cli.py` lacks | Export it, or remove the key |
| `Shell  not supported.` after `--show-completion` | The command runs in the runtime, which cannot detect your shell | Do not rely on shell completion |

The environment of one command is limited to 1 MiB. Module code sees the runtime
environment, so read a variable that depends on the caller at call time. `STACKEMIC_*`
values come from the runtime.

A failed command prints its code and status. It exits 2 for
status 400 or 422, and 1 for any other failure.

Installed commands follow each Factory refresh ([Factories and Artefacts](../05-composition/05-factories.md)). The command catalog labels terminal-only commands `native-local` ([Use developer tools](../06-capabilities/13-developer-tools.md)).
