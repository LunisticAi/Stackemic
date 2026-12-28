# Read editor diagnostics

The Stackemic language server checks your code while you type. When you save, it also compares
the code with the loaded app. Each problem links to its code on this page.

This file has three errors:

```python title="mascots.py"
from stackemic import BaseModel, GET, POST, Stack

class Mascots(Stack(BaseModel)):
    __tablename__ = "mascots"

    name: str

    @GET("{mascot_id}/frames")
    def frames(self) -> list[BaseModel]:
        return []

    @POST
    def create(name) -> BaseModel:
        return None

    @GET(route="everything")
    def everything(self) -> list[BaseModel]:
        return []
```

The editor underlines `{mascot_id}`, `create`, and `route`. The hook that coding agents run
after an edit prints the same problems in a terminal:

```bash
echo '{"tool_name":"write","tool_input":{"path":"mascots.py"}}' |
  python -m stackemic.tooling.agent_hook opencode-post-tool-use
```

The reply is JSON. Its `diagnostics` text reads as follows, with the list of options cut:

```text
Stackemic diagnostics after editing mascots.py:
- ERROR STACKEMIC_DECORATOR_OPTION_UNKNOWN mascots.py:17:10: GET has no
  option `route`. Pass the path first: @GET("everything"). Options: ...
- ERROR STACKEMIC_ROUTE_PARAM_MISSING mascots.py:9:11: The path has
  {mascot_id}, but frames() has no mascot_id parameter.
- ERROR STACKEMIC_ENDPOINT_SELF_REQUIRED mascots.py:14:9: create() needs self
  as its first parameter: Stackemic passes the endpoint context there.
```

## Read a problem



| Severity | Meaning |
| --- | --- |
| Error | The app fails at import, startup, or request time. |
| Warning | The app runs, but probably not as written. |
| Info | A recommendation. |



- Fields that the framework or a plugin generates are hints, not problems.
- Editor setup: [Use developer tools](13-developer-tools.md).

The severity, category, and documentation link of every code come from one table:
`stackemic.tooling.analysis.diagnostic_policy.POLICY`. A code that a rule emits must be in that
table and must have a heading on this page; a unit test checks both.

## Apply a quick fix

| Problem | Quick fix |
| --- | --- |
| `ROUTE_PARAM_MISSING` | Add the parameter, typed from the path converter |
| `ENDPOINT_SELF_REQUIRED` | Add `self` |
| `ENDPOINT_CLS_FORBIDDEN` | Remove `cls` |
| `DECORATOR_OPTION_UNKNOWN` | Move `route=` to the first argument, or remove the option |
| `FIELD_TYPE_REQUIRED` | Add `: Any`. Then import `Any`, or write the real type |
| `LEGACY_MODEL_PLUGINS_REMOVED` | Remove the `__model_plugins__` line |
| `METADATA_MODEL_MISSING` | Add the model to `stacks=[...]` |
| Every graph loading problem | Show the Stackemic output |

For `ENDPOINT_SELF_PERSISTENCE_FORBIDDEN`, type `Session.add(...)` yourself. The offered
**Replace with Session usage** also deletes the method name.

## Check files from a coding agent

The hook checks each `.py` file that an agent edits. Call it after the edit tool with
`codex-post-tool-use` or `opencode-post-tool-use`. It prints problems, and Codex gets
`"decision": "block"`. It imports the app only in a trusted project
(`stackemic trust add <path>`).

Without settings, the hook uses the discovered app. Set these variables to choose another:

| Variable | Default | Value |
| --- | --- | --- |
| `STACKEMIC_METADATA_MODULE` | discovered app | Module of the app |
| `STACKEMIC_METADATA_SYMBOL` | `app` | Name of the app in that module |
| `STACKEMIC_METADATA_IMPORT_PATHS` | none | Import roots, separated as in `PATH` |
| `STACKEMIC_METADATA_ARTIFACTS_PATH` | none | Folder with `stackemic.artifacts.json` |
| `STACKEMIC_METADATA_PYTHON` | project `.venv` | Python that imports the app |
| `STACKEMIC_METADATA_TIMEOUT_MS` | `10000` | Load time limit |

The VS Code extension reads `STACKEMIC_SERVER_BOOTSTRAP_PYTHON` as the Python that creates its
server environment, unless `stackemic.server.bootstrapPython` is set.

## Source problems

These are errors, up to the first code marked **Warning**.

### `STACKEMIC_PARSE_ERROR`

Invalid Python. Fix the reported line.

### `STACKEMIC_APPLICATION_MANIFEST_INVALID`

Invalid `stackemic_orbit` in a plugin `plugin.json`. The message names the key.

### `STACKEMIC_CONSTELLATION_TEMPLATE_UNKNOWN`

`__tablename__ = "{owner}_keys"` → use `{main}`, `{primary}`, `{primary_name}`, or `{primary_table}`.

### `STACKEMIC_DECORATOR_OPTION_UNKNOWN`

`@GET(route="all")` → `@GET("all")`. `@job` takes `schedule`, `queue`, `max_running`,
`requirements`, and `routing`. `@network` takes `name`, `permission`, `scope`, and `ttl_seconds`.

### `STACKEMIC_ENDPOINT_CLS_FORBIDDEN`

`def a(self, cls)` → remove `cls`.

### `STACKEMIC_ENDPOINT_DICT_NATIVE_IN_COMMON`

`common={"command": "ls"}` → move an adapter-only key to that adapter's `extend`.

### `STACKEMIC_ENDPOINT_DICT_UNKNOWN_KEY`

`{"colour": "red"}` → remove the unknown key.

### `STACKEMIC_ENDPOINT_MANUAL_SESSION_FORBIDDEN`

`create_engine(...)`, `sessionmaker(...)`, or `Session.use(...)` in an endpoint → use
`Session`. The endpoint owns one transaction.

### `STACKEMIC_ENDPOINT_SELF_PERSISTENCE_FORBIDDEN`

`self.add(item)` → `Session.add(item)`. Also `self.query`, `self.commit`, `self.rollback`.

### `STACKEMIC_ENDPOINT_SELF_REQUIRED`

`def create(name)` → `def create(self, name)`.

### `STACKEMIC_ENUM_FIELD_UNKNOWN`

`__enums__` names a field that the model does not declare.

### `STACKEMIC_EXTERNAL_PARAM_TYPE_REQUIRED`

`def find(self, q)` → `def find(self, q: str)`, when `q` is not a model field.

### `STACKEMIC_FIELD_TYPE_REQUIRED`

`name = mapped_column()` → `name: Mapped[str] = mapped_column()`.

### `STACKEMIC_LEGACY_MODEL_PLUGINS_REMOVED`

`__model_plugins__` or `Stack(model_plugins=...)` → `Stack(..., plugins=[...])`.
`__model_plugins__` has no effect.

### `STACKEMIC_METHOD_EXTERNAL_PARAM_ANY_FORBIDDEN`

`q: Any` → use a concrete type.

### `STACKEMIC_METHOD_KIND_CONFLICT`

`@job` with `@watch` → keep one of HTTP, `@watch`, `@job`, `@network`.

### `STACKEMIC_PLUGIN_CONFIGURATION_REQUIRED`

The loaded app uses a plugin that lacks configuration. Do what the message says.

### `STACKEMIC_PLUGIN_OPTION_REQUIRED`

A call of a plugin class from the same file misses a required option.

### `STACKEMIC_PLUGIN_OPTION_UNKNOWN`

Such a call has an option that the plugin does not declare.

### `STACKEMIC_RESERVED_ROUTE_NAME`

`@job def post` → rename it. `get`, `post`, `put`, `patch`, and `delete` are HTTP names.

### `STACKEMIC_ROUTE_PARAM_MISSING`

`@GET("{id}")` without `id` → add the parameter.

### `STACKEMIC_STACK_PLUGIN_INVALID`

A literal value, such as `plugins=["x"]` → pass a plugin or its class.

### `STACKEMIC_STACK_PRIMARY_INVALID`

`Stack(Keys)` with a Constellation, a string, or an unknown name → pass a model.

### `STACKEMIC_STREAM_CONTEXT_REQUIRED`

`Stream` outside a `@STREAM` endpoint.

### `STACKEMIC_STREAM_HTTP_METHOD_INVALID`

`@STREAM` with `@PUT`, or alone → use `@GET` or `@POST`.

### `STACKEMIC_WATCH_FOLDER_GLOB`

`Folder("p", include=["["])` → fix the glob.

### `STACKEMIC_WATCH_FOLDER_PATH`

`Folder("../p")` → use a relative files path without `..`.

### `STACKEMIC_WATCH_PARAMETERS`

`def reload(self, extra)` under `@watch` → keep only `self`.

### `STACKEMIC_WATCH_PATH_REQUIRED`

`@watch` → `@watch("config/feed.json")`.

### `STACKEMIC_FIELD_PARAM_TYPE_MISMATCH`

**Warning.** `count: str` for an `int` field `count` → use the field type.

### `STACKEMIC_WATCH_FOLDER_OVERLAP`

**Warning.** `@watch(one=Folder("p"), two=Folder("p/x"))` runs twice for one change. Keep one
folder or merge the globs. Only literal paths are checked. A folder with `recursive=False` does not
hold its subfolders: `Folder("p", recursive=False)` and `Folder("p/x")` give no warning.

The editor also completes `Folder("")` inside `@watch(`. Its hover lists folders and globs, and
marks a folder with `recursive=False` as `(direct files only)`.

### `STACKEMIC_MAGIC_UNKNOWN`

**Warning.** `__cache__ = True` is not a setting. A model accepts these:

| Purpose | Settings |
| --- | --- |
| Table | `__tablename__`, `__constraints__`, `__indexes__`, `__enums__`, `__tenant_key__` |
| Routes | `__route__`, `__namespace__` |
| Policies | `__policies__`, `__auth__`, `__validation__`, `__rate_limit__`, `__resilience__`, `__events__`, `__audit__` |
| Runtime | `__network__`, `__embedded__` |

### `STACKEMIC_MCP_NAME_NOT_PORTABLE`

**Warning.** A literal name, or a selected endpoint, gives an MCP tool or prompt name over 32
characters or without a leading letter. Set a shorter `name`; the server also warns with
`MCPNameWarning`.

### `STACKEMIC_NESTED_STACK_DISCOURAGED`

**Warning.** `Stack(Notes)` wraps a Stack → register `Notes`, or compose models.

### `STACKEMIC_PLUGIN_INACTIVE`

**Warning.** A declared plugin takes no part in the loaded app.

### `STACKEMIC_ENDPOINT_RETURN_TYPE_RECOMMENDED`

**Info.** `def a(self):` → `def a(self) -> int:`.

### `STACKEMIC_ID_DEFAULT_RECOMMENDED`

**Info.** `id: str` has no default, so each new row must set its id. Set it in your code, or declare
`mapped_column(String(36), primary_key=True, default=...)`.

## Differences between the saved source and the app

These warnings appear for saved files only. Save to reload the graph; if a warning stays, the
source and the app differ.

### `STACKEMIC_METADATA_FIELD_MISSING`

A source field has no column in the app.

### `STACKEMIC_METADATA_MODEL_MISSING`

`stacks=[...]` neither lists this model or Stack nor uses it through another Stack.

### `STACKEMIC_METADATA_MODEL_MISSING_FROM_SOURCE`

The app has a model that the file does not define.

### `STACKEMIC_METADATA_RECONCILE_MISS`

A source model or endpoint matches nothing in the app.

### `STACKEMIC_ROUTE_CLIENT_OPERATION_MISSING`

The generated client lacks a route. Regenerate it.

### `STACKEMIC_ROUTE_HEALTH_MISMATCH`

The `health` setting differs.

### `STACKEMIC_ROUTE_METHOD_MISMATCH`

The HTTP method differs.

### `STACKEMIC_ROUTE_MISSING_IN_METADATA`

The app has no route for a source endpoint. Check `stacks=[...]` and import errors.

### `STACKEMIC_ROUTE_MISSING_IN_SOURCE`

The app serves a route that the file does not define.

### `STACKEMIC_ROUTE_OPTION_MISMATCH`

A decorator option differs.

### `STACKEMIC_ROUTE_PATH_MISMATCH`

The path differs.

### `STACKEMIC_ROUTE_POLICY_MISMATCH`

The policies differ.

## The app graph did not load

One problem marks the `Stackemic(...)` call, and one the line that raised. The status bar shows
`Stackemic: graph not loaded`, and other files show no graph problems.

These are errors for an app set in `stackemic.metadata.module`, and warnings for a discovered
app. `APPLICATION_MISMATCH` and `ARTIFACT_INVALID` are always errors. Timeout, worker, and trust
problems are always warnings.

### `STACKEMIC_METADATA_APPLICATION_IDENTITY_INVALID`

The app has no valid project identity.

### `STACKEMIC_METADATA_APPLICATION_MISMATCH`

The loaded app belongs to another project.

### `STACKEMIC_METADATA_ARTIFACT_INVALID`

Fix `stackemic.metadata.artifactsPath`.

### `STACKEMIC_METADATA_CONFIG_INVALID`

The editor cannot read the shape of the app graph.

### `STACKEMIC_METADATA_IMPORT_FAILED`

The import raised. The message names the exception and the Python. For a missing module,
install it there or set `stackemic.metadata.python`.

### `STACKEMIC_METADATA_SOURCE_MISSING`

No app is configured or found, so no line is marked. Declare the `stackemic.apps` entry point
or set `stackemic.metadata.module`. On a marked line, the import process failed, and the message
says how.

### `STACKEMIC_METADATA_SYMBOL_MISSING`

The module lacks the configured name, such as `app`. Set `stackemic.metadata.symbol`.

### `STACKEMIC_METADATA_TIMEOUT`

Loading exceeded `stackemic.metadata.timeoutMs`.

### `STACKEMIC_METADATA_WORKER_UNAVAILABLE`

The import process cannot start. Check `stackemic.metadata.python` or the project `.venv`.

### `STACKEMIC_METADATA_WORKSPACE_UNTRUSTED`

The editor does not import an untrusted project. Run `stackemic trust add <path>`, or grant
Workspace Trust in VS Code.
