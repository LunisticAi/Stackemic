# Stackemic Plugin Authoring Guide

This directory contains first-party plugin packages for Stackemic. External
plugin packages own dependencies that are too heavy or integration-specific for
the core install.

The core package owns only the plugin SDK and plugin manager under
`stackemic.plugins`. Each first-party plugin has its own installable package
and imports directly from `stackemic.plugins.<name>`. Adapter-linked
capabilities stay in adapter owner packages. FastMCP and CLI route exposure use
application-bound adapter builders, not plugins.

## Current Packages

| Package | Import | Entry point | Main class | Ownership |
|---|---|---|---|---|
| `stackemic-audit` | `stackemic.plugins.audit` | `audit` | `Audit` | Audit capability. |
| `stackemic-auth` | `stackemic.plugins.auth` | `auth` | `Auth` | Auth runtime, providers, and auth dependencies. |
| `stackemic-caching` | `stackemic.plugins.caching` | `caching` | `Cache` | Cache backend helpers and cache model augmentation. |
| `stackemic-events` | `stackemic.plugins.events` | `events` | `Events` | Events capability. |
| `stackemic-idempotency` | `stackemic.plugins.idempotency` | `idempotency` | `Idempotency` | Durable request idempotency. |
| `stackemic-logging` | `stackemic.plugins.logging` | `logging` | `Logging` | Request logging middleware. |
| `stackemic-middleware` | `stackemic.plugins.middleware` | `middleware` | `Middleware` | HTTP middleware and optional compression. |
| `stackemic-push` | `stackemic.plugins.push` | None. Merge `push_application(database)` into the network root. | `push_application` | End-to-end encrypted push notifications for light members. |
| `stackemic-ratelimit` | `stackemic.plugins.ratelimit` | `ratelimit` | `RateLimit` | Rate limit policy defaults. |
| `stackemic-soft-delete` | `stackemic.plugins.soft_delete` | `soft_delete` | `SoftDelete` | Soft-delete model augmentation. |
| `stackemic-telemetry` | `stackemic.plugins.telemetry` | `telemetry` | `Telemetry` | OpenTelemetry dependencies and instrumentation. |
| `stackemic-timestamps` | `stackemic.plugins.timestamps` | `timestamps` | `Timestamps` | Timestamp model augmentation. |

Each package declares its entry point under `stackemic.plugins`. User code
imports each plugin from its concrete package module.

Install and activate packages separately:

```bash
python -m pip install stackemic
python -m pip install stackemic-auth
```

To run work on a schedule, use scheduled durable jobs: `@job(schedule=Cron(...))` or `@job(schedule=Every(...))` from the `stackemic` core package.

## Supported User Surface

An installed plugin with usable defaults turns on by itself. A default never changes your
models. Add a plugin to `plugins=[...]` to set its options, or to let it add fields to a
model. A class such as `SoftDelete` is enough when you set no option.

Application-scoped explicit plugins:

```python
from stackemic import GET, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.middleware import Middleware


class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str

    @GET(auth=False)
    def names(self):
        return [user.name for user in Session.query(User)]


api = Stackemic(
    "users-api",
    stacks=[User],
    database=SQLite("app.db"),
    plugins=[Middleware(compression=True, gzip_minimum_size=1)],  # GET /users/names is gzipped
    mode="dev",
)
```

Stack-scoped plugins:

```python
from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.soft_delete import SoftDelete


class Post(Stack(BaseModel, plugins=[SoftDelete()])):  # adds deleted_at to this model only
    __tablename__ = "posts"
    title: str

    @POST(auth=False)
    def archive(self, title: str):
        post = Post(title=title)
        Session.add(post)
        post.soft_delete()  # from the plugin
        return {"title": post.title, "is_deleted": post.is_deleted}


api = Stackemic(
    "posts-api",
    stacks=[Post],
    database=SQLite("app.db"),
    mode="dev",
)
```

Adapter-bound MCP entrypoints:

```python
from stackemic import GET, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.adapters.fastmcp import FastMCPAdapter


class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str

    @GET
    def list(self):
        return [user.name for user in Session.query(User)]


server = Stackemic(
    "users-mcp",
    stacks=[User],
    database=SQLite("app.db"),
    adapters=[FastMCPAdapter()],
    mode="dev",
)
server.fastmcp.server("default", endpoints={"User.list": {}}, access="public")
```

`plugins=[...]` accepts a plugin with its options, such as `RateLimit(...)`, or the class
alone when it needs no options, such as `Timestamps`.

WebMCP is owned by `stackemic-webmcp`, not this generic plugin distribution:

```python
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.webmcp import WebMCPAdapter

api = Stackemic(
    "users-browser",
    stacks=[User],
    database=SQLite("users.db"),
    adapters=[StarletteAdapter(), WebMCPAdapter()],
)
webmcp = api.webmcp.surface("public", endpoints=["User.list"])
```

## Core SDK Surface

Plugin authors import SDK primitives from `stackemic.plugins.sdk`:

```python
from stackemic.plugins.sdk import (
    ModelAugmentation,
    PluginContext,
    PluginContribution,
    PluginScope,
    ReadinessCheck,
)
```

The minimal plugin contract is:

```python
from stackemic.plugins.sdk import PluginContext, PluginContribution


class MyPlugin:
    name = "my_plugin"

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution()
```

Rules:

- `name` is the stable plugin identifier.
- `build(ctx)` is the only authoring hook.
- `build(ctx)` returns a `PluginContribution`.
- plugin instances own their configuration through instance state.
- plugin instances must be reusable without global mutable state.
- plugin classes must not be passed directly to `plugins=[...]`.
- plugins must not mutate core internals except through contribution callbacks.

## `PluginContext`

Core passes a `PluginContext` into `build(ctx)` (core-owned internal record):

```python
class PluginContext:
    app: Any
    scope: PluginScope
    phase: Literal["model", "runtime"]
    database_backend: str
    base_model: type[Any]
    project_key: str | None
    adapter_names: tuple[str, ...]
    primary_adapter_name: str
```

Important fields:

- `app`: the current Stackemic instance.
- `scope`: where the plugin was attached.
- `phase`: whether core is building model-level or runtime-level behavior.
- `database_backend`: resolved database backend, such as `sqlite` or `postgres`.
- `base_model`: configured base model class.
- `project_key`: project key for runtime/devtools integration.
- `adapter_names`: all adapter output names in the runtime, such as
  `starlette` and `fastmcp`.
- `primary_adapter_name`: the primary ASGI adapter name, such as `starlette`.

Use `ctx.scope` to keep app-scoped and stack-scoped behavior separate.

## `PluginScope`

```python
class PluginScope:
    kind: Literal["app", "stack"]
    id: str
    name: str
    stack_name: str | None = None
```

Rules:

- App-scoped plugins use `scope.kind == "app"`.
- Stack-scoped plugins use `scope.kind == "stack"`.
- Use `scope.id` when contributing scope-keyed policy defaults or runtime
  state.
- Do not assume stack-scoped plugins can write app-wide attributes.

## `PluginContribution`

`PluginContribution` is the only supported output from `build(ctx)`:

```python
class PluginContribution:
    model_augmentations: tuple[ModelAugmentation, ...] = ()
    network_tasks: tuple[NetworkTask, ...] = ()
    default_policies: tuple[tuple[str, Mapping[str, Any]], ...] = ()
    policy_plugins: tuple[Any, ...] = ()
    middlewares: tuple[tuple[type[Any], dict[str, Any]], ...] = ()
    exception_handlers: tuple[Mapping[type[Exception], Callable[..., Any]], ...] = ()
    handler_wrappers: tuple[Callable[[Callable[..., Any], Any], Callable[..., Any]], ...] = ()
    readiness: tuple[ReadinessCheck, ...] = ()
    lifespan: tuple[Callable[..., Any], ...] = ()
    runtime_initializers: tuple[Callable[[Any, Any], Any], ...] = ()
    private_method_bindings: tuple[PrivateMethodBinding, ...] = ()
    adapter_extensions: Mapping[str, tuple[Any, ...]] = field(default_factory=dict)
```

Core validates and aggregates these fields through the plugin manager before
building the adapter app.

## Contribution Ownership

| Field | Owner | Behavior |
|---|---|---|
| `model_augmentations` | Core model assembly | Applies model mutations before route/config planning. |
| `network_tasks` | Network task runner | Runs each `NetworkTask` under the lease `network.<name>`. |
| `default_policies` | Core policy assembly | Merges scope-keyed auth/rate-limit/validation defaults. |
| `policy_plugins` | Core policy engine | Adds policy objects to the shared policy execution path. |
| `middlewares` | Core app assembly | Applies ASGI middleware through the selected app's middleware API. |
| `exception_handlers` | Core app assembly | Registers framework exception handlers when supported by the app. |
| `handler_wrappers` | Adapter route assembly | Lets adapters wrap generated route handlers. Starlette supports this; other adapters must document support. |
| `readiness` | Runtime readiness | Adds checks to internal readiness evaluation. |
| `lifespan` | Runtime lifespan | Runs plugin startup/shutdown hooks inside `ctx.lifespan`. |
| `runtime_initializers` | Core runtime setup | Mutates app or scope state before adapter build. |
| `private_method_bindings` | Managed private method execution | Grants a plugin an exact set of mounted private methods. |
| `adapter_extensions` | Named adapter | Passes adapter-specific data through `AdapterContext`. |

## Model Augmentations

Use `ModelAugmentation` when a plugin changes model classes.

```python
from stackemic.plugins.sdk import ModelAugmentation, PluginContext, PluginContribution


class Slug:
    name = "slug"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        def apply(model: type[object]) -> type[object] | None:
            setattr(model, "_slug_enabled", True)
            return model

        return PluginContribution(
            model_augmentations=(ModelAugmentation(name="slug", apply=apply),),
        )
```

Rules:

- return the model class or `None`.
- keep augmentation deterministic.
- do not depend on request-time state.
- do not register routes from a model augmentation.
- do not mutate unrelated models.

Examples in this repository:

- `stackemic.plugins.timestamps.Timestamps`
- `stackemic.plugins.soft_delete.SoftDelete`
- `stackemic.plugins.caching.Cache`

## Runtime Initializers

Use `runtime_initializers` when a plugin needs to attach runtime APIs or scoped
state before adapter build.

```python
from typing import Any

from stackemic.plugins.sdk import PluginContext, PluginContribution


class MyRuntime:
    name = "my_runtime"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        def init(app: Any, scope: Any) -> None:
            if scope.kind == "app":
                app.my_runtime = object()

        return PluginContribution(runtime_initializers=(init,))
```

Rules:

- use `scope.id` for scoped dictionaries.
- guard app-wide mutations with `scope.kind == "app"`.
- keep initializers idempotent.
- avoid network I/O during initialization; use lifespan for startup I/O.

Examples in this repository:

- `stackemic.plugins.auth.Auth`
- `stackemic.plugins.audit.Audit`
- `stackemic.plugins.events.Events`
- `stackemic.plugins.ratelimit.RateLimit`
- `stackemic.plugins.telemetry.Telemetry`

## Default Policies

Use `default_policies` to enable route policies by scope.

```python
from stackemic.plugins.sdk import PluginContext, PluginContribution


class RequireAuth:
    name = "require_auth"

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            default_policies=(
                (ctx.scope.id, {"auth": {"enabled": True, "required": True}}),
            )
        )
```

Rules:

- always key defaults by `ctx.scope.id`.
- use structured policy maps.
- do not mutate `app.policy_defaults` directly.
- do not hide route-level overrides.

## Middleware Contributions

Use `middlewares` to contribute ASGI middleware.

```python
from stackemic.plugins.sdk import PluginContext, PluginContribution


class HeaderMiddleware:
    def __init__(self, app, header_name: str) -> None:
        self.app = app
        self.header_name = header_name

    async def __call__(self, scope, receive, send) -> None:
        await self.app(scope, receive, send)


class Headers:
    name = "headers"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            middlewares=((HeaderMiddleware, {"header_name": "x-stackemic"}),),
        )
```

Rules:

- middleware classes must be classes.
- middleware options must be dictionaries.
- middleware must be ASGI-compatible for HTTP adapters.
- middleware contribution order is determined by plugin registration order after
  core security/request middleware normalization.
- non-ASGI adapters should document how middleware is ignored or mapped.

Example in this repository:

- `stackemic.plugins.middleware.Middleware`

## Exception Handlers

Use `exception_handlers` only for transport-compatible exception handling.

```python
class Errors:
    name = "errors"

    def build(self, _ctx):
        return PluginContribution(
            exception_handlers=({MyError: my_error_handler},),
        )
```

Rules:

- handlers must match the selected framework's exception handler signature.
- portable plugins should prefer shared runtime errors over framework-specific
  handlers.
- test every adapter that claims to support the handler.

## Handler Wrappers

Use `handler_wrappers` when a plugin needs to instrument generated route
handlers.

```python
class Trace:
    name = "trace"

    def build(self, _ctx):
        def wrapper(handler, context):
            async def wrapped(request):
                return await handler(request)

            return wrapped

        return PluginContribution(handler_wrappers=(wrapper,))
```

Rules:

- wrappers receive the framework handler and an adapter-provided context object.
- wrappers must preserve async behavior.
- wrappers must call the wrapped handler unless intentionally short-circuiting.
- adapter support is required. Starlette supports handler wrappers; adapters
  that do not support them must say so in their docs.

Example in this repository:

- `stackemic.plugins.telemetry.Telemetry`

## Readiness Checks

Use `ReadinessCheck` to add internal readiness checks.

```python
from stackemic.plugins.sdk import PluginContribution, ReadinessCheck


class DependencyProbe:
    name = "dependency_probe"

    def build(self, _ctx):
        return PluginContribution(
            readiness=(
                ReadinessCheck(
                    name="dependency",
                    run=lambda _app: (True, "dependency_unavailable"),
                    failure_code="dependency_unavailable",
                ),
            )
        )
```

Rules:

- `run(app)` may be sync or async.
- return `True` or `(True, code)` for passing checks.
- return `False` or `(False, code)` for failing checks.
- provide a stable `failure_code`.
- do not leak secrets in failure codes or messages.

Examples in this repository:

- `stackemic.plugins.telemetry.Telemetry`

## Lifespan Hooks

Use `lifespan` for startup/shutdown resources.

```python
from contextlib import asynccontextmanager

from stackemic.plugins.sdk import PluginContribution


class Resource:
    name = "resource"

    def build(self, _ctx):
        @asynccontextmanager
        async def lifespan(app):
            await open_resource()
            try:
                yield
            finally:
                await close_resource()

        return PluginContribution(lifespan=(lifespan,))
```

Rules:

- use async context managers.
- keep startup and shutdown paired.
- do not start background jobs before the lifespan starts.
- do not depend on a specific HTTP adapter unless the plugin documents that
  adapter requirement.

## Adapter Extensions

Use `adapter_extensions` for adapter-specific configuration.

```python
from stackemic.plugins.sdk import ConfiguredRecord, PluginContribution


class MyAdapterExtension(ConfiguredRecord):
    enabled: bool = True


class MyAdapterPlugin:
    name = "my_adapter"

    def build(self, _ctx):
        return PluginContribution(
            adapter_extensions={
                "my_adapter": (MyAdapterExtension(enabled=True),),
            }
        )
```

Rules:

- extension keys must match adapter names.
- extensions must be immutable or treated as read-only.
- extensions are consumed by adapters through `AdapterContext`.
- one adapter must not consume another adapter's extension key.
- app-scoped adapter extensions apply to the whole adapter output.
- stack-scoped adapter extensions must preserve `ctx.scope.id` when an adapter
  needs route-level ownership. FastMCP server definitions instead accept
  explicit endpoint references through `app.fastmcp.server(...)`.

MCP adapter definitions are assembled beside the primary ASGI output in one
multi-output runtime.

## Dependency Ownership

Plugin-owned dependencies belong in the plugin package that needs them.

Examples:

- auth provider dependencies belong to `stackemic-auth`.
- telemetry dependencies belong to `stackemic-telemetry`.

Core `stackemic` must not depend on optional plugin dependencies. This keeps
the base install small and prevents unrelated users from inheriting auth
or telemetry dependency constraints.

## Package Layout

Use this package shape for a plugin package:

```text
packages/plugins/example/
  pyproject.toml
  README.md
  src/
    __init__.py
    py.typed
  tests/
    test_package_contract.py
```

`pyproject.toml`:

```toml
[build-system]
requires = ["setuptools>=64", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "stackemic-example"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["stackemic>=0.3,<0.4"]

[project.entry-points."stackemic.plugins"]
example = "stackemic.plugins.example:Example"

[tool.setuptools]
packages = ["stackemic.plugins.example"]

[tool.setuptools.package-dir]
"stackemic.plugins.example" = "src"

[tool.setuptools.package-data]
"stackemic.plugins.example" = ["py.typed"]
```

`src/__init__.py`:

```python
from __future__ import annotations

from stackemic.plugins.sdk import PluginContext, PluginContribution


class Example:
    name = "example"

    def __init__(self, *, enabled: bool = True) -> None:
        self._enabled = bool(enabled)

    def build(self, _ctx: PluginContext) -> PluginContribution:
        if not self._enabled:
            return PluginContribution()
        return PluginContribution()


__all__ = ["Example"]
```

## Registration Model

There are two supported registration levels:

- app-level: `Stackemic(..., plugins=[PluginInstance(...)])`
- stack-level: `Stack(Model, plugins=[PluginInstance(...)])`

Core normalizes both into plugin scopes and builds contributions for the app.
Scope-aware plugins should use `ctx.scope.kind` and `ctx.scope.id`.

## Error Model

Plugin authoring errors should fail early:

- invalid constructor arguments should raise `TypeError` or `ValueError`.
- missing required optional dependencies should raise a clear `RuntimeError`.
- invalid contribution shapes should be rejected by plugin manager validation.
- runtime failures should use Stackemic runtime errors when they are surfaced to
  users.

Do not hide configuration errors behind disabled no-op behavior unless the
plugin has an explicit `enabled=False` option.

## Adapter Behavior

Most plugin contributions are adapter-independent because they run through core
runtime assembly and `RouteExecutor`.

Adapter-dependent behavior:

- ASGI middlewares require an ASGI-style app with `add_middleware(...)`.
- exception handlers require framework support for registering handlers.
- handler wrappers require route assembly support in the selected adapter.
- adapter extensions are consumed only by the named adapter.
- HTTP-only behavior does not automatically apply to non-HTTP adapters.

Starlette is the HTTP parity target. Other adapters must document unsupported
contributions and test fail-closed behavior.

## Testing Requirements

Every plugin package needs focused tests for:

- package import and `__all__`.
- entry point declaration.
- constructor validation.
- `build(ctx)` returning `PluginContribution`.
- each contribution field the plugin uses.
- app-level registration when supported.
- stack-level registration when supported.
- dependency ownership in the plugin package.
- no dependency leakage into core `stackemic`.

Contribution-specific tests:

- model augmentation: augmented fields/methods exist and unrelated models are
  unchanged.
- runtime initializer: app/scope state is attached exactly once.
- default policies: scope-keyed defaults merge into route policy metadata.
- middleware: middleware executes through the default Starlette app.
- exception handler: registered handler returns the intended response shape.
- handler wrapper: wrapper runs around a request handler on adapters that claim
  support.
- readiness: internal readiness exposes stable pass/fail codes.
- lifespan: startup and shutdown both run.
- adapter extension: only the intended adapter receives the extension.

Use `stackemic.plugins.sdk.testing` helpers where they fit. Add direct
integration tests with the default Starlette adapter for behavior that crosses
runtime assembly.

## Documentation Requirements

Each plugin package README should state:

- what the plugin owns.
- how to install it.
- how to import it.
- app-level and stack-level examples, as applicable.
- constructor options.
- contribution fields used.
- adapter limitations.
- dependency ownership.
- removed or unsupported behavior, without teaching obsolete import paths.

Docs must use canonical Stackemic DX:

- `Stackemic(...)` as the app entry point.
- `database=SQLite(...)` or another database object.
- `plugins=[InitializedPlugin(...)]`.
- `Session` proxy inside endpoint examples when endpoint bodies need storage.
- first-party plugin imports from concrete plugin packages.

## Review Checklist

Before merging plugin changes:

- plugin class has a stable `name`.
- `build(ctx)` is the only plugin hook.
- `build(ctx)` returns `PluginContribution`.
- constructor state is instance-owned.
- no global mutable runtime state is required.
- no concrete plugin code lives under core `stackemic.plugins`.
- optional dependencies live in the plugin package.
- app-scoped and stack-scoped behavior is explicit.
- contribution shapes are immutable tuples or read-only mappings.
- adapter-specific behavior uses `adapter_extensions`.
- Starlette behavior is tested when HTTP behavior is claimed.
- unsupported adapters are documented.
- no compatibility shims or old plugin import paths are reintroduced.

## Core Namespace

The core namespace `stackemic.plugins` is SDK and manager infrastructure only.
It should contain:

- SDK imports.
- plugin manager internals.
- testing helpers.

It should not contain:

- concrete plugin implementations.
- optional plugin dependencies.
- compatibility wrappers.
- old package-layout import bridges.
- user-facing authoring guides for concrete plugins.

This file is the package-level source of truth for plugin authoring.
