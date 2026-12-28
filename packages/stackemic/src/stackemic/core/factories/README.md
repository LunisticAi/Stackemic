# `stackemic.core.factories`

Factory stack providers expand external source data into ordinary Stackemic stack classes before runtime registration.

## Authoring Shape

Declare factory artefacts as nested `Artefact` classes. Each artefact becomes an expanded Stackemic stack at runtime.

```python
from stackemic.factory import Factory, Artefact
from stackemic import BaseModel, POST


class WorkbenchFactory(Factory, hotswap=True):
    tag = "workbench"

    class Command(Artefact(BaseModel)):
        __tablename__ = "workbench_commands"
        slug: str

        @POST("run")
        def run(self, args):
            return self.ctx.workbench.run_command(slug=self.slug, args=args)

    def load(self):
        return WorkbenchFramework.from_folder("workbench")
```

`Artefact(BaseModel)` creates a stack-compatible class that carries artefact metadata. Pass `hotswap=True` to the `Artefact()` call or the nested artefact class when the generated tables should participate in the hotswap lifecycle.

Register factories at the app boundary via the `factories=[...]` argument:

```python
api = Stackemic(
    "workbench",
    stacks=[Runner],
    factories=[WorkbenchFactory],
    database=SQLite("workbench.db"),
    ctx={"workbench": workbench_runtime},
)
```

`Factory` expands during `Stackemic(...)` initialization. Factory subclasses must not be passed in `stacks=[...]`; use `factories=[...]` instead.

## Importing external artefacts with `dynamic()`

`dynamic(path)` defers base-class resolution to expansion time and loads a table-less
external stack from a workspace module.

- `path` is a template string rendered from loop context values such as `plugin.root`.
- `export` is mandatory when multiple stack-like classes are defined in the module.
- imported stacks must remain table-less (`__tablename__` / `__table__` absent).
- missing modules are hard errors unless `dynamic(..., optional=True)`.

Canonical Workbench-shaped pattern:

Dynamic module identity includes both canonical path and source bytes. The
loader serializes module creation and bounds its process cache to the 128 most
recently used revisions, removing evicted modules from `sys.modules`.

```python
from stackemic import BaseModel, POST, Session
from stackemic.factory import Factory, Artefact, dynamic


class WorkspacePlugins(Factory, hotswap=True):
    tag = "workbench.plugins"

    def load(self):
        return ctx.workbench.plugin_registry.loaded_plugins()

    for plugin in data.plugins:
        class PluginRuntime(Artefact(dynamic(f"{plugin.root}/stackemic.py"))):
            __tablename__ = f"{plugin.safe_id}_runtime"
            plugin_id: str = plugin.plugin_id
            active: bool

            @POST("disable")
            def disable(self):
                self.active = False
                Session.add(self)
                return {"plugin_id": self.plugin_id, "active": self.active}
```

Usage from other stacks continues through `.where(...)`, including external endpoints:

```python
from workbench.stacks.workspace_plugins import PluginRuntime

PluginRuntime.where(plugin_id="my-plugin").launch(prompt="...")
```

## Artefact dispatch

Use `.where(...)` on an artefact class to dispatch to a generated artefact instance from an endpoint:

```python
Command.where(slug=slug).run(self, args=args)
```

`ArtefactClass.where(**filters).method(args)` resolves the matching expanded stack at runtime and dispatches the method call.

## Hotswap lifecycle

With `hotswap=True` on the Factory class, the `self.hotswaps` context property exposes:

- `self.hotswaps.list()` — list tracked hotswap tables
- `self.hotswaps.find(slug="...")` — find records by column values
- `self.hotswaps.delete("table_name")` — drop a hotswap table
- `self.hotswaps.import_factory(factory_cls)` — import or upsert factory artefacts
- `self.hotswaps.cleanup_expired()` — drop retired tables past cleanup window

## Refreshable Factories

Declare `refreshable=True` to rebuild a Factory's endpoints while the application runs:

```python
class HostOperations(Factory, refreshable=True):
    def load(self):
        return {"operations": read_host_catalog()}


api = Stackemic("host", factories=[HostOperations], adapters=[StarletteAdapter()])

receipt = await api.factories.refresh(HostOperations)  # or: await self.factories.refresh(...)
```

`refresh` runs `load()` again and expands the Factory. An unchanged route graph returns the
current revision without changes. A changed graph replaces the Factory's endpoints on every
adapter in one commit, and the receipt lists the added, removed, and updated route ids. A
failed rebuild keeps the previous revision and raises `FactoryRefreshFailed`.

A refreshable Factory serves HTTP endpoints only. These are rejected with an exact error:

- `hotswap=True` and generated tables: a refreshable Factory cannot generate tables or
  nested bundles.
- Jobs, network tasks, `@watch` methods, and stack plugins on the generated stacks.
- WebSocket routes, autostart services, file watchers, and idempotent routes.
- A refreshable Factory that another Factory generates, or that an application composed into
  another application declares: declare it directly in the root `Stackemic(factories=[...])`.

Table changes stay on `self.hotswaps`.

## Rules

- `Factory.load()` returns the source object exposed as `data` in the factory class body.
- `for` loops over `data` create template scopes.
- Stack classes inside those loops are templates and are not mapped until expansion.
- `__name__` and `__tablename__` may interpolate template values.
- Endpoint methods inside nested loops expand into deterministic method names.
- Generated methods bind template variables into their function globals so authored method bodies can reference values such as `team.slug` and `agent.slug`.
- Endpoint parameter annotations and defaults may reference template values, such as `body: op.model` or `surface: str = op.surface`. Expansion replaces captured values, including those inside plain tuples, lists, and dicts, so each generated endpoint publishes its own request schema. Other annotations and defaults stay as authored.
- String annotations such as `"Optional[op.model]"` stay Python source and resolve against the generated method globals.
- An Artefact without `__tablename__` creates no table; it publishes endpoints only.
- Template symbols reject dunder attribute lookups, so protocol probes such as `copy.deepcopy` never extend a template path.
- Pass Factory subclasses in `Stackemic(..., factories=[...])`, not `stacks=[...]`.
- Use `Artefact(BaseModel)` to declare factory artefacts with artefact metadata.
- Use `ArtefactClass.where(...).method(...)` for runtime dispatch.
