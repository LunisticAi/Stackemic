# Endpoint projections

`api.typer.application()` turns your endpoints into a command line.
`api.fastmcp.server()` turns the same endpoints into MCP tools. Names, help text, types
and defaults come from your code, so you configure only what differs.

```text
                       ┌──▶ api.typer.application()  ──▶ CLI commands
Stack classes ──▶ api ─┼──▶ api.fastmcp.server()     ──▶ MCP tools
                       ├──▶ api.clients.client()     ──▶ generated clients
                       └──▶ api.webmcp.surface()     ──▶ browser tools
```

## Inherit everything with a string

One application, its CLI and its MCP server. No name or help text is written twice.

```python title="app.py"
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.databases import SQLite
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column

class Task(Stack(BaseModel)):
    """Manage saved tasks."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), doc="Short task title.")
    done: Mapped[bool] = mapped_column(Boolean, default=False)

    @GET
    def done_items(self, limit: int = 10) -> list[str]:
        """List completed tasks.

        Returns the titles of the finished tasks.

        Args:
            limit: Largest number of titles.
        """
        rows = Session.query(Task).filter(Task.done).limit(limit)
        return [row.title for row in rows]

    @POST
    def add(self, title) -> str:
        """Add one task."""
        Session.add(Task(title=title))
        Session.commit()
        return title

api = Stackemic(
    "tracker",
    stacks=[Task],
    database=SQLite("tracker.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    adapters=[TyperAdapter(), FastMCPAdapter()],
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only
)
```

```python title="cli.py"
from app import api

cli = api.typer.application()
```

```python title="mcp_server.py"
from app import api

mcp = api.fastmcp.server()
```

```python title="main.py"
import asyncio

from fastmcp import Client

from app import api
from cli import cli
from mcp_server import mcp

async def show_tools():
    async with Client(mcp) as client:
        for tool in await client.list_tools():
            print(f"# {tool.name}\n{tool.description}")

api.cli.main(["task", "add", "--title", "Write docs"])
api.cli.main(["task", "done-items", "--help"])
asyncio.run(show_tools())
```

`python main.py` prints:

```text
Write docs

 Usage: tracker task done-items [OPTIONS]

 List completed tasks.

 Returns the titles of the finished tasks.

╭─ Options ────────────────────────────────────────────────────────────────╮
│ --limit         <int>   Largest number of titles. [default: 10]          │
│ --output        <str>   [default: json]                                  │
│ --help          <bool>  Show this message and exit.                      │
╰──────────────────────────────────────────────────────────────────────────╯

# task_add
Add one task.
# task_done_items
List completed tasks.

Returns the titles of the finished tasks.
```

The default command group is the singular Stack name: `task`, not `tasks`. In an application,
the export file is `mcp.py`. Here it is `mcp_server.py`, because `python main.py` would import a
local `mcp.py` in place of the MCP SDK.

## Override only what is terminal-specific

A selector string such as `"Task.add"` inherits everything. A dictionary changes only
the fields that you write. Portable fields go in `common`, and one adapter's fields go
in `extend`.

```python title="overrides.py"
import asyncio

from fastmcp import Client

from app import api

ENDPOINTS = ["Task.*", {"Task.done_items": {"name": "tasks.done"}}]
SHARED = {
    "Task.done_items": {
        "summary": "List done tasks.",
        "description": {"append": "Sorted by id."},
        "tags": ["report"],
    }
}
cli = api.typer.application(
    endpoints=ENDPOINTS,
    common=SHARED,
    extend={"Task.add": {
        "command": "new",
        "arguments": {"title": {"flags": ["--title", "-t"]}},
    }},
)
mcp = api.fastmcp.server(endpoints=ENDPOINTS, common=SHARED)

async def show_tools():
    async with Client(mcp) as client:
        for tool in await client.list_tools():
            print(f"# {tool.name}\n{tool.description}")

api.cli.main(["new", "-t", "Ship"])
api.cli.main(["tasks", "done", "--help"])
asyncio.run(show_tools())
```

```text
Ship

 Usage: tracker tasks done [OPTIONS]

 List done tasks.

 Returns the titles of the finished tasks.

 Sorted by id.

╭─ Options ────────────────────────────────────────────────────────────────╮
│ --limit         <int>   Largest number of titles. [default: 10]          │
│ --output        <str>   [default: json]                                  │
│ --help          <bool>  Show this message and exit.                      │
╰──────────────────────────────────────────────────────────────────────────╯

# task_add
Add one task.
# tasks_done
List done tasks.

Returns the titles of the finished tasks.

Sorted by id.
```

## Selection grammar

`endpoints` says which routes a surface publishes.



| `endpoints` value | Selects |
| --- | --- |
| Omitted or `None` | Every route. |
| `[]` or `{}` | Nothing. |
| `"Task.add"` | One endpoint, fully inherited. |
| `["Task.add", {"Task.done_items": {...}}]` | A list or tuple of strings and one-selector dictionaries. |
| `{"Task.add": {...}, "Task.done_items": {}}` | A mapping of selectors to options. |



An explicit selection is exhaustive: the surface gets the exhaustive union of its
selectors. Each selector is one of these:



| Selector | Matches |
| --- | --- |
| `"Task.add"` | `owner.method_name`, case-sensitive. |
| A `RouteSpec.id` | That route. IDs are tried first. |
| `"*"` | Every route. |
| `"Task.*"` | Every route of one Stack: its name or its exact `StackSpec.id`. |
| `"Reports.*"` | Every route of one Factory's current revision: its class name or `module.qualname`. |



- IDs and Factory keys match first. A name that matches several fails and lists them.
- `.*` and `*` accept only `{}` as options. An empty Stack or Factory selects nothing.
- Exact dictionaries win over expansions, wherever you write them.
- Routes keep canonical graph order. MCP components come as tool, resource, template, prompt.
- A Factory refresh resolves selectors again. If it removes a route that an exact
  selector, `common` or `extend` names, the refresh fails and the old revision stays.
- WebSocket and `DownloadFile` routes fail on CLI, MCP and WebMCP, also with the
  default of all routes.
- These fail: bare method names, class import paths, `colon:names`, sets, callables,
  classes, route objects, `None` entries, and multi-key dictionaries in a list.
- Two exact selectors for one route fail. So do repeated expansions, also under two
  names of one Stack or Factory.

Everything plus one override, added to `overrides.py`:

```python
api.typer.application("all", endpoints=["*", {"Task.add": {"name": "tasks.create"}}])
api.cli.main(["tasks", "create", "--title", "Review"], application="all")
```

```text
Review
```

## Common endpoint fields

Every endpoint dictionary accepts these fields, on every surface.



| Field | Values | When omitted | Effect |
| --- | --- | --- | --- |
| `name` | Lowercase dotted name; letters, digits, `_`, `-` | Owner and method | The public name. |
| `summary`, `description` | A string or `{"append": text}` | From the docstring | `""` clears. `None` is an error. |
| `tags` | List or tuple of strings | Inherited | Appends, with deduplication. |
| `enabled` | `bool` | `True` | `False` removes the call from this surface and keeps a disabled catalog entry. |
| `access` | `"inherit"`, `"required"`, `"public"` | `"inherit"` | Who may call on this surface. |
| `arguments` | Original parameter name to fields | None | See [Argument overrides](#argument-overrides). |



`enabled` and `access` do not change the HTTP route or its authorization.

One logical name gives each client its own format:



| Logical name | CLI command | MCP tool or prompt | Generated client method |
| --- | --- | --- | --- |
| omitted, `Task.add` | `task add` | `task_add` | `TaskStack.add` |
| `tasks.create` | `tasks create` | `tasks_create` | `TaskStack.tasks_create` |
| `report-export` | `report-export` | `report_export` | `TaskStack.report_export` |



Some MCP clients refuse some names: see [FastMCP](../08-adapters/03-fastmcp.md),
section "Tool names".

## Shared common dictionary

Pass one `common` object to the CLI, MCP and client builders. Later layers win:

```text
graph ──▶ endpoints entry ──▶ common ──▶ extend
(code)    (selection)         (shared)   (one surface)
```



| Field | How a later layer merges |
| --- | --- |
| `name`, `access`, `enabled` | Replaces. |
| `summary`, `description` | A string replaces. An empty string clears. `{"append": text}` adds after a blank line, also to the docstring text. |
| `tags` | Appends, without duplicates. |
| `arguments` | Merges by parameter name, then by field. `default` and `default_factory` replace each other; both in one layer fail. |



- `common` and `extend` keys are exact selectors of **selected** routes.
- A key that belongs to one adapter fails in `common`; put it in `extend`.
- Long help is summary, blank line, description, never repeated. CLI short help is the summary.
- The builders copy your containers, so one selection works for several applications.

Type checkers know the keys. `stackemic.adapters.sdk` exports these `TypedDict` types:
`CommonEndpointFields`, `CliEndpointFields`, `McpEndpointFields`,
`CommonArgumentFields`, `CliArgumentFields`, and `EndpointSelection[T]`.

## Argument overrides

`arguments` is keyed by the parameter name in your method. Here the CLI renames one:

```python
cli = api.typer.application(
    endpoints=[
        {"Task.done_items": {"arguments": {
            "limit": {"name": "max_items", "description": "Page size."},
        }}},
    ],
)
```

`task done-items --help` then shows:

```text
│ --max-items        <int>   Page size. [default: 10]                      │
```



| Field | Values | Effect |
| --- | --- | --- |
| `name` | A unique Python identifier, not a keyword | Public alias. Underscores stay; the adapter formats flags. |
| `description` | String or `{"append": text}`; `None` or `""` | Replaces the help. `None` or `""` hides it, with no fallback. |
| `default` | A value valid for the annotation, `None` included | Makes the argument optional on this surface only. |
| `hidden` | `bool`, default `False` | Callers cannot see or send it, under any name. |
| `default_factory` | Synchronous, no arguments | Only with `hidden`, never with `default`. Runs once per call. |



A hidden argument needs a `default`, a `default_factory` or a Python default:

```python
nightly = api.typer.application(
    "nightly",
    endpoints={"Task.done_items": {"arguments": {
        "limit": {"hidden": True, "default_factory": lambda: 3},
    }}},
)
```

`nightly task done-items --help` has no `--limit` option:

```text
│ --output        <str>   [default: json]                                  │
│ --help          <bool>  Show this message and exit.                      │
```

With two CLI applications, `api.cli.main` needs `application="nightly"`.



| Rule | Detail |
| --- | --- |
| `None` in the annotation is not a default | Without a default the argument stays required. |
| Path arguments | With a default, the CLI argument stays positional and becomes optional. HTTP still needs the segment. |
| Defaults are snapshots | Each call gets a copy, so one invocation cannot affect another. Your method's own defaults do not change. |
| Mutable `Enum` members, or a value that cannot be copied | The definition fails. |
| `name` on a hidden argument | The definition fails: there is no public alias. |
| Errors from a factory or its value | They name the argument, not the value. |
| `access: "required"` on MCP | A call without authentication is refused before a factory runs. |



## Application builders

The builders return native `typer.Typer` and `fastmcp.FastMCP` objects. Register the
adapter first, and define everything before the application starts serving.

### `api.typer.application(...)`

```text
api.typer.application(name=None, endpoints=None, *, common=None, extend=None,
    command_name=None, access="inherit", run_in="worker", commands=None, **options)
```



| Parameter | Value | Effect |
| --- | --- | --- |
| `name` | Non-empty string | Default: the `Stackemic` name. Another name makes a second CLI. A duplicate fails. |
| `endpoints` | [Selection grammar](#selection-grammar) | Default: all routes. |
| `common`, `extend` | Exact selector to fields | Shared layer, then CLI-only layer. |
| `command_name` | Lowercase letters, digits, `-` | Root command name. For the executable, add it to `[project.scripts]` and run `uv sync`. |
| `access` | `"inherit"`, `"public"`, `"required"` | Default `"inherit"`. An endpoint's `access` applies to that endpoint. `"required"` always wins. |
| `run_in` | `"worker"`, `"service"` | Default `"worker"`: the process that runs the endpoints of the commands. An endpoint's `run_in` overrides it. Another value fails before publication. |
| `commands` | Command path to handler | See [terminal-only handlers](#cli-only-handlers-are-not-endpoint-selections). |
| `**options` | Below | Native Typer options and two Stackemic ones. |



`**options` takes the native `typer.Typer` options:



| Purpose | `**options` names |
| --- | --- |
| Help text | `help` `epilog` `short_help` `options_metavar` `add_help_option` `rich_markup_mode` `rich_help_panel` |
| Invocation | `invoke_without_command` `no_args_is_help` `subcommand_metavar` `chain` `context_settings` |
| Callbacks | `callback` `result_callback` |
| Visibility and completion | `hidden` `deprecated` `add_completion` `suggest_commands` |
| Errors | `pretty_exceptions_enable` `pretty_exceptions_show_locals` `pretty_exceptions_short` |
| Class | `cls` |



Two more options come from Stackemic, and two are refused:



| Option | Effect |
| --- | --- |
| `help` | Replaces the root help that comes from your classes. A `callback_options` `help` does too. |
| `callback`, `callback_options` | Your root callback, and its Typer registration options. |
| `groups` | Command-group path to Typer group options, such as `{"task": {"help": "..."}}`. `add_typer` in it sets how the group attaches. Unknown paths fail. |
| `add_help_option=False` | Removes `--help`. |
| `no_args_is_help=True` | A bare invocation (no command) prints help, still with exit code 2. `--help` exits 0. |
| `stacks`, `managed_output` | Refused. |



### `api.fastmcp.server(...)`

```text
api.fastmcp.server(
    name=None, endpoints=None, *, common=None, extend=None, access="inherit",
    installed_auth="application-context", credential=None,
    transports=("in-process", "streamable-http", "sse", "stdio"),
    workspace_roots=(), mount="/mcp", host=None, port=None, show_banner=None,
    http_options=None, http_app_options=None, stdio_options=None,
    session_state_store=None, tool_content=None, auth=None, allow_anonymous=False, **options,
)
```



| Parameter | Value | Effect |
| --- | --- | --- |
| `name` | Path-safe string | Default: the `Stackemic` name. Must be unique. |
| `endpoints` | [Selection grammar](#selection-grammar) | Default: all routes, as tools. |
| `common`, `extend` | Exact selector to fields | Shared layer, then MCP-only layer. |
| `access` | `"inherit"`, `"public"`, `"required"` | Default `"inherit"`. An endpoint or component `access` applies to its own endpoint. `"required"` always wins. |
| `auth` | `None`, `OAuthIssuer`, or a FastMCP auth provider | Verifies the token of each HTTP connection. A refused one gets `401`. |
| `allow_anonymous` | `False` | Lets a server with `access="inherit"` and no `auth` start when `public_origin` is set. |
| `installed_auth` | `"application-context"`, `"runtime-capability"` | Identity of the installed stdio relay. Grants no access by itself. |
| `credential` | `None` or a function, sync or `async` | The function receives the account and returns the credential headers that `stackemic mcp setup` stores. With `None`, the authentication plugin issues them. |
| `transports` | One or more distinct names of the four defaults | Which transports this server serves. |
| `workspace_roots` | Directory paths, default `()` | The workspaces that HTTP callers may select. Others are ignored. |
| `mount` | Absolute prefix, not `/` | Where the HTTP server is mounted. |
| `host`, `port` | String; integer `0` to `65535` | Standalone HTTP launch only. |
| `show_banner` | `bool` or `None` | Standalone launch output. |
| `http_options`, `http_app_options`, `stdio_options` | Mappings | Forwarded to FastMCP, see below. |
| `session_state_store` | Async key-value store | Session state. Default: FastMCP's. |
| `tool_content` | `MCPToolContentPolicy` or mapping | How tool results are encoded and split. |
| `**options` | Below | FastMCP constructor options. |



`installed_auth`, `credential`, `workspace_roots` and `tool_content` are explained in
[FastMCP](../08-adapters/03-fastmcp.md).



| Mapping | Accepted keys |
| --- | --- |
| `http_options` (`run_http_async`) | `log_level`, `path`, `uvicorn_config`, `middleware`, `json_response`, `stateless_http`, `stateless`, `host_origin_protection`, `allowed_hosts`, `allowed_origins`, `sockets` |
| `http_app_options` (`http_app`) | `middleware`, `json_response`, `stateless_http`, `event_store`, `retry_interval`, `host_origin_protection`, `allowed_hosts`, `allowed_origins`, `session_idle_timeout` |
| `stdio_options` (`run_stdio_async`) | `log_level`, `stateless` |



`**options` takes these FastMCP constructor options:



| Purpose | `**options` names |
| --- | --- |
| Identity | `instructions` `version` `website_url` `icons` |
| Access and errors | `mask_error_details` `resource_security` `request_state_security` |
| Composition | `middleware` `providers` `transforms` `lifespan` |
| Schemas and lists | `dereference_schemas` `list_page_size` |
| Protocol | `tasks` `client_log_level` `experimental_capabilities` |
| Caching | `cache_ttl` `cache_scope` |



`tools`, `on_duplicate`, `strict_input_validation` and `session_state_store` cannot go
in `**options`: add your own components to the returned object. Strict validation is
always off, because Stackemic validates arguments after the auth check.

The three mappings cannot replace `transport`, `host`, `port` or `show_banner`, and
`http_app_options` has no `path`.

Streamable HTTP keeps sessions in process memory, so a restart ends them. For clients
that cannot reconnect, pass `http_app_options={"stateless_http": True}`. That transport
then has no notifications, sampling, elicitation or resource subscriptions.

### `api.webmcp.surface(...)`

A WebMCP surface gives tools to the browser. It needs `WebMCPAdapter()` and an HTTP
adapter; define it in `webmcp.py`.

```python
webmcp = api.webmcp.surface(
    "admin", endpoints=["Task.done_items"],
    extend={"Task.done_items": {"name": "ops.task.done"}},
)
```



| Parameter | Value |
| --- | --- |
| `name` | Surface name, default `"default"`. A duplicate fails. |
| `endpoints` | Omitted or empty exposes **no** tools, unlike CLI and MCP. |
| `extend` | Only `name`, `summary`, `description`, `enabled`. |
| `namespace` | Optional prefix for default tool names. |



There is no `access` or `arguments`: the tools call the generated HTTP client.

### `api.clients.client(...)`

Every application can define generated clients, with no adapter to register. Put them
in `clients.py`.

```python
browser = api.clients.client(
    "browser",
    endpoints=["Task.*", {"Task.done_items": {"name": "tasks.done"}}],
    extend={"Task.add": {"enabled": False}},
)
```

This client has one method, `TaskStack.tasks_done(...)`, and no `add`.



| Parameter | Value | Rule |
| --- | --- | --- |
| `name` | Matches `^[A-Za-z0-9._-]+$` | Default: the application name. A duplicate fails with `Client 'x' is already defined.` |
| `endpoints` | [Selection grammar](#selection-grammar) | Default: all routes. |
| `common` | The [shared dictionary](#shared-common-dictionary) | The same object as for CLI and MCP. |
| `extend` | Exact selectors to common fields | The last layer. `access` and `arguments` raise `TypeError` here. |





| Field | Effect on the client |
| --- | --- |
| `name` | Renames the method; dots and hyphens become `_`. Two equal names fail with `Client 'x' gives method 'y' of 'Owner' to two endpoints`. |
| `summary`, `description`, `tags` | Change the client artifact's text and tags. |
| `enabled=False` | No method and no endpoint entry. |
| `access`, `arguments` from `endpoints` or `common` | Ignored: the client calls HTTP with its own authorization and request shape. |



Routes, paths and endpoint IDs stay the same. Clients keep WebSocket and file routes.
Without `clients.py`, one client with the application name holds every route. See
[Client Artifact Contracts](10-client-artifacts.md) for files and frontend options.

## CLI-only handlers are not endpoint selections

A function that is not an endpoint goes in `commands`:

```python
ops = api.typer.application(
    "ops",
    endpoints=[],
    commands={"db path": {
        "handler": lambda: "tracker.db",
        "description": "Show the database file.",
        "read_only": True,
    }},
)
api.cli.main(["db", "path"], application="ops")
```

```text
tracker.db
```

A value is a callable, or a mapping with `handler` and optional `read_only`, `output`,
`description` and `tags`. The handler's docstring is the default help. Each CLI has its
own `commands`: see [Adapter output contracts](14-adapter-outputs.md).

## CLI endpoint fields

A CLI dictionary accepts the common fields and these:



| Field | Effect |
| --- | --- |
| `command` | Space-separated command path. Replaces the path from `name`, for the CLI only. |
| `group` | Category in the command catalog. The command path sets the real groups. |
| `output` | `"json"` (default), `"ndjson"`, `"text"`. |
| `run_in` | `"worker"` or `"service"`; default: the `run_in` of the application. `"service"` runs the endpoint in the runtime service. The CLI worker still parses the arguments and prints the result. See [Typer](../08-adapters/04-typer.md), "Choose the process of a command". |
| `short_help` | Short help. Default: the summary. |
| `cls`, `context_settings`, `epilog`, `options_metavar`, `rich_help_panel`, `deprecated` | Native Typer command options. |
| `hidden` | Hides the command from help. It still runs; `enabled=False` removes it. |
| `add_help_option`, `no_args_is_help` | Per command, independent of the application. |



Endpoint-level `help` is not accepted: use `description`. Inside `arguments`, the CLI
also accepts these:



| Field | Effect |
| --- | --- |
| `flags` | Flag strings such as `["--title", "-t"]`. Makes it an option. |
| `positional` | `True` makes it a positional argument. Not with `flags`. |
| `metavar`, `envvar`, `show_default`, `show_choices`, `show_envvar`, `rich_help_panel` | Help and input sources. |
| `prompt`, `confirmation_prompt`, `prompt_required`, `hide_input` | Prompting. |
| `is_flag`, `flag_value`, `count`, `allow_from_autoenv`, `case_sensitive`, `min`, `max`, `clamp` | Typer input behavior. |



These never change the argument's type or validation. `help`, `kind`, `param_decls`,
`native_options`, `parser`, `click_type`, `type`, `callback`, ready-made `typer.Option`
objects, unknown keys, duplicate flags, a flag `--output`, and these options on a
hidden argument all fail.

### Dictionary input

The next commands use the `cli.py` above and three more methods. Add them to `Task`,
with `from typing import Literal` at the top:

```python
    @GET
    def read(self, id: int) -> str:
        """Read one task title."""
        return Session.get(Task, id).title

    @POST
    def launch(self, environment: dict[str, str] | None = None) -> dict:
        """Launch with an environment."""
        return {"environment": environment}

    @GET
    def search(self, lanes: list[Literal["open", "done"]] | None = None) -> dict:
        """Search tasks."""
        return {"lanes": lanes}
```

Pass a dictionary as one quoted JSON value:

```bash
tracker task launch --environment '{"MODE":"test","REGION":"eu"}'
```

```json
{
  "environment": {
    "MODE": "test",
    "REGION": "eu"
  }
}
```



| Input | Result |
| --- | --- |
| Flag omitted | The endpoint default, a dictionary default included. |
| `--environment null` | `None`, if the annotation allows it. |
| `--environment '{}'` | An empty dictionary. |
| `--environment '{MODE'` | `invalid_cli_json` with an example of the right form. |
| `list[int]`, `list[str]` | Repeat the flag: `--ports 8000 --ports 8001`. |



This covers typed dictionaries, `Mapping` and nested dictionaries, also in lists. Keys
and values are checked before the call. Help shows `JSON`, or `TEXT|JSON` if the
annotation also accepts plain text.

### Choice input

A `Literal` of only strings, or only integers, becomes a choice. A list of it repeats:

```bash
tracker task search --lanes open --lanes done   # {"lanes": ["open", "done"]}
tracker task search --lanes late                # exit code 2
```

```text
│ Invalid value for '--lanes': Value error, 'late' is not one of 'open',   │
│ 'done'.                                                                  │
```

A mixed `Literal`, or one with booleans or `None`, stays a text option that request
validation checks. So does a union such as `int | Literal["all"]`. A nested
`list[list[Literal[...]]]` takes JSON.

## MCP endpoint fields

Each endpoint is a tool by default. Publish it as a resource or a prompt instead, or
as well. `Task.read` is one of the methods added above.

```python
mcp = api.fastmcp.server(
    endpoints=[
        "Task.add",
        {"Task.read": {"tool": True, "resource": "tracker://tasks/{id}"}},
        {"Task.done_items": {"prompt": True, "title": "Done tasks"}},
    ],
)

async with Client(mcp) as client:  # inside an async function
    print([t.name for t in await client.list_tools()])
    print([t.uri_template for t in await client.list_resource_templates()])
    print([t.name for t in await client.list_prompts()])
    print((await client.read_resource("tracker://tasks/1"))[0].text)
```

```text
['task_add', 'task_read']
['tracker://tasks/{id}', 'stackemic://tool-results/{snapshot_id}{?path,page,page_size}']
['task_done_items']
Write docs
```

The `stackemic://tool-results` template is built in: it reads pages of large results.



| Field | Value | Effect |
| --- | --- | --- |
| `resource` | URI string or component dictionary | A resource, or a template if the URI has `{argument}`. Replaces the tool. |
| `prompt` | `True` or component dictionary | A prompt. Replaces the tool. |
| `tool` | `True` or component dictionary | Keeps the tool beside a resource or prompt. `False` fails. |
| `mime_type` | Non-empty string | Resource content type. Resources only. |
| `tool_content` | Mapping | Result policy. Needs a tool. |
| `title` | String | An optional FastMCP display label. It defaults to `None`. |
| `annotations`, `icons`, `meta`, `app`, `task` | Plain dictionaries or lists | Native component metadata. |
| `output_schema` | Mapping or `None` | Omitted: inferred. `None`: disabled. |
| `run_in_thread`, `serializer`, `timeout`, `version`, `auth` | Native values | Native registration options. |



The tool already has a name and the docstring description, so set `title` only for a
different label. A keyword that the component does not support fails registration.

A component dictionary overrides the shared fields for that component only, for example
`"resource": {"uri": "tracker://tasks/{id}", "name": "task-detail"}`.



| Resource rule | Detail |
| --- | --- |
| Placeholders | Exposed argument names, after aliases; every required argument must appear. |
| Fixed resource | No required exposed arguments. |
| Defaults | A real URI still needs a value for each placeholder. |
| Streaming endpoints | Cannot be resources. |
| One per endpoint | One resource or template on each server. |



The MCP builder accepts `resource`, `prompt` and `tool`, not `role`, `roles`, `uri` or
`uri_template`. It refuses `metadata` (use `meta`), `transform_args` and `exclude_args`
(use `hidden`).

## Retry a change safely

For an endpoint that declares `idempotency`, both surfaces take a key:



| Surface | Key | More |
| --- | --- | --- |
| CLI command | `--idempotency-key` | [Typer](../08-adapters/04-typer.md) |
| MCP tool | Required argument `idempotency_key`; errors `idempotency_key_required`, `idempotency_key_conflict`, `idempotency_key_too_long` | [FastMCP](../08-adapters/03-fastmcp.md) |



On such an endpoint, a parameter named `idempotency_key` stops the definition. Rename it with
`arguments={"idempotency_key": {"name": "request_key"}}`.

## Documentation ownership and precedence

Write help once, where it belongs. Each argument gets the first description found:

```text
1. arguments[name]["description"]     (projection)
2. doc parameters on the decorator    (endpoint)
3. Args: entry in the docstring       (endpoint)
4. Annotated[...] metadata            (endpoint signature)
5. model field doc                    (the field that gives the type)
6. none
```

Above, `limit` got level 3, and `add(self, title)` got level 5: `Short task title.`
For level 5 the owners are tried in order: endpoint owner, primary model, additional
models, Factory models. The original parameter name is looked up before the alias.



| Source | Rule |
| --- | --- |
| Field description | First non-blank of column `doc`, `comment`, `Annotated` `description`. Never comments in code or the database. It changes no type, constraint or table. |
| `Args:` block | `name: text` or `name (type): text`, with indented continuation lines. The type is text only. Only this block leaves the description. |
| Bad `Args:` block | Duplicate, malformed or unknown names, `self`, `cls`, `*args`, `**kwargs` stop application construction. |
| Decorator `doc` parameters | Merge over `Args:`; they win. |
| Stack text | The class's own docstring or `__docs__` (even empty) gives `StackSpec.doc` with `summary` and `description`. Inherited framework docstrings do not count. |





| Surface | What it shows |
| --- | --- |
| CLI | Command help from summary and description; argument help. |
| CLI root and top-level groups | Stack text, only if every enabled command below has the same Stack owner and no local command. `help` or `groups` help wins. |
| Nested groups | Never Stack text. |
| MCP tools, prompts, resources | Endpoint docstring; argument descriptions in the schema. |
| OpenAPI and model schemas | Field and parameter descriptions. |
| Generated client catalogs | `StackSpec.doc`. |



Adapters read `RouteSpec.doc`, `EndpointDoc.parameters` and
`TypeInfo.parameter_descriptions`. They do not parse docstrings again.

### Server instructions

Without `instructions`, an MCP server uses the docstrings of the Stacks that own the
selected endpoints. For the application on this page, `print(mcp.instructions)` gives:

```text
Manage saved tasks.
```



| Case | `instructions` |
| --- | --- |
| One documented owner | Its text. |
| Several | One block each, in route order, headed `## <stack id>`. |
| None documented | None. |
| `instructions="..."` | Your string. |
| `instructions=None` | Disabled. |



## Access precedence

Fields apply in the order of [Shared common dictionary](#shared-common-dictionary).
For MCP, a component dictionary comes after `extend`.

```text
builder or endpoint says "required"   required
else one of them says "public"        public
else                                  the route's own auth policy
```

The endpoint value is the last layer that names `required` or `public`.
`inherit` is the default on every level. Server names,
export names, tags and transport annotations never grant access.

## Fix a definition error

Definitions fail before anything is published. Wrong types, unknown keys and unsupported
server options raise `TypeError`. Unknown selectors, invalid values and reserved options
raise `ValueError`.



| You see | Why | Do this |
| --- | --- | --- |
| `Unknown mcp endpoint selector 'done_items' in surface 'c'.` | A bare method name. | Write `Task.done_items`. |
| `Unknown mcp surface 'b' Stack or Factory selector 'Nope'.` | No such owner for `.*`. | Use the class name. |
| `Ambiguous ... selector` | A name matches several routes or owners. | Use an ID or `module.qualname`. |
| `mcp surface 'h' extend selector 'Task.done_items' is not selected.` | `extend` or `common` names another route. | Add it to `endpoints`. |
| `Duplicate mcp endpoint selector 'Task.add' in surface 'g'; ...` | Selected twice. | Keep one. |
| `mcp surface 'f' endpoint 'Task.add' has unknown option 'command'.` | A field of another adapter. | Remove it. |
| `... 'title' is native to the mcp adapter. Put it in extend.` | An adapter field in `common`. | Move it. |
| `... flag '--output' collides with the framework-owned output option.` | Reserved flag. | Choose another. |
| `FastMCP server option(s) unsupported: sampling_handler` | Not a constructor option. | Remove it. |
| `FastMCP server 'o' is already defined.` | Same name twice. | Choose another name. |
| `Typer application definitions must be completed before serving starts.` | Defined too late. | Define it at import. |
| `Clients must be defined before serving starts.` | Defined too late. | Define it in `clients.py`. |



A command that runs and fails has these exit codes:



| Exit code | Cause |
| --- | --- |
| `2` | A usage error, or status 400 or 422. Usage errors print plain text, also with `--output json`. |
| `1` | Any other failure. |
| `70` | `factory_revision_mismatch`: see [Typer](../08-adapters/04-typer.md). |



## Related guides

- [Adapter output contracts](14-adapter-outputs.md): adapter outputs and installed commands.
- [Endpoint Decorators and Autostart](03-endpoint-decorators-and-autostart.md): endpoint decorators.
- [Models and Fields](../04-basics/01-models-and-fields.md) and
  [Endpoints](../04-basics/02-endpoints.md): where documentation comes from.
