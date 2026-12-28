# Adapter output contracts

An adapter publishes your endpoints on one surface: HTTP, MCP, terminal, Swagger UI or browser tools.
This page tells you which adapters combine, what each one adds, and how to install the result.
For the concept, see [Adapters](../06-capabilities/01-adapters.md).

## The Stackemic graph is the source

Adapters do not discover endpoints. Every output reads the same graph of routes, types,
docstrings and policies.

```text
                        ┌─▶ primary output   starlette or fastapi   HTTP
 Stacks ─▶ route graph ─┼─▶ server output    fastmcp, cli
                        ├─▶ mount output     swagger
                        └─▶ client output    webmcp, clients
```

Each endpoint has one logical graph identity: route ID, owner, method, documentation, annotations,
defaults and policies. A native display name, such as the MCP tool `user_list`, is how one surface
shows it. A projection dictionary changes one field on one surface:
[Endpoint projections](13-endpoint-projections.md).

## The default Starlette adapter

Without `adapters=`, the application gets one HTTP output (Starlette) and the built-in `clients`
output.

```python title="app.py"
from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column

class User(Stack(BaseModel)):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))

    @POST("", auth=False)
    def create(self, name: str):
        user = User(name=name)
        Session.add(user)
        Session.commit()
        return user

    @GET("", auth=False)
    def list(self):
        return Session.query(User).order_by(User.id).all()

api = Stackemic("users-api", stacks=[User], database=SQLite(), prefix="/api", mode="dev")
app = api.app
```

```python title="call.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import api

with LifespanTestClient(api.app) as client:
    created = client.post("/api/users", json={"name": "Ada"})
    print(created.status_code, created.json()["name"])
    print([user["name"] for user in client.get("/api/users").json()])

print(list(api.outputs))
```

```text title="python call.py"
201 Ada
['Ada']
['starlette', 'clients']
```

The default primary ASGI adapter output is discovered from adapter package entry points.
`api.app` is its ASGI application.

## Choose the outputs



| Adapter | `output_kind` | `api.outputs` key | Install |
| --- | --- | --- | --- |
| `StarletteAdapter()` (default) | `asgi` | `starlette` | `stackemic[starlette]` |
| `FastAPIAdapter()` | `asgi` | `fastapi` | `stackemic[fastapi]` |
| `FastMCPAdapter()` | `server` | `fastmcp` | `stackemic[mcp]` |
| `TyperAdapter()` | `server` | `cli` | `stackemic-cli` |
| `SwaggerAdapter()` | `mount` | `swagger` | `stackemic-swagger` |
| `WebMCPAdapter()` | `client` | `webmcp` | `stackemic-webmcp` |
| built in | `client` | `clients` | nothing |



Import each class from `stackemic.adapters.<name>`: `starlette`, `fastapi`, `fastmcp`, `cli`,
`swagger` or `webmcp`. Plain `stackemic` installs no HTTP adapter.

In adapter code, `output_kind = "asgi"` for the primary output marks the one HTTP application.
`"server"`, `"mount"`, and `"client"` are secondary outputs; a client output only adds artifacts.

A list takes at most one `asgi` adapter, which becomes `api.app`. An explicit list replaces the
default, so name your HTTP adapter in it.



| Argument | `list(api.outputs)` |
| --- | --- |
| `adapters=` omitted | `['starlette', 'clients']` |
| `adapters=[FastAPIAdapter()]` | `['fastapi', 'clients']` |
| `adapters=[FastAPIAdapter(), FastMCPAdapter()]` | `['fastapi', 'fastmcp', 'clients']` |
| `adapters=[StarletteAdapter(), SwaggerAdapter()]` | `['starlette', 'swagger', 'clients']` |
| `adapters=[FastMCPAdapter()]` | `['runtime', 'fastmcp', 'clients']` |



## Serve MCP without HTTP routes

An explicit server-only or mount-only list falls back to core's internal `runtime` ASGI host.
That host runs the lifespan and the mounts, but it does not publish model HTTP routes.

```python title="app.py (the last lines)"
from stackemic.adapters.fastmcp import FastMCPAdapter

api = Stackemic("users-api", stacks=[User], database=SQLite(), prefix="/api", mode="dev",
                adapters=[FastMCPAdapter()])
api.fastmcp.server("default", endpoints="User.list", access="public")
```

```python title="call.py"
import asyncio

from stackemic.tooling.testing.helpers import LifespanTestClient

from app import api

async def tool_names():
    async with api.mcp.client("default") as agent:
        return [tool.name for tool in await agent.list_tools()]

with LifespanTestClient(api.app) as client:
    print(client.post("/api/users", json={"name": "Ada"}).status_code)
    print(asyncio.run(tool_names()))
print(list(api.outputs))
```

```text title="python call.py"
404
['user_list']
['runtime', 'fastmcp', 'clients']
```

To keep the HTTP routes, pass `[StarletteAdapter(), FastMCPAdapter()]`.

## Add Swagger UI

Swagger mounts its page beside the HTTP routes. It is a development tool: `mode="dev"` turns it on
for loopback requests. It serves `/_stackemic/swagger/` and
`/_stackemic/swagger/openapi.json`; in production both answer `404`. The packaged UI files are
placeholders, so the page stays blank in a browser: load `openapi.json` in your OpenAPI tool.

```python title="app.py (the last lines)"
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.swagger import SwaggerAdapter
from stackemic.tooling.testing.helpers import LifespanTestClient

api = Stackemic("users-api", stacks=[User], database=SQLite(), prefix="/api", mode="dev",
                adapters=[StarletteAdapter(), SwaggerAdapter(target_base_url="https://api.example.test")])

with LifespanTestClient(api.app) as client:
    document = client.get("/_stackemic/swagger/openapi.json").json()
    print(document["servers"])
    print(list(document["paths"]))
```

```text
[{'url': 'https://api.example.test'}]
['/api/users']
```



| `SwaggerAdapter` option | Default | Effect |
| --- | --- | --- |
| `mount_path` | `"/_stackemic/swagger"` | Where the page is served. Absolute, and not `/`. |
| `target_base_url` | `None` | Public base URL that the specification names, for example behind a proxy. |
| `title` | `None` | Page title. `None` gives `<app name> API`. |



More in [Swagger](../08-adapters/05-swagger.md).

## Give a browser agent tools

`WebMCPAdapter` turns selected routes into client files. `@lunisticai/stackemic-webmcp` registers them with the
browser's `document.modelContext` and calls them over the generated HTTP client.

```python title="app.py (the last lines)"
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.webmcp import WebMCPAdapter

api = Stackemic("users-api", stacks=[User], database=SQLite(), prefix="/api", mode="dev",
                adapters=[StarletteAdapter(), WebMCPAdapter()])
```

```python title="webmcp.py"
from app import api

webmcp = api.webmcp.surface("public", endpoints=["User.list"])
```

- A surface is an allowlist. Without `endpoints`, or with `[]`, it exposes no tool.
- The browser uses the HTTP adapter's authentication and endpoint policies.
- Stackemic loads the `webmcp.py` next to `app.py` before it writes the client files, also on
  `api.sync()`. Do not import it yourself.
- An installed application also declares each surface as a `stackemic.adapter-applications`
  entry (see [Project layout](#project-layout)).

All options are in [WebMCP](../08-adapters/06-webmcp.md).

## Read the outputs from Python



| Name | What you get |
| --- | --- |
| `api.app` | The ASGI application of the primary output |
| `api.outputs["fastmcp"]` | One output, by key |
| `api.adapter_contexts` | The `AdapterContext` of each output, by key |
| `api.fastmcp`, `api.typer`, `api.webmcp`, `api.clients` | The builder of that output |
| `api.mcp.client("support")` | An in-process MCP client of a named server |
| `api.cli.main([...])` | Runs a CLI command and returns its exit status |



`api` is your `Stackemic` object. Code that names it `runtime` or `app` reads `runtime.outputs`,
`runtime.adapter_contexts` and `app.mcp`. FastMCP does not own application lifecycle.

## Export CLI and MCP objects

Application packages do not need process wrappers or lifecycle code. Modules next to `app.py`
export native objects. They import `api` and never build a second `Stackemic`.

```python title="cli.py"
from app import api

cli = api.typer.application()
```

```python title="mcp.py"
from app import api

support = api.fastmcp.server("support")
```

A builder without a name takes the application name. Without `endpoints`, it publishes every
managed route. CLI and MCP refuse WebSocket routes; selector forms are in
[Endpoint projections](13-endpoint-projections.md).

The launchers join one persistent runtime for each application name and OS account. HTTP, CLI and
MCP share that one process, from any repository. The caller's directory and MCP roots are request
context only.

```text
 CLI launcher ──────────┐
 MCP stdio relay ───────┼─▶ one runtime process ─▶ app.py, cli.py, mcp.py
 <app>-serve (HTTP) ────┘
```

More in
[FastMCP](../08-adapters/03-fastmcp.md) and [Typer](../08-adapters/04-typer.md).

## Add terminal-only commands

Use `commands=` for terminal work that is not an endpoint, such as a local setting.

```python title="settings.py"
from stackemic.adapters.cli import current_cli_workspace

def configure(value: str) -> str:
    """Save the local setting."""
    (current_cli_workspace() / "setting.txt").write_text(value, encoding="utf-8")
    return "Setting saved."

def show() -> str:
    """Show the local setting."""
    return (current_cli_workspace() / "setting.txt").read_text(encoding="utf-8")
```

In `app.py`, replace the last lines:

```python title="app.py"
from stackemic.adapters.cli import TyperAdapter

api = Stackemic("users-api", stacks=[User], database=SQLite(), prefix="/api", mode="dev",
                adapters=[TyperAdapter()])
```

```python title="cli.py"
from app import api
from settings import configure, show

cli = api.typer.application(
    commands={"configure": configure, "show": {"handler": show, "read_only": True}}
)
```

```python title="cli_demo.py"
from cli import api

api.cli.main(["configure", "blue"])
api.cli.main(["show"])
```

```text title="python cli_demo.py"
Setting saved.
blue
```

These commands use the CLI workspace and the application lifespan, but they do not
become Stack endpoints, HTTP routes, or MCP tools. The `endpoints=` selector does not choose them.

In an installed application, ship `settings.py` as an importable module. Users then run
`users-api configure blue`. With several CLI
exports, each has its own `commands`, and every command needs `--application NAME`, also for the
default export. `stackemic cli run` cannot select one.

A command path has segments that match `[a-z0-9][a-z0-9-]*`, separated by one space. The value is a
function, or a dictionary with these keys.



| Key | Default | Effect |
| --- | --- | --- |
| `handler` | required | The function. `async def` works. |
| `read_only` | `False` | Set it only if the command cannot write. The name is not checked. |
| `output` | `"json"` | `json`, `ndjson` or `text`. A returned string prints as text. |
| `description` | the docstring | Help text. |
| `tags` | `()` | List or tuple of strings. |



Handlers cannot take positional-only parameters, `*args` or `**kwargs`. Return
`CliCommandResult(data, exit_code)` from `stackemic.adapters.cli` to set the exit status. A wrong
declaration, or a path that a route command already has, fails before publication.

## Environment of installed commands

A CLI command sees the environment of the process that ran it, also when another caller started the
runtime. Variables that start with `STACKEMIC_` keep the runtime values.



| Code | Runs in | Environment |
| --- | --- | --- |
| Installed CLI command | CLI worker | The caller, with the runtime `STACKEMIC_*` values |
| Endpoint of an installed CLI command with `run_in="service"` | Application runtime | The runtime |
| MCP tool, HTTP endpoint, job, lifecycle hook | Application runtime | The runtime |



The runtime environment is that of the process that started it, or the registered environment of a
runtime service profile. Module code runs when a worker starts, so read a caller variable inside the
command. A request carries at most 1 MiB of variables; a larger environment fails.

## Project layout

The application root holds `access.py`, `app.py`, `cli.py` and `mcp.py`. The flat layout is the
default; `stackemic init --layout src` creates the other one.

```text
flat layout                 src layout
  pyproject.toml              pyproject.toml
  access.py                   src/tracker/__init__.py
  app.py                      src/tracker/access.py
  cli.py                      src/tracker/app.py
  mcp.py                      src/tracker/cli.py
  settings.py                 src/tracker/mcp.py
                              src/tracker/domains/items/stack.py
```



| | Flat layout | Src layout |
| --- | --- | --- |
| Application root | The project root | `src/<package>/` |
| Application code | Flat modules next to `app.py` | Modules and folders of the package |
| Entry-point values | One file loader for all | `<package>.app:api`, `<package>.cli:cli` |
| Wheel tables | `include`, `sources`, `dev-mode-dirs` | `packages` |
| Editable install | Root modules stay off `sys.path` | The package is importable |



A new module needs no manifest change in either layout. In the src layout, the project root holds no
interface module and no forwarding module.

```toml title="pyproject.toml (flat layout)"
[project.entry-points."stackemic.apps"]
tracker = "stackemic.runtime.application_service.file_exports:application"

[project.entry-points."stackemic.adapter-applications"]
"7-tracker.cli" = "stackemic.runtime.application_service.file_exports:adapter_application"
"7-tracker.mcp.support" = "stackemic.runtime.application_service.file_exports:adapter_application"

[tool.hatch.build.targets.wheel]
include = ["/*.py"]
dev-mode-dirs = ["_stackemic_applications"]

[tool.hatch.build.targets.wheel.sources]
"" = "_stackemic_applications/c25f8881382cdc6c3b5ed88c2cc25c53c7b5d4989a6fd52a469b8768fb4f8416"
```

The last path holds the SHA-256 key of the distribution name and application name.
`application_payload_key` in `stackemic.runtime.application_service.file_exports` computes it.
`dev-mode-dirs` names a folder that does not exist, so an editable install keeps the root private.

```toml title="pyproject.toml (src layout)"
[project.entry-points."stackemic.apps"]
tracker = "tracker.app:api"

[project.entry-points."stackemic.adapter-applications"]
"7-tracker.cli" = "tracker.cli:cli"
"7-tracker.mcp.support" = "tracker.mcp:support"

[tool.hatch.build.targets.wheel]
packages = ["src/tracker"]
```

An adapter entry name is `<owner-length>-<owner>.<interface>[.<export>]`; 7 is the length of
`tracker`. The export is the Python variable to load, by default the interface name. It grants no
access and names no role.

Python also puts a flat project root on `sys.path` for `python -c` and pytest. `stackemic-core`
then makes a plain `import mcp` or `import cli` skip the root file of an editable application, so
you get the MCP SDK. `python -S` turns this protection off.



| Refused layout | Checked by |
| --- | --- |
| A flat module imports a folder of the project root: use `domain.py`, or the src layout | Loader, `tool install`, `tool upgrade` |
| A root interface module imports `src/<name>`: move the interface modules into it | Loader, `tool install`, `tool upgrade` |
| A src entry value names another package, interface or export | Loader, `tool install`, `tool upgrade` |
| A shipped module imports a root module that the payload lacks | `tool install`, `tool upgrade` |
| A payload file or package interface module is missing (the error names it) | `tool install`, `tool upgrade` |
| A src module file does not belong to the declaring distribution | Loader |



## Install an application as a tool

The project needs `pyproject.toml`, a `stackemic.apps` entry, a console script, and its adapter
packages in the dependencies. With workspace or Git sources, run `uv sync --locked` first.

```bash
stackemic trust add .           # plan needs a trusted project
stackemic tool plan .           # app name, scripts and surfaces; installs nothing
stackemic tool install .        # one isolated uv tool with every script of the wheel
stackemic tool list
stackemic tool doctor shop      # exports, scripts, dependencies, payload
stackemic tool upgrade shop     # rebuild from the recorded source project
stackemic tool uninstall shop   # remove the tool and its recorded wheels
```

```text
build wheel ─▶ check ─▶ uv tool install ─▶ probe inside the tool ─▶ record
                                           fails: a new tool is removed
```



| Step | Rule |
| --- | --- |
| Lock file | The tool gets the locked dependency graph, with extras and pinned Git sources. |
| Local sources | Built into wheels. Each needs a `pyproject.toml` and is not the application itself. A source whose environment marker is false is not built. |
| Other packages | They come from a package index or the uv cache. Git sources need credentials. |
| Build | Each wheel comes from an sdist unpacked in a clean folder, so a stale `build/` folder or a deleted module never ships. |
| Checks | Python syntax, script collisions, dependencies, payload hashes, native exports. No lifespan starts and no agent setting changes. |
| Records | Kept beside the uv tool folder, so `uv tool list` still works. |



`stackemic tool cli install .` and `stackemic tool mcp install . --server support` also publish the whole wheel. If the
same app, version, project and wheel are installed, they verify that surface and keep the tool.
`--server` takes the registered server name; omit it only when there is one MCP export.

Optional dependency groups need `--extra`, once for each group. The extra must be in
`[project.optional-dependencies]`, and `upgrade` keeps it. To change the selection, uninstall and
install again. Without `--extra`, the tool has none of those dependencies, so import a heavy
dependency only in the code that uses it.

```bash
stackemic tool install . --extra gpu --extra logs
```

`upgrade` first probes the installed tool. If the new install or its probe fails, it restores the
previous wheel with its extras and probes it again. Git sources and external wheel files must stay
reachable for that rollback.



| You see | Why | Do this |
| --- | --- | --- |
| `project <path> is not trusted` | `plan`, `install` and `upgrade` import project code | `stackemic trust add <path>` |
| `Project declares no extra <name>` | `--extra` names an unknown group | Use a declared one |
| `Installed app identity, source, or version differs; use tool upgrade.` | The app is installed from another state | `stackemic tool upgrade <app>` |
| `probe protocol differs`, or `upgrade` names another probe protocol | The tool holds an incompatible Stackemic version | `tool uninstall <app>`, then `tool install <project>` with its `--extra` options |
| `private payload hash differs from built wheel`, or `probe unavailable` | The installed probe refused the tool | Check sources, lock file and dependencies, then retry |
| `previous wheel restored; restored install not verified` | Both probes failed | Read both reasons in the error |
| A dependency cannot resolve | Lock file, path, Git access or version | The error names the missing package when uv gives it; it never prints raw uv output |



A failed install never replaces another tool. A uv tool that Stackemic did not record cannot be
upgraded or uninstalled this way.

## Run an installed application

Each command needs the matching adapter output in the app.



| Command | Does |
| --- | --- |
| `stackemic tool cli commands shop` | List the CLI commands as JSON |
| `stackemic tool cli run shop -- items list` | Run one command |
| `stackemic tool cli help shop items` | Show its help |
| `stackemic tool http serve shop [--host 127.0.0.1] [--port 8000]` | Serve the HTTP output |
| `stackemic tool http routes shop` | Print the HTTP routes |
| `stackemic tool http check shop` | Start the runtime and report `shop: ready` |
| `stackemic tool swagger url shop` | Print the Swagger mount path |
| `stackemic tool swagger open shop` | Open it in a browser (blank page); needs a running server |
| `stackemic cli run shop -- items list` | Run a command; starts the runtime if needed |
| `stackemic cli commands shop [--json]` | List the CLI commands |
| `stackemic launch shop cli -- items list` | Run the generated CLI |
| `stackemic launch shop mcp [--server support]` | Run MCP; `--server` is required with several servers |
| `stackemic launch shop asgi [--host 127.0.0.1] [--port 8000]` | Open a public port on the shared runtime |
| `shop-serve [APP] [--app NAME] [--host H] [--port P]` | Installed HTTP script; the app defaults to the script name without `-serve` |



The `stackemic mcp` commands are in [Connect a coding agent](#connect-a-coding-agent) and
[FastMCP](../08-adapters/03-fastmcp.md). If another installation of the app runs the shared
runtime, `launch` hands the call to it and says so on stderr. The installed `shop` and `shop-mcp --server support` scripts also work directly.

## Connect a coding agent

```bash
stackemic mcp setup shop                   # credentials, plan, one entry for each server
stackemic mcp remove shop                  # entries, credential files, stored environment path
stackemic mcp config shop --host claude    # print the entries, write nothing
```

With `APP`, the command acts on the installed app. Without it, it acts on each application of
the project in this folder.



| Option | Commands | Effect |
| --- | --- | --- |
| `--agents IDS` | `setup` | Exactly these agents. Default: the agents that have the entries, else the installed agents. |
| `--user ACCOUNT` | `setup` | The account that the agents act as. Default: the only active user. |
| `--renew` | `setup` | Replace each credential |
| `--environment-file PATH` | `setup` | A private `KEY=VALUE` file that the app reads at each start |
| `--no-environment-file` | `setup` | Forget that file |
| `--url BASE_URL` | `setup`, `config` | HTTP entries of a deployed application |
| `--profile NAME` | `setup`, `config` | Supervised runtime profile of the installed app |
| `--yes`, `--dry-run`, `--json` | `setup`, `remove` | Apply without questions, change nothing, or print one JSON object |



- **Removal:** `mcp remove` deletes the credential file, but a copy of the token stays valid. The
  command says so, and `mcp remove --json` gives that text in `notes`.
- **Names:** an entry is `<app>-<server>`, with `-dev` for a checkout. An installed app and its
  checkout can both be registered.
- **Credential file:** `mcp-credentials/<owner>/<runtime home>/<server>.json` in the Stackemic
  user data folder (`~/.local/share/stackemic` on Linux), mode 600 in a folder with mode 700.
  The entry holds its path, never the token.
- **Ownership:** `remove` takes out only the entries of that application. An entry with the same
  name and command is taken over. An entry that Stackemic did not write stops the command and stays.



| Exit code | Meaning |
| --- | --- |
| `0` | Done, or nothing to change |
| `1` | The application or an agent stopped the plan, for example several active users and no `--user` |
| `2` | Wrong input, an unknown app, or a cancelled run |





| `--host` | Agent | Entry shape |
| --- | --- | --- |
| `claude` | Claude Code | `mcpServers.<name>`: `type`, `command`, `args`, `env` |
| `codex` | Codex | one TOML table per server in `config.toml`: `command`, `args`, `env` |
| `opencode` | OpenCode | `mcp.servers.<name>`: `type: local`, `command` list, `environment` |
| `pi` | Pi | `mcpServers.<name>`: `command`, `args`, `env` |
| `cursor` | Cursor | `mcpServers.<name>`: `command`, `args`, `env` |
| `copilot` | GitHub Copilot (VS Code) | `mcpServers.<name>`: `type`, `command`, `args`, `env` |
| `antigravity` | Antigravity | `mcpServers.<name>`: `command`, `args`, `env` |
| `kiro` | Kiro | `mcpServers.<name>`: `command`, `args`, `env` |
| `devin` | Devin (Windsurf) | `mcpServers.<name>`: `command`, `args`, `env` |
| `cline` | Cline CLI | `mcpServers.<name>`: `command`, `args`, `env` |
| `junie` | Junie | `mcpServers.<name>`: `command`, `args`, `env` |
| `amp` | Amp | `amp.mcpServers.<name>` in `settings.json`: `command`, `args`, `env` |
| `zed` | Zed | `context_servers.<name>` in `settings.json`: `command`, `args`, `env` |



The stdio relay forwards JSON-RPC to the runtime. It resolves a new runtime target only when the
runtime refuses the current one, and refreshes only the private runtime-control token.
Caller-supplied application credentials stay unchanged. If the server disappears or its
authentication contract changes, reconnection fails.

## Write your own adapter

Subclass `Adapter` from `stackemic.adapters.sdk`, set `name` and `output_kind`, and return an
`AdapterBuildResult` from `build(ctx)`. It must include an `AdapterDocumentationContribution`.

- The contribution links its entries to endpoints through `route_endpoint_ids`. An unknown route
  fails with `ADAPTER_DOCUMENTATION_REFERENCE`.
- DevTools reads `DevtoolsViewV5` with `Topology V2`. Its ETag ignores `generated_at`.
- The catalog does not probe the environment. A requirement that it cannot prove is `unknown`.

- Contract, every `AdapterContext` field, and documentation records:
  [Extension SDK reference](../../developer/02-extensions/02-sdk-reference.md).
- What DevTools shows for each output: [Use developer tools](../06-capabilities/13-developer-tools.md).

## Wiring errors



| You see | Why | Do this |
| --- | --- | --- |
| `Only one ASGI adapter is supported; ...` | Two `asgi` adapters | Keep one |
| `Duplicate adapter name 'fastmcp' in ...` | One adapter twice | List it once |
| `adapters=[]) must not be empty; ...` | Empty list | Omit `adapters=` |
| `Unknown adapter 'nope'.` | No adapter has that name | Pass an adapter instance |
| `Adapter must be an instance of the SDK Adapter base class.` | A class or another object | Pass `StarletteAdapter()` |
| `No default ASGI adapter is installed. ...` | No HTTP adapter package | Install `stackemic[starlette]` |
| `Vector backends are not transport adapters; ...` | A vector backend in `adapters=` | Pass it as `vectors=` |
| `Adapter name 'clients' is reserved for generated clients.` | Your adapter uses that name | Rename it |
| `WebMCP browser tools require an HTTP adapter with model routes.` | `surface(...)` without HTTP | Add an HTTP adapter |
| `TypeError` that names an output, at startup | A refreshable Factory, and an adapter without refresh support | See [Factories and Artefacts](../05-composition/05-factories.md) |



An adapter failure never falls back to raw routes or a second runtime. `Stackemic(...)` is the only
application entry point.

## Next steps

- Publish step by step: [Publish endpoints through adapters](../03-guides/02-publish-endpoints.md)
- Combine several applications: [Application Composition](../05-composition/06-application-composition.md)
