# Use developer tools

DevTools, a developer MCP server, and editor support help you work on an application. Use them
on your machine, on code that you trust.



| Tool | Looks at | Use it to |
| --- | --- | --- |
| DevTools | A running app, or its last saved view | Browse endpoints and send requests |
| `stackemic-mcp` | Source files and local runtimes | Let a coding agent inspect the project |
| VS Code, `stackemic-lsp` | Source files and the imported app | Catch mistakes while you type |



The generated application MCP ([FastMCP](../08-adapters/03-fastmcp.md)) is different: it
serves your endpoints.

## Try them on one application

```python title="app.py"
from stackemic import BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column

class Item(Stack(BaseModel)):
    __tablename__ = "items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(80), nullable=False)

    def get(self) -> list[dict]:
        """List the items."""
        return [{"title": row.title} for row in Session.query(Item).all()]

api = Stackemic(
    "shop",
    stacks=[Item],
    database=SQLite("shop.db"),
    mode="dev",
    adapters=[StarletteAdapter()],
    policy_defaults={"auth": {"enabled": False, "required": False}},
)

app = api.app
```

```toml title="pyproject.toml"
[project]
name = "shop"
version = "0.1.0"
dependencies = ["stackemic", "stackemic-starlette"]

[project.entry-points."stackemic.apps"]
shop = "stackemic.runtime.application_service.file_exports:application"
```

With a `src/<package>/` layout, the entry point is `"<package>.app:api"`. Trust the project,
so that the tools can import it:

```bash
stackemic trust add .
uv run uvicorn app:app --port 8931
curl http://127.0.0.1:8931/items     # []
```

## Browse the running app in DevTools

`stackemic setup` installs DevTools (component `devtools`). Or add it to a frontend project
(Node.js `>=24.18 <25`, npm `>=11.5.1 <12`):

```bash
npm add --save-dev @lunisticai/stackemic @lunisticai/stackemic-devtools
npm exec stackemic-devtools -- --port 5931
```

```text
Stackemic DevTools listening on http://127.0.0.1:5931
```

Open that address. The source picker reads this catalog:

```bash
curl http://127.0.0.1:5931/stackemic/projects
```

```json
{"projects":[{"source":"live","project_key":"shop","instance_id":"shop:3851521","app_name":"shop","display_name":"shop", ...}]}
```



| Option | Default | Effect |
| --- | --- | --- |
| `--host HOST` | `127.0.0.1` | Address to listen on |
| `--port PORT` | `5174` | `0` to `65535`; `0` picks a free port |
| `--allow-remote` | off | Required for a host other than `127.0.0.1`, `localhost`, or `::1`. It exposes local runtime data to the network. |
| `--help`, `--version` | | Also `-h`, `-v` |



The server answers a request only when its `Host` is a loopback name or your `--host` value,
and its `Origin`, if sent, matches. Other requests get `403` `request host or origin is not allowed`.
So to serve another machine, give `--host` the address that its browser uses, not `0.0.0.0`.

An app is **live** when its `devtools` routes are on (the default in `dev`,
[Runtime Tools and DevTools](../09-operate/09-runtime-tools.md)) and it listens on a loopback port. An in-process test client opens no port, so test runs never appear.

## Inspect a project without a running app

Stop the app and request the catalog again. The entry stays, from the view that the app saved:

```json
{"projects":[{"source":"cache","project_key":"shop","instance_id":"cache:shop", ...}]}
```



| | Live entry | Cached entry |
| --- | --- | --- |
| Listed when | The runtime answers with its own identity. One per project, the newest. | Its `devtools_view.json` is valid and the project folder exists |
| Shows | The running app | The last startup or `sync()`, with a **Cached** badge and the generation time |
| Send requests, open adapter links | Yes | No. Start the app. |



- DevTools lists each running app of your user, also an app with its own `STACKEMIC_CACHE_DIR`.
- DevTools first selects the newest live runtime.
- If the selected runtime stops answering, the sidebar shows "Project data unavailable" and DevTools
  retries. The next refresh removes the runtime.
- Reading the catalog never deletes a registration. `POST /stackemic/registrations/prune`
  deletes malformed, dead, non-loopback, and unreachable ones, and answers `{"pruned":0}` when
  there are none. Other methods get `405`.

## Find your way around DevTools



| Tab | What you see |
| --- | --- |
| **Explorer** | The node that you select in the sidebar. An endpoint has an **Overview** tab and one tab per output in `endpoint.adapter_entity_ids`. |
| **Adapters** | Each configured output: packages, setup requirements and statuses, named surfaces, entities, and the full JSON document |
| **Plugins** | Plugin states by scope (app, then each stack), `failed` and `configuration-required` first. Diagnostics with code, reason, locations, behavior, and remedy. |
| **Graph** | The whole app graph as JSON |



- In HTTP input schemas, path, query, header, and cookie values are grouped under `parameters`. A
  group is required when one of its values is required. A required body stays required.
- **Hide ready** hides `ready` states. A sidebar warning chip opens **Plugins** on a failure.
- **Adapters** lists configured outputs only. Commands that you write on the CLI's Typer app
  are labeled `origin: "native-local"` and are not HTTP endpoints.
- Adapter documents refresh at startup, on `sync()`, and on a fresh artifact read. An invalid
  one (such as `ADAPTER_DOCUMENTATION_REFERENCE`) leaves the last complete view in place.
- DevTools reads `DevtoolsViewV5` with `Topology V2`. An adapter author supplies an
  `AdapterDocumentationContribution`, which links entities through `route_endpoint_ids`.

## Let a coding agent inspect the project

`stackemic setup` installs `stackemic-mcp` and registers it as `stackemic-developer` in your
coding agents. See [Install, update, and uninstall the global tools](../01-start/02-global-tools.md). To register it by hand:

```json
{
  "mcpServers": {
    "stackemic-developer": {
      "command": "stackemic-mcp",
      "args": [
        "--project-root", "/absolute/path/to/shop",
        "--projects-root", "/absolute/path/to/other/projects"
      ]
    }
  }
}
```

The agent calls `project_explain_endpoint` with `{"endpoint_id": "Item.get"}` and reads
(shortened):

```text
ok: true
endpoint:
  id: "stack_8037f5c68a36:stack_8037f5c68a36:app.Item:get:GET:/items"
  owner: Item
  method: get
  path: app.py
  line: 13
  http_method: GET
  route: /items
diagnostics: []
```

Without `stackemic trust add`, `route` is `null` and the result carries
`STACKEMIC_METADATA_WORKSPACE_UNTRUSTED`. For a trusted project, inspection imports the app. It
never changes source, and never runs tests, endpoints, or migrations.



| Server option | Default | Effect |
| --- | --- | --- |
| `--project-root DIR` | current directory | The current project |
| `--projects-root DIR` | none | More trusted folders to scan. Repeatable. |
| `--enable-runtime-control` | off | Add the runtime start, stop, and restart tools |
| `--help`, `--version` | | Print, then exit |



Do not add `stackemic-mcp` to the application's `pyproject.toml`.

## Call the developer MCP tools

A `?` marks an optional parameter. `page` starts at 1, and `per_page` is 50 by default and at
most 100.



| Tool | Parameters | Returns |
| --- | --- | --- |
| `projects_list` | `page?`, `per_page?`, `query?` | Configured projects |
| `projects_get` | `project_id` | One project |
| `project_inspect` | `project_id?`, `paths?` | Summary, graph, diagnostics, evidence |
| `project_validate` | `project_id?`, `paths?` | The same, with `valid` |
| `project_explain_endpoint` | `endpoint_id`, `project_id?`, `paths?` | One endpoint, by `Owner.method` or full ID |
| `project_graph_page` | `kind`, `project_id?`, `page?`, `per_page?`, `query?`, `path_prefix?`, `revision?`, `paths?` | One page of one kind |
| `project_graph_search` | `query`, `kinds?`, then as above without `kind` | Matches across kinds |
| `project_graph_item` | `kind`, `item_id`, `project_id?`, `revision?`, `paths?` | One item |
| `runtime_apps` | none | Installed, workspace, known, and launchable names |
| `runtime_instances` | `page?`, `per_page?`, `query?` | Runtimes |
| `runtime_status` | `app_name` | State, process ID, last error |
| `runtime_logs` | `app_name`, `limit?` (200, `1` to `500`), `cursor?`, `query?`, `level?`, `since?`, `until?`, `request_id?`, `logger?`, `runtime_generation?`, `project_id?`, `project_key?` | Log records |
| `runtime_debug` | `app_name` | Status, startup error, logs, instances |
| `runtime_start` | `app_name` | Starts the app |
| `runtime_stop` | `app_name`, `timeout_seconds?` (30) | Stops the app |
| `runtime_restart` | `app_name`, `timeout_seconds?` (30) | Restarts the app |



- `kind` is one of `applications`, `models`, `endpoints`, `stacks`, `plugins`, `diagnostics`,
  `evidence`.
- Omit `project_id` for the `--project-root` project.
- A project scan skips hidden folders, virtual environments, `__pycache__`, `node_modules`,
  `build`, `dist`, and `trees`. Name a file in `paths` to read it from a skipped folder.
- `runtime_instances` lists only processes that run now.
- `runtime_start`, `runtime_stop`, and `runtime_restart` exist only with
  `--enable-runtime-control`.
- Pass the `revision` of a result to fail instead of paging through changed sources.
- Logs redact credentials, tokens, passwords, secrets, authorization values, and database URLs.
  A cursor lasts for one server session, until the log is rotated or truncated.

Resources give the graph as `stackemic://project/graph` and `.../graph/manifest` (counts per
kind), both also with `/{project_id}`. `stackemic://tool-results/{snapshot_id}` reads a stored
tool result by `path`, `page`, and `page_size`.

## Start and stop an app from the agent

Without `--enable-runtime-control`, the agent sees the inspection tools only. Add the option to
the `args` of the server to get `runtime_start`, `runtime_stop`, and `runtime_restart`.

- `runtime_start` runs a trusted project with its `.venv`, or else with
  `uv run --no-sync`. It never installs dependencies.
- For a project that is not trusted, add it with `stackemic trust add PATH`. When only the
  developer server is installed, the error message gives the complete command.
- Status, logs, debug, stop, and restart use the profile of that environment, so they reach the
  same runtime.
- A runtime is identified by application name, OS account, and runtime profile.
  `STACKEMIC_RUNTIME_PROFILE` overrides the profile.
- An app known only from the runtime cache can be observed and stopped, even when unreachable
  (`ACTIVE_UNREACHABLE`), but not started.

## Catch mistakes in your editor

Install the **Stackemic** VS Code extension, `stackemic.stackemic` (with `stackemic setup`, or **Extensions: Install
from VSIX...** with a `.vsix` from a release you trust). Grant Workspace Trust, then misspell an
option:

```python
@GET(auht=False)  # in Item; also import GET from stackemic
def get(self) -> list[dict]: ...
```

The editor underlines it. `project_validate` reports the same diagnostic:

```text
STACKEMIC_DECORATOR_OPTION_UNKNOWN (error, app.py line 13)
GET has no option `auht`. Options: audit, auth, autostart, autostart_scope,
cache_ttl, deprecated, ...
```



| You get | Content |
| --- | --- |
| Line-end hints | A stack's table, route base, and endpoints; field constraints; an endpoint's full path; a `Session` call's table; the app's stacks; each parameter's role and type |
| Hover | Details of a stack, endpoint, field, or the app. A private, `@watch`, `@job`, or `@network` method shows its kind and its files, queue, or lease, and no route. |
| Completion | `self` members in every method kind; HTTP decorators, `watch`, `job`, `network`; keys of `endpoints`, `common`, and `extend` dictionaries |
| Diagnostics | Errors in method contracts and more, such as `STACKEMIC_METHOD_EXTERNAL_PARAM_ANY_FORBIDDEN`. See [Read editor diagnostics](14-editor-diagnostics.md). |
| Highlighting | Stack, endpoint, field, and `Session` names; Field-backed endpoint parameters and external endpoint parameters |
| Symbols | Outline and workspace search name an endpoint `POST /api/items` |



Go to definition, find references, and signature help are not provided. `staticmethod`,
`classmethod`, property, and `_name` methods get no endpoint diagnostics.

The extension imports the app of the `stackemic.apps` entry point, with the project `.venv`
found from the project root up to the repository root. Without a loaded app there are no route
hints, and source-only diagnostics continue.

## Set up the VS Code extension

With `stackemic.enabled = auto`, the server starts when a `pyproject.toml` declares Stackemic
(`stackemic`, a `stackemic-*` distribution, or `[tool.stackemic]`), or a metadata source is set.

- It looks in the folder and two levels down, so `backend/pyproject.toml` works. The
  shallowest match wins. Hidden folders, `node_modules`, virtual environments, build output,
  and `trees` are skipped.
- Each folder of a multi-root workspace gets its own server.
- The server lives in an environment that the extension owns. Do not add `stackemic-lsp` to
  your project. A system Python without `ensurepip` works.
- A plugin whose `plugin.json` declares `stackemic_orbit` is its own application.



| Setting (`stackemic.`) | Default | Effect |
| --- | --- | --- |
| `enabled` | `auto` | `auto`, `on`, or `off` |
| `metadata.module` | `""` | Module of the app, such as `shop.app`. Empty: found from the entry point. |
| `metadata.symbol` | `app` | Name of the `Stackemic` object when `metadata.module` is set. In `app.py` above it is `api`. |
| `metadata.importPaths` | `[]` | Import roots, such as `src` |
| `metadata.artifactsPath` | `""` | Folder (not the file) that holds `stackemic.artifacts.json` |
| `metadata.python` | `""` | Interpreter that imports the app. Empty: the project `.venv`. |
| `metadata.timeoutMs` | `10000` | Maximum load time |
| `server.bootstrapPython` | `""` | Python that creates the server environment; must match the VSIX |
| `lsp.args` | `[]` | Extra server arguments, for troubleshooting |



The full name of a setting has the prefix, as in `stackemic.metadata.module`.



| Command (prefix `Stackemic:`) | Use |
| --- | --- |
| `Show Workspace Status`, `Show Output` | See why the server runs or not; read its log |
| `Restart Language Server`, `Enable for This Workspace` | Restart it; turn it on |
| `Open Routes Explorer`, `Open Route Source` | List routes; jump to the code |
| `Explain Endpoint` | With the cursor in an endpoint |
| `Show Metadata Snapshot`, `Refresh Metadata` | See the loaded metadata; import the app again |
| `Open Application Configuration`, `Open Workspace Settings` | See the app's configuration; edit the settings |



The Stackemic activity bar has a **Workspace** view and a **Routes** view.

## Use another editor

Install `stackemic-lsp` with `stackemic setup` (component `lsp`). Your editor's LSP client starts it:

```bash
stackemic-lsp --project-root /path/to/shop --workspace-trusted
```



| Option | Default | Effect |
| --- | --- | --- |
| `--stdio` | | The only transport |
| `--project-root DIR` | current directory | Project to analyze |
| `--workspace-trusted` | off | Allow importing the project. `stackemic trust add` does too. |
| `--metadata.*` | as the settings | `module`, `symbol`, `importPath` (repeatable), `timeoutMs`, `artifactsPath`, and `python`, as in the table above |
| `--help`, `--version` | | Print, then exit |



It offers the features above, code actions, and `stackemic.*` commands: `showRoutes`, `showStackemicConfig`,
`explainEndpoint`, `showMetadataSnapshot`, `refreshMetadata`.

## Fix common problems



| You see | Why | Do this |
| --- | --- | --- |
| `non-loopback host requires --allow-remote` (exit `2`) | `--host` is not loopback | Keep loopback, or add `--allow-remote` |
| A `STACKEMIC_METADATA_*` code | The app graph did not load | See [Read editor diagnostics](14-editor-diagnostics.md) |
| `runtime_app_unknown` (404) | No app has that name | Call `runtime_apps` |
| `runtime_app_not_launchable` (409) | Declared twice, or known only from the cache | Keep one declaration in one trusted project |
| `STACKEMIC_MCP_ENDPOINT_NOT_FOUND`, `..._AMBIGUOUS` | No endpoint, or several, match `Owner.method` | Search, or use a listed ID |
| Extension setup error with **Retry** | The server environment failed | Fix what the message says, then **Retry** |



To run the developer server from a source checkout, use the checkout environment. Keep your own
project as `--project-root`:

```bash
uv run --project /path/to/Stackemic stackemic-mcp \
  --project-root /absolute/path/to/shop
```

See [Install from a source checkout](../01-start/03-install-from-source-checkout.md).

## Related guides

[Publish endpoints through adapters](../03-guides/02-publish-endpoints.md) adds adapter outputs.
[Runtime Tools and DevTools](../09-operate/09-runtime-tools.md) sets which profiles enable DevTools.
