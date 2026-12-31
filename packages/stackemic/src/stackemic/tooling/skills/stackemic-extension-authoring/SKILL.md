---
name: stackemic-extension-authoring
description: Author one Stackemic plugin or adapter with explicit SDK context, contribution/output, lifecycle, and failure contracts.
---

<!-- docsdoc:managed-skill -->

<!-- docsdoc:skill-dependencies {"references":[],"skill":"stackemic-extension-authoring","version":1} -->

# Stackemic Extension Authoring

## Overview

Write a plugin or an adapter to reuse behavior or an output across applications.
Stackemic and application packages can own extensions. To only enable an existing
plugin, use [Configure plugin activation and scope](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/03-guides/01-plugin-activation.md) and create no package.

| Write a | When you want to add | It implements | It returns |
| --- | --- | --- | --- |
| Plugin | named policy, schema, lifecycle or runtime capability | `build(ctx: PluginContext)` | `PluginContribution` |
| Adapter | one output of the shared route graph, such as a transport | `build(ctx: AdapterContext)` | `AdapterBuildResult` |

Each extension owns one surface and keeps optional packages behind an explicit
boundary. Exact signatures: [Extension SDK reference](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/developer/02-extensions/02-sdk-reference.md).

## Workflow

This plugin adds a readiness check.

```python title="app.py"
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.sdk import PluginContext, PluginContribution, ReadinessCheck


class AuditPlugin:
    name = "audit"
    store_up = True

    def build(self, ctx: PluginContext) -> PluginContribution:
        check = ReadinessCheck(
            name="audit-store",
            run=lambda app: self.store_up,
            failure_code="audit_store_unavailable",
        )
        return PluginContribution(readiness=(check,))


class Health(Stack(BaseModel)):
    __tablename__ = "health"

    @GET
    def check(self):
        return {"ok": True}


audit = AuditPlugin()
api = Stackemic(
    "audit-demo",
    stacks=[Health],
    database=SQLite("audit.db"),
    plugins=[audit],
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
```

```python title="run.py"
from app import api, audit
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    print(client.get("/health/check").json())
    ready = client.get("/_stackemic/ready")
    print(ready.status_code, ready.json()["code"])
    audit.store_up = False
    ready = client.get("/_stackemic/ready")
    print(ready.status_code, ready.json()["code"])
```

`uv run python run.py` prints these lines, after the startup log:

```text
{'ok': True}
200 ok
503 plugin_readiness_failed
```

Readiness keeps only Stackemic's own codes. It reports any other `failure_code`
as `plugin_readiness_failed`.

### Add an output with an adapter

This adapter publishes a list of the routes. Add to `app.py`:

```python
from stackemic.adapters.sdk import (
    Adapter,
    AdapterBuildResult,
    AdapterContext,
    AdapterDocumentationContribution,
    AdapterDocumentationResult,
)
from stackemic.adapters.starlette import StarletteAdapter


class RouteListAdapter(Adapter):
    name = "route_list"
    output_kind = "server"  # binds no port

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        lines = [f"{route.http_method} {route.path}" for route in ctx.routes]

        def document(_context):
            return AdapterDocumentationResult(
                document={
                    "version": 1,
                    "output_name": ctx.output_name,
                    "adapter_name": ctx.adapter_name,
                    "title": "Route list",
                    "description": "The routes of the application.",
                    "status": "unconfigured",
                    "catalog_scope": "managed",
                    "packages": [],
                    "requirements": [],
                    "surfaces": [],
                    "entities": [],
                }
            )

        return AdapterBuildResult(
            target=lines,  # the native handle of this output
            documentation=AdapterDocumentationContribution(project=document),
            runtime_exports={"route_lines": lines},  # becomes api.route_lines
        )


# in Stackemic(...):
#     adapters=[StarletteAdapter(), RouteListAdapter()],
```

```python title="routes.py"
from app import api

print(api.outputs["route_list"].target)
print(api.route_lines)
```

```text
['GET /health/check']
['GET /health/check']
```

### Procedure

1. Choose plugin or adapter. Import only from `stackemic.plugins.sdk` and
   `stackemic.adapters.sdk`.
2. Give it one stable name, a configuration surface and a lifecycle.
3. Take runtime bindings from `ctx`. Create no engine and no second Session, and
   discover no workspace globally.
4. In an adapter, publish the shared route graph and use `ctx.executor`. Declare
   output kind, documentation, mounts, runtime exports, metadata, surfaces and
   projection explicitly.
5. Keep defaults and optional packages explicit. Validate phase, scope,
   requirements, missing capabilities, shutdown and duplicate names.
6. Test success, a missing capability, invalid configuration, shutdown and
   projection failures through the public output.
7. Stop on a private runtime import, a global workspace lookup, a second engine or
   Session, or an invented fallback route.

## Checks

| You see | Do this |
| --- | --- |
| `received a plugin class; instantiate it first.` | Pass `AuditPlugin()`. |
| `Duplicate explicit plugin name` | Rename one plugin. |
| `Plugin requirement missing` | Add what it names. |
| `Adapter must be an instance of the SDK Adapter base class.` | Inherit from `Adapter`. |
| `build(ctx) must return AdapterBuildResult.` | Return that type. |
| `missing 1 required positional argument: 'documentation'` | Set `documentation`. |
| `Only one ASGI adapter is supported` | Use another `output_kind`. |
| `conflicts with Stackemic runtime state.` | Rename the runtime export. |
| `503` `plugin_readiness_failed` | Fix the failed readiness check. |

Also stop on private state reads, an API outside the SDK, a parallel or raw
fallback route, owned endpoint serialization, persistence mixed with transport,
or duplicate outputs.

Confirm that every adapter inherits nominally from `Adapter`, not only by method
shape. Confirm that the context and contribution values stay frozen. Keep SDK
implementation instructions out of user capability pages.

## Examples

This needs `stackemic-core` on your package index. To build against a source checkout, see
[Build against a source checkout](#build-against-a-source-checkout) below.

```bash
mkdir my-audit-plugin && cd my-audit-plugin
uv init --lib --name my-audit-plugin --no-workspace
uv add stackemic-core
```

```toml title="pyproject.toml"
[project.entry-points."stackemic.plugins"]
my_audit = "my_audit_plugin:AuditPlugin"
```

```python title="src/my_audit_plugin/__init__.py"
from stackemic.plugins.sdk import PluginContext, PluginContribution


class AuditPlugin:
    name = "my_audit"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(provided_capabilities=("audit",))
```

Build the wheel and make a consumer. Install editable for development, and the
wheel for a release candidate.

```bash
uv build
mkdir ../audit-consumer && cd ../audit-consumer
uv init --app --no-workspace
uv add stackemic stackemic-starlette
uv add --editable ../my-audit-plugin  # or the built .whl
```

An installed plugin turns on without `plugins=[...]`; see
[Plugin contracts](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/10-reference/16-plugin-contracts.md).

```python title="check.py"
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite


class Health(Stack(BaseModel)):
    __tablename__ = "health"

    @GET
    def check(self):
        return {"ok": True}


api = Stackemic(
    "audit-consumer",
    stacks=[Health],
    database=SQLite("consumer.db"),
    mode="dev",
)
print("my_audit" in [plugin.name for plugin in api.plugins])
```

`uv run python check.py` prints, after the startup log:

```text
True
```

Adapter packages use the group `stackemic.adapters`; applications can then pass
the entry-point name in `adapters=[...]`.

#### Build against a source checkout

After the checkout steps of [Install Stackemic](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/01-start/01-install.md), install from
the plugin root, then check from the consumer root:

```bash
export STACKEMIC_SOURCE=/path/to/Stackemic
uv pip install --python "$STACKEMIC_SOURCE/.venv/bin/python" --no-deps --editable .
cd /path/to/audit-consumer
uv run --project "$STACKEMIC_SOURCE" --directory "$PWD" python check.py
```

`--no-deps` keeps the checkout's `stackemic-core`. The consumer's
`pyproject.toml` gets no local path. This install changes the shared virtualenv
of the checkout, and it does not prove a public install.

## Body

The callback names and exception classes are public contracts. Do not import private
router modules, or bind `Session` in an adapter. Persistence, transactions, endpoint
serialization and application credentials stay with Stackemic application contracts.

For every `PluginContribution` field, read [Plugin contracts](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/10-reference/16-plugin-contracts.md).
For context and `AdapterBuildResult` fields, read
[Extension SDK reference](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/developer/02-extensions/02-sdk-reference.md). For a transport adapter, read [FastMCP adapter](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/developer/02-extensions/03-fastmcp.md). For
consumer output selection, use [Publish endpoints through adapters](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/03-guides/02-publish-endpoints.md).
