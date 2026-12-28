---
name: stackemic-dynamic-stacks
description: Generate Stackemic runtime surfaces from source catalogs with Factory, Artefact, deterministic selectors, runtime Factory refresh, and hotswap lifecycle.
---

<!-- docsdoc:managed-skill -->

<!-- docsdoc:skill-dependencies {"references":[],"skill":"stackemic-dynamic-stacks","version":1} -->

# Stackemic Dynamic Stacks

## Overview

A `Factory` creates classes, tables, and endpoints from data loaded before the application
starts. Use it when a catalog decides which resources exist. For a fixed
set, use [Hybrid Stacks](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/05-composition/03-hybrid-stacks.md).

Register the class with `Stackemic(..., factories=[FactoryClass])`. A Factory in `stacks=[...]` raises
`TypeError`.

`ArtefactClass.where(**filters).method(self, ...)` calls an endpoint of the class with those
captured values. It does not query or create a row.

With `refreshable=True`, a Factory rebuilds its endpoints while the application runs.

`hotswap=True` on a Factory records each generated table, to list it and to drop
it later. Without it, `self.hotswaps` raises `RuntimeError`.

## Workflow

`load()` returns the object that the class body reads as `data`. An `Artefact(Model)` class inside a
`for` loop is a template: Stackemic creates one class per item. It is not a row in a table.

`load()` runs before the database and requests exist, so it cannot use `Session` or an adapter. Return
the same data for the same catalog state.

Endpoint `self` is an `EndpointContext`, not a model instance. Pass it into the call.

A captured value can be a parameter type: `body: op.model`. HTTP and MCP publish each model's
schema.

Captured values replace annotations and parameter defaults, also in tuples, lists, and dicts. Other
string defaults, such as `"id={op}"`, stay as written. A missing value fails expansion.

To wrap a captured type, write a string annotation: `body: "Optional[op.model]"`. It needs attribute
access on the item, and a missing value fails when Stackemic builds the endpoint schema.

`Artefact(VectorModel)` uses the same Factory. There is no separate vector Factory.

`refresh` runs `load()` again and compares the fingerprint of the generated route graph. Refreshes run
one at a time.

| Call | Result |
| --- | --- |
| `await self.factories.refresh(F)` in an endpoint, or `await app.factories.refresh(F)` (`app`: the `Stackemic` object) | `FactoryRefreshReceipt`: `factory`, `revision` (1 at boot), `fingerprint`, `changed`, and route ids in `added`, `removed`, `updated` |
| `app.factories.revision(F)` | `FactoryRevision`: `factory`, `revision`, `fingerprint` |
| Unchanged fingerprint | `changed=False`, same revision |
| Changed fingerprint | HTTP, MCP servers, CLI applications, and WebMCP surfaces change in one step |
| Failure before that step | `FactoryRefreshFailed` (`factory_refresh_failed`) with `previous_revision`, `previous_fingerprint`, `reason`. The previous revision stays active. |

To publish Factory routes on an MCP server, Typer application, or WebMCP surface, select
`"<Factory>.*"`. This works for every Factory, refreshable or not. An MCP server needs
`FastMCPAdapter()` in `adapters`:

```python
mcp = api.fastmcp.server("host", endpoints=["Workspace.run", "HostOperations.*"])
```

It follows each refresh. Use `module.qualname` when two Factories share a name. An exact
selector, or a `common` or `extend` entry, that names a Factory route fails the refresh that removes
the route.

| Call | Effect |
| --- | --- |
| `self.hotswaps.list()` | All records: `table_name`, `factory_name`, `artefact_name`, `selectors`, `fingerprint`, `state` (`active`, `retired`), `source_kind`, `source`, `first_seen`, `last_seen`, `retired_at`, `cleanup_after_days` (30), `dependencies` |
| `self.hotswaps.find(table_name=...)` | Filters by record fields, such as `factory_name` or `state`. It ignores unknown keys, so `find(slug="eu")` returns every record. |
| `self.hotswaps.import_factory(F)` | Writes the records of the assembled application again and returns their count. It does not call `load()`. `ValueError` for an unknown or non-hotswap Factory. |
| `self.hotswaps.delete("table")` | Drops the table and its record. Check its state first. On SQLite, see below. |
| `self.hotswaps.cleanup_expired()` | Drops tables retired for 30 days that have no dependents. Returns the count. |

## Checks

After a change, MCP sessions receive `list_changed` notifications; stateless clients see it at their
next list. OpenAPI and Swagger regenerate when DevTools runtime artifacts are on.

A CLI worker expands the Factory from the application's `load()` data. A worker that cannot reproduce
the revision raises `FactoryRevisionMismatch` (`factory_revision_mismatch`,
exit code 70): the surfaces depend on state outside `load()`, or the worker runs other code. A retry
does not help.

The fingerprint of a template class is its class name,
not its schema. For `dynamic()` it covers the file and the class shape, and a change only updates the
record. Refresh never changes tables.

Orbit-producing factories cannot use the hotswap path at all.

| You see | Why | Do this |
| --- | --- | --- |
| `Factory generated duplicate stack 'X'.` | Two items give one class name. | Put a unique value in `__name__`. |
| `Dynamic import for template 'X' failed (path=..., rule=...)` | `file-exists`, `export-selection`, `dynamic-import`, or `table-less-required`. | Fix the file, or set `export`. |
| `Cannot reconnect hotswap table 'x': fingerprint changed` | Same table, other class name. | Keep the class name. |
| `Cannot delete hotswap table 'x': active hotswap tables [...] depend on it.` | A foreign key or recorded dependency. | Remove the dependents first. |
| `503 database_busy` from `delete()`, or `cleanup_expired()` with several expired tables, on SQLite | The drop uses a second connection, which SQLite locks. A cleanup can drop one table and keep its record. | Drop the table with a migration, then call `delete()` for the record. |

## Examples

The `Workspace` endpoint selects the generated `Plugin` class with `where()`.

```python title="app.py"
from types import SimpleNamespace

from stackemic import Artefact, BaseModel, Factory, POST, Stack, Stackemic
from stackemic.databases import SQLite


class WorkspaceFactory(Factory):
    tag = "workspace"

    def load(self):
        return SimpleNamespace(
            plugins=[SimpleNamespace(provider="catalog", external_id="item-42")]
        )

    for plugin in data.plugins:
        class Plugin(Artefact(BaseModel)):
            __name__ = "Plugin"
            __tablename__ = "workspace_plugins"
            provider: str = plugin.provider
            external_id: str = plugin.external_id

            @POST
            def activate(self):
                return {
                    "provider": plugin.provider,
                    "external_id": plugin.external_id,
                }


class Workspace(Stack(BaseModel)):
    __tablename__ = "workspaces"

    @POST
    def run(self, external_id: str = "item-42"):
        return WorkspaceFactory.Plugin.where(
            provider="catalog", external_id=external_id
        ).activate(self)


api = Stackemic(
    "workspace-demo",
    stacks=[Workspace],
    factories=[WorkspaceFactory],
    database=SQLite("workspace.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

```python title="call.py"
from app import app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    reply = client.post("/workspaces/run", json={})
    print(reply.status_code, reply.json())
    reply = client.post("/workspaces/run", json={"external_id": "missing"})
    print(reply.status_code, reply.json()["detail"]["code"])
```

`uv run python call.py` prints, besides the logs:

```text
201 {'provider': 'catalog', 'external_id': 'item-42'}
500 stackemic_error
```
