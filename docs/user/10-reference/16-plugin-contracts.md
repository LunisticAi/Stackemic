# Plugin contracts

A plugin is an object with a `name` and a `build(ctx)` method that returns what it adds to an
application: a `PluginContribution`. To use an existing plugin, see
[Configure plugin activation and scope](../03-guides/01-plugin-activation.md).

## Write a plugin

`Journal` adds a response header and records each committed change to `notes`.

```python title="app.py"
from stackemic import BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.sdk import ChangeHook, PluginContribution
from stackemic.schema import Integer, Mapped, String, mapped_column

class Note(Stack(BaseModel)):
    __tablename__ = "notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    text: Mapped[str] = mapped_column(String(200))

    def post(self, text: str):  # POST /notes
        note = Note(text=text)
        Session.add(note)
        Session.flush()
        return {"id": note.id}

class VersionHeader:  # a plain ASGI middleware
    def __init__(self, app, value: str):
        self.app, self.value = app, value.encode()

    async def __call__(self, scope, receive, send):
        async def add_header(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], (b"x-journal", self.value)]
            await send(message)

        await self.app(scope, receive, add_header)

class Journal:  # the plugin
    name = "journal"

    def __init__(self):
        self.lines: list[str] = []

    def build(self, ctx):
        return PluginContribution(
            middlewares=((VersionHeader, {"value": "v1"}),),
            on_change=(ChangeHook(run=self.write, tables=("notes",)),),
        )

    def write(self, change):
        self.lines.append(f"{change.operation} {change.table} {change.row_id}")

journal = Journal()
api = Stackemic(
    "notes",
    stacks=[Note],
    database=SQLite(":memory:"),
    plugins=[journal],
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},
    schema_management={"mode": "bootstrap"},
)
```

```python title="demo.py"
from app import api, journal
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    response = client.post("/notes", json={"text": "hello"})
    print(response.json(), response.headers["x-journal"])  # the middleware
    print(journal.lines)  # the change hook
```

`uv run python demo.py` prints, after the startup log:

```text
{'id': 1} v1
['insert notes 1']
```

Pass a plugin, or its class when it needs no options: `plugins=[Timestamps]` is
`plugins=[Timestamps()]`, and each application gets its own object. A class that sets
`__stackemic_provider_requires_configuration__ = True`, such as `Auth`, is refused without its
configuration.

## Act on each request

A `PolicyPlugin` runs on routes that have a policy with its `name`. In `app.py`:

```python
from stackemic.core.execution.policies import PolicyPlugin

class Tagged(PolicyPlugin):
    name = "tagged"  # also the key of its policy

    def before(self, context, config):
        return {"x-tag": config["value"]}  # response headers

# in PluginContribution(...):
#     policy_plugins=(Tagged(),),
#     default_policies=(("", {"tagged": {"value": "notes"}}),),
```

In `demo.py`, print the header that the policy adds:

```python
    print(response.json(), response.headers["x-tag"])
```

```text
{'id': 1} notes
```

A policy plugin can define `before`, `after`, `on_error`, and `finalize`, each with
`(context, config)`. Set `identity = True` if it identifies the caller: it then runs before
input validation.

## Call a private method

A private method is a public `Stack` or model method that gets no route: no decorator, and no
HTTP verb name such as `post`. A plugin can call the ones that it declares. In `app.py`:

```python
from stackemic.plugins.sdk import PrivateMethodBinding

# in class Note: the endpoint and the plugin use one method
def post(self, text: str):
    return Note.record(self, text)

def record(self, text: str):  # private: no route
    note = Note(text=text)
    Session.add(note)
    Session.flush()
    return {"id": note.id}

# in class Journal
def bind(self, internal):  # not async; runs while the app is assembled
    self.internal = internal

# in PluginContribution(...):
#     private_method_bindings=(
#         PrivateMethodBinding(methods=(Note.record,), bind=self.bind),
#     ),
```

```python title="demo_private.py"
from app import Note, api, journal
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    print(journal.internal.run(Note.record, {"text": "from the plugin"}))
    print(client.post("/notes/record", json={"text": "x"}).status_code)
    print(journal.lines)
```

```text
{'id': 1}
404
['insert notes 1']
```

The call gets the session, transaction, and timeout handling of an endpoint. It always runs on
the application's event loop.

A function that a model augmentation sets on a model is a private method too: it takes `self`
first. A `property`, `staticmethod`, `classmethod`, or `_name` is plain Python.

| Caller | Call |
| --- | --- |
| Async code | `await internal.invoke(method, payload, request_id=None)` |
| Another thread | `internal.run(method, payload, request_id=None)` |
| Method that streams | `async with await internal.invoke(...)` or `with internal.run(...)`; an early exit rolls back |



| You see | Why |
| --- | --- |
| `Managed execution is unavailable outside the Stackemic ASGI lifespan.` | Before startup or during shutdown |
| `Synchronous managed execution cannot run on the application resource loop thread; ...` | `run` on the application loop: await `invoke` |
| `Private method was not declared for this plugin capability.` | The method is not in `methods` |
| `Private method binding target is not a mounted private method.` | `methods` has another function |
| `Private method bindings cannot target a public HTTP endpoint.` | `methods` has a route |
| `Stack-scoped private method binding requested cross-scope access without an explicit grant.` | Set `allow_cross_scope=True` |



## Choose what to contribute

Every field of `PluginContribution` is optional. Most take a tuple of items.



| Field | Item | Effect |
| --- | --- | --- |
| `model_augmentations` | `ModelAugmentation(name, apply, configuration_fingerprint=None, provenance=None)` | `apply(model)` changes a model class |
| `default_policies` | `(scope_id, {policy: config})` | Route policy defaults; `""` is the plugin's scope |
| `policy_plugins` | `PolicyPlugin` | Request behavior |
| `request_preflights` | object with `name`, `prepare`, `complete`, `abort`, optional `matches` | Replays a request before database access, on routes with an `enabled` policy of its `name` |
| `middlewares` | `(class, options_dict)` | ASGI middleware |
| `exception_handlers` | `{ExceptionType: handler}` | Exception handling |
| `handler_wrappers` | `wrapper(handler, context)` returns a handler | Instrumentation |
| `tables` | `PluginTable(table, network=None)` | A SQLAlchemy `Table` in the application schema; `network=None` follows the app |
| `on_change` | `ChangeHook(run, tables=None)` | `run(change)` after each commit or replicated change; `None` is every table |
| `network_tasks` | `NetworkTask(name, run, permission=None, scope=None, ttl_seconds=30.0)` | Async `run(lease)` returns when `lease.lost` is set; `scope` is `"local"` or `"network"` |
| `forwarded_headers` | header name | Headers that calls between nodes keep |
| `lifespan` | `hook(app)` returns an async context manager | Startup and shutdown |
| `runtime_initializers` | `init(app, scope)` | Runs when the app is configured |
| `readiness` | `ReadinessCheck(name, run, failure_code)` | `run(app)` returns `bool` or `(bool, code)`, also async; a failure answers 503, and your own code reads `plugin_readiness_failed` |
| `private_method_bindings` | `PrivateMethodBinding(methods, bind, allow_cross_scope=False)` | Private method calls |
| `client_surfaces` | `ClientSurfaceContribution(name, version, specs, project, validate, select=None)` | Data in generated clients |
| `adapter_extensions` | `{adapter_name: (record, ...)}` | Records for a custom adapter (`AdapterContext.adapter_extensions`); the CLI adapter rejects `cli` |
| `call_context` | `CallContext(name, capture, bind)` | A context value of the call goes to a worker process |
| `main_process_state` | `MainProcessState(name, get, replace)` | One object in the main process, shared with all workers |
| `requirements` | `PluginRequirement(kind=, name=, reason=, required=True)` | `kind`: `adapter`, `plugin`, `runtime_capability` |
| `provided_capabilities` | `str` | Capabilities that others can require |
| `runtime_build_required` | `bool`, `False` | Builds again with `phase="runtime"` |



A wrong item type or a missing requirement stops startup. Example:
`Plugin requirement missing for 'need' in scope 'app': plugin='x'. Add X().`
Node network state and typed options (`ConfiguredPlugin`):
[Extension SDK reference](../../developer/02-extensions/02-sdk-reference.md).

## Know what a stack scope limits

| Field | With a stack plugin |
| --- | --- |
| `model_augmentations`, `default_policies`, `policy_plugins`, `request_preflights` | That stack only |
| `private_method_bindings` | That stack, unless `allow_cross_scope=True` |
| All other fields, such as `middlewares`, `exception_handlers`, `on_change`, `tables`, `lifespan` | **The whole application** |

In a child application that you merge, plugin middlewares, exception handlers, handler wrappers,
requirements, and provided capabilities are ignored.

## State in worker pools

An endpoint of a worker pool runs in another process ([Worker pools](../06-capabilities/23-worker-pools.md)).
A plugin that keeps state declares how the state crosses. Without a declaration, each process has its
own copy.

```mermaid
flowchart LR
    subgraph main["Main process"]
        P["Policies set the context value"]
        O["Shared object, such as a cache"]
    end
    subgraph worker["Worker"]
        E["Endpoint"]
        X["Proxy of the shared object"]
    end
    P -- "CallContext: a copy for each call" --> E
    E --> X
    X -- "MainProcessState: each method call" --> O
```



| Contribution field | Use it for | Contract |
| --- | --- | --- |
| `call_context=(CallContext(name, capture, bind),)` | A context value of the call, such as the current user | `capture()` runs in the main process, and `bind(value)` in the worker before the endpoint. The value must be picklable. |
| `main_process_state=(MainProcessState(name, get, replace),)` | One object that all workers share, such as an in-memory cache | The worker calls `replace(proxy)`. The class of the object lists the methods that cross in `__stackemic_worker_methods__`. |



This plugin counts calls in one object for all processes:

```python
from threading import Lock

from stackemic.plugins.sdk import (
    ConfiguredPlugin,
    MainProcessState,
    PluginContext,
    PluginContribution,
    plugin_provider,
)

class Counter:
    __stackemic_worker_methods__ = ("add",)

    def __init__(self) -> None:
        self._lock = Lock()
        self._total = 0

    def add(self, amount: int) -> int:
        with self._lock:
            self._total += amount
            return self._total

@plugin_provider(identity="counter", scopes=("app",))
class Counting(ConfiguredPlugin, name="counter", frozen=False):
    def __init__(self) -> None:
        super().__init__()
        self.counter = Counter()

    def _replace(self, counter: Counter) -> None:
        self.counter = counter

    def build(self, _ctx: PluginContext) -> PluginContribution:
        state = MainProcessState("counter", lambda: self.counter, self._replace)
        return PluginContribution(main_process_state=(state,))
```

An endpoint that calls `counter.add(1)` through the plugin gets the next number, whatever process runs
it. Arguments and results travel with `pickle`, and each call waits for the main process, so keep the
methods short.

## Read the build context

`build(ctx)` gets a `PluginContext`.

| Field | Content |
| --- | --- |
| `app` | The application, seen from the scope |
| `scope` | `PluginScope(kind, id, name, stack_name=None)`; `kind` is `"app"` or `"stack"` |
| `phase` | `"model"` for a plugin that you pass, `"runtime"` for an installed default |
| `database_backend`, `base_model` | Database name and model base class |
| `project_key` | Project key or `None` |
| `adapter_names`, `primary_adapter_name` | The application's adapters |

## Publish an installed plugin

An installed provider turns on without `plugins=[...]`. In the package of the plugin:

```toml title="pyproject.toml"
[project.entry-points."stackemic.plugins"]
journal = "example_plugin:Journal"
```

```python title="example_plugin.py"
from stackemic.plugins.sdk import ChangeHook, PluginContribution, plugin_provider

@plugin_provider(identity="journal", scopes=("app",))
class Journal:
    name = "journal"  # must equal identity

    def build(self, ctx):
        hook = ChangeHook(run=lambda change: print("installed:", change.operation, change.table))
        return PluginContribution(on_change=(hook,))
```

With the package installed, the plugin runs in an application that does not name it:

```python title="installed.py"
from app import Note
from stackemic import Stackemic
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient

api = Stackemic(  # no plugins=[...]
    "installed", stacks=[Note], database=SQLite(":memory:"), mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},
    schema_management={"mode": "bootstrap"},
)

with LifespanTestClient(api.app) as client:
    print(client.post("/notes", json={"text": "hello"}).json())
```

```text
installed: insert notes
{'id': 1}
```

| `plugin_provider` argument | Default | Effect |
| --- | --- | --- |
| `identity` | The `name` of the factory, else the entry-point name | Selects and replaces the plugin |
| `scopes` | `("app", "stack")` | Where the plugin is accepted |
| `reason` | `""` | Note kept in the provider metadata |

Each application gets a new object. A factory with required arguments is not created
(`configuration-required`). Two optional plugin methods:

| Method | Effect |
| --- | --- |
| `is_ready()` returns `bool` or `(bool, reason)` | A false result reports `configuration-required`; the plugin still runs |
| `disable()` | Called on a plugin object that `disabled_plugins` names |

Startup fails in these cases:

- A stack gets the app-only `journal`:
  `Plugin 'journal' does not support 'stack' scope; supported scopes: app.`
- Two installed packages use one identity:
  `Conflicting installed plugin providers for 'journal': ...`

## Next step

To write a complete plugin or adapter, use the agent skill `stackemic-extension-authoring`.
