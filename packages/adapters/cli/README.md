# Stackemic CLI adapter

`stackemic-cli` builds a generated Typer command surface from Stackemic routes
and application-owned local commands. Route commands still execute through
Stackemic's shared executor. Native commands execute only inside the CLI
adapter and are never exposed through HTTP, MCP, or generated clients.

Install it with `python -m pip install stackemic-cli` and activate it with
`TyperAdapter()`. Export the native application with
`app.typer.application()`.

The adapter follows `app.factories.refresh`, including running CLI workers.

## Configure the adapter

```python
from stackemic import Stackemic
from stackemic.adapters.cli import TyperAdapter

api = Stackemic(
    "shop",
    stacks=[User],
    adapters=[TyperAdapter()],
)

cli = api.typer.application()
```

The assembled object exposes `api.cli` for direct in-process use. Omitted
membership includes every managed route. `endpoints="*"` selects all routes;
`endpoints="Ticket.*"` expands graph routes belonging to that Stack; explicit
route selections override expanded defaults. `endpoints=[]` creates an empty
native application. Unknown, ambiguous, or repeated selectors fail before
publication. WebSocket routes cannot become
request/response CLI commands and also fail before publication. Command names,
help, aliases, rendering, and hidden bindings are endpoint projection fields;
the graph contract behind them is the Stackemic graph interface, and the field
catalog lives in the endpoint projections reference in the documentation. An
unnamed application inherits `api.name`.

Use hidden arguments for adapter-owned values that must not become parser
options, and flat `arguments` presentation for the visible ones:

```python
cli = api.typer.application(
    endpoints=[
        "Ticket.*",
        {
            "Ticket.search": {
                "name": "search",
                "arguments": {
                    "limit": {"flags": ["--limit"]},
                    "tenant_id": {"hidden": True, "default_factory": current_tenant_id},
                },
            },
        },
    ],
)
```

Constants are written with an explicit `default`; use `default_factory` for a
synchronous zero-argument factory. Hidden parameters are absent from help and
command parsing, cannot be overridden by callers, and are validated before
managed endpoint execution. This differs from a native help-only `hidden`
option, which still parses caller values. Visible parameters keep their
generated options; `arguments` presentation fields (`flags`, `positional`, and
safe native keywords) only adjust presentation.

## Add local-only commands

Put ordinary handlers in a module such as `settings.py`, and select their
public names in the installed `cli.py`. `TyperAdapter()` enables the transport
but does not select local commands.

```python
# settings.py
from stackemic.adapters.cli import CliCommandResult, current_cli_workspace


def doctor(host: str = "all") -> CliCommandResult:
    """Diagnose installed host integrations."""
    healthy = (current_cli_workspace() / host).exists()
    return CliCommandResult(data={"healthy": healthy}, exit_code=0 if healthy else 1)
```

```python
# cli.py
from app import api
from settings import doctor

cli = api.typer.application(commands={"integrations doctor": doctor})
```

A command path has one or more lowercase shell-safe segments separated by
single spaces. Each value is a callable or a mapping with required `handler`
and optional `read_only` (boolean, default `False`), `output` (`json`,
`ndjson`, or `text`; default `json`), `description` (string), and `tags`
(list or tuple of strings). Help uses the handler docstring unless an explicit
`description` is supplied. Handler parameters become Typer arguments and
options from Python annotations and defaults. Synchronous and asynchronous
handlers can return JSON-compatible values; strings render as text.
`CliCommandResult` carries an explicit exit code when needed. Duplicate or
prefix-conflicting paths across managed and local commands fail before
publication. Each named `api.typer.application("audit", commands={...})` owns
only its declared local commands. Local commands never become graph routes,
HTTP endpoints, or MCP tools.

## Persistent installed application

Export the native Typer object from a declarative module:

```python
# cli.py
from app import api

cli = api.typer.application()
```

Publish the owning application and exact native export, then point the console
script at the adapter launcher:

```toml
[project.entry-points."stackemic.apps"]
shop = "stackemic.runtime.application_service.file_exports:application"

[project.entry-points."stackemic.adapter-applications"]
"4-shop.cli" = "stackemic.runtime.application_service.file_exports:adapter_application"

[project.scripts]
shop = "stackemic.adapters.cli.launcher:main"
```

`4-shop` encodes owner-name length and exact owner. This makes dotted or
overlapping installed app names unambiguous. Calling `shop ...` does not
reconstruct the app. Runtime startup loads the
declared export once by private file identity from the owning distribution,
verifies that `cli` is the exact native target
registered for `shop`, and completes registration before lifespan starts. The
launcher starts or joins the core application-runtime service and delegates the
command to the service-owned selected CLI application. Use `--application`
when an adapter declares multiple CLI surfaces. Separate sequential or concurrent CLI processes
therefore invoke one assembled application instance.

```bash
shop user list --output json
stackemic cli run shop -- user list --output json
stackemic cli commands shop --json
```

The application is persistent, while every command receives a fresh endpoint
execution context and database transaction/session boundary. The launcher sends
its absolute working directory with the command; route endpoints read it from
`self.ctx.workspace_path`, while local command handlers call
`current_cli_workspace()`. The binding is reset after every invocation, so
different repositories share the same app without sharing request state.

Runtime identity is the current OS account plus the exact installed app name.
Workspace paths never select a runtime process. Command stdout, stderr, and
errors are returned with request-local application credentials redacted from
text, binary, and split Python stream writes; the exit status is preserved.
The installed launcher and `stackemic cli run` write captured output with the
active stdout or stderr encoding. UTF-8 output remains exact. If a legacy
console encoding cannot represent Rich box-drawing characters, either launcher
emits readable ASCII borders. Other unsupported characters use Unicode escapes
instead of failing the command. No `PYTHONUTF8` setting is required.
Each captured stream generation owns its buffered output. If a host replaces
and closes a capture stream, cleanup drops remaining output for that stream
instead of failing the command or replaying it to the replacement. The next
command acquires the current live stdout and stderr streams.
Commands from different workspaces execute concurrently with isolated output
and request context.
Commands for the same canonical workspace execute one at a time so native
workspace mutations remain deterministic.

The persistent runtime runs commands in warm worker processes. Each worker
loads the installed application once and runs one command at a time, so
CPU-bound commands for different workspaces run in parallel.

Persistent runtime queues are bounded globally and per workspace. Overload
returns retryable `application_runtime_cli_overloaded` instead of accepting more
work. If a launcher disconnects while queued, its command never starts. If it
disconnects while running, the runtime stops the worker process of that command.
The workspace slot stays reserved until that process has exited.

A queued command that does not start within the client request timeout ends
with a retryable `application_runtime_cli_queue_timeout`. Time in a queue does
not count toward the client read timeout. When a started command sends no
result within that timeout, `ApplicationRuntimeClient` raises
`ApplicationRuntimeCliTimeout` with the invocation state, execution time, and
queue wait.

Every accepted HTTP invocation provides `X-Stackemic-Invocation-ID` for
authenticated progress polling. Readiness provides only aggregate capacity,
age, cancellation, queue-timeout, overload, active, canceling, queued, running,
workspace, and worker process values. Route command groups and the fixed
`native` category identify work without exposing paths or arguments.

`ApplicationRuntimeClient.invoke_cli(..., coalescing_key="revision-7")` can
coalesce equivalent generated `GET` commands. Local commands must declare
`read_only=True` in their `api.typer.application(commands={...})` mapping before
they can coalesce. Stackemic never
coalesces mutation commands. Service operators can set
`STACKEMIC_RUNTIME_CLI_MAX_QUEUED_PER_WORKSPACE`,
`STACKEMIC_RUNTIME_CLI_MAX_ACTIVE`, and
`STACKEMIC_RUNTIME_CLI_MAX_RUNNING` before startup.

Use `ApplicationRuntimeClient.start_cli()` when a caller must inspect queue or
execution progress before the final result arrives:

```python
invocation = client.start_cli(["records", "list"], coalescing_key="revision-7")
progress = invocation.status()
result = invocation.result()
```

An admitted mutation fences subsequent callers from coalescing with an older
read, even when that read is still queued or running.

There is no local factory fallback. Missing or duplicate exports, owner or
adapter mismatches, runtime startup failures, and missing CLI applications fail
explicitly. Export modules do not parse `sys.argv`, define `main()`, or own
application lifecycle.
