# stackemic.factory

Public factory authoring surface for generated Stack artefacts and Orbit compositions.

Import `Factory` and `Artefact` from this package when a Stackemic app
needs class-body factory expansion, artefact templates, or endpoint-time artefact
dispatch via `.where(...).run(...)`.

Factories may also generate pre-bootstrap compositions with nested `Orbit` classes:

```python
from stackemic import Factory, Orbit


class PluginFactory(Factory):
    def load(self):
        return plugin_registry.discover()

    for plugin in data.plugins:
        class PluginOrbit(Orbit):
            slug = plugin.slug
            stacks = plugin.stacks
            factories = plugin.factories
            plugins = plugin.plugins
            ctx = plugin.ctx
            metadata = plugin.metadata
```

Register `PluginFactory` through `Stackemic(..., factories=[PluginFactory])`.
`expand_factory(PluginFactory)` returns a typed result with separate `.stacks`
and `.orbits` tuples.

App-authored static Orbits may also be passed through
`Stackemic(..., orbits=[Orbit(...)])`. Static and Factory-generated Orbits share
the same recursive composition graph and slug namespace.

```python
from stackemic.factory import Factory, Artefact, dynamic
```

For dynamic imported artefacts, use `dynamic(path)` in `Artefact()`:

Dynamic modules are identified by canonical path and source bytes. Repeated
loads of unchanged source reuse one module, while edits and equal source at a
different path produce distinct modules. The synchronized process cache keeps
only the 128 most recently used module revisions.

```python
from stackemic import BaseModel
from stackemic.factory import Factory, Artefact, dynamic


class WorkspaceFactory(Factory, hotswap=True):
    tag = "workspace"

    def load(self):
        return ctx.workspace.plugins()

    for plugin in data.plugins:
        class PluginRuntime(Artefact(dynamic(f"{plugin.root}/stackemic.py"))):
            __tablename__ = f"{plugin.safe_id}_runtime"
            plugin_id: str = plugin.plugin_id
            active: bool
```
