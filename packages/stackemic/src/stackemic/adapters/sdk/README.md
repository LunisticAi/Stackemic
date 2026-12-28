# `stackemic.adapters.sdk`

Generic contracts for transport adapters. The SDK has no optional framework
dependencies. Starlette, FastAPI, FastMCP, CLI, and Swagger packages own their
framework imports and runtime code.

## Adapter contract

Every transport adapter is a nominal subclass of `Adapter`:

```python
from stackemic.adapters.sdk import Adapter, AdapterBuildResult, AdapterContext


class MyAdapter(Adapter):
    name = "my_adapter"
    output_kind = "asgi"  # "server", "mount", or "client" for secondary outputs

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        target = build_framework_target(ctx)
        return AdapterBuildResult(
            target=target,
            documentation=build_documentation(ctx, target),
            projection=build_projection(ctx),
        )
```

`build(ctx)` is required. `prepare_response(result)` is an optional hook for
transport-specific response preparation. Core accepts no duck-typed adapter
replacement.

`AdapterBuildResult` is the complete output record:

```python
AdapterBuildResult(
    target=target,
    mounts=(AdapterMount(path="/docs", app=docs_app),),
    runtime_mounts=(AdapterRuntimeMount(path="/_internal", app=internal_app),),
    runtime_exports={"docs": docs_facade},
    metadata={"mount_path": "/docs"},
    surfaces=(AdapterSurface(target=target, kind="asgi"),),
    documentation=documentation,
    projection=projection,
)
```

Core stores these values in `AdapterOutput`. It uses the declared output kind,
mounts, runtime mounts, runtime exports, metadata, surfaces, and projection;
it does not inspect framework objects for hidden state.

## Agent credentials

A runtime output can issue the credential that a local coding agent uses.
`AdapterRuntimeMount.credential` carries the issuer of one mount. It is a
`CredentialIssuer`: a function, sync or async, that receives the account (`None`
means the only one) and returns the headers that act as it. The function is not
part of `metadata`, which stays plain data. Without a `credential`, the runtime
asks the auth runtime of the application for its optional method
`issue_headers(account)`. Without both, `stackemic mcp setup` refuses a closed
server.

## Native application exports

An adapter builder that returns a native external application registers that
exact target before application lifespan starts:

```python
from stackemic.adapters.sdk import AdapterLauncher, register_adapter_application

register_adapter_application(
    owner=stackemic,
    output_name=ctx.output_name,
    adapter_name=ctx.adapter_name,
    interface_name="example",
    surface_name="operator",
    target=native_application,
    launcher=AdapterLauncher(kind="example", options={"surface": "operator"}),
    projection=projection,
)
```

Registration publishes an immutable `AdapterApplication` and matching
`AdapterSurface`. Identity includes owning Stackemic application, interface,
and surface. Duplicate identities, duplicate native targets, unknown outputs,
wrong adapters, and registration after lifespan startup fail. Installed
packages declare the exact target in `stackemic.adapter-applications` with name
`<owner-length>-<owner>.<interface>[.<export>]`; runtime startup uses that
self-delimiting owner, loads the declared export by private file identity from
the owning distribution, and verifies each export against the already resolved
owner. The export suffix names the module attribute that holds the registered
native target; it does not change the registered surface identity or grant
access. Adapters do not construct a second runtime or own Stackemic lifecycle.

## Context and execution boundary

`AdapterContext` is frozen input for one named adapter output. Important fields:

- `config` and `routes`: the canonical `ConfigGraph` and `RouteSpec` values.
- `app_name`, `adapter_name`, `output_name`, and `is_primary`: resolved identity.
- `executor`: the shared `RouteExecutorProtocol` for HTTP execution.
- `bindings`: shared runtime bindings and handler wrappers.
- `runtime_tools`, `internal_surfaces`, `runtime_project_ref`, and
  `runtime_origin`: injected runtime services.
- `adapter_extensions`: contributions addressed to this adapter.
- `lifespan`, `websocket_executor`, `vectors`, and interface projections when
  the configured runtime provides them.

Adapters adapt framework requests into `HTTPTransportInput`, call
`build_http_execution_request(...)`, and pass the result to
`ctx.executor.execute(...)`. Core owns payload coercion, `Session` binding,
policies, endpoint invocation, transactions, streaming, and error mapping.
Adapters convert shared `ExecutionResult` or `ExecutionStream` values into
framework responses.

`InternalSurfaceService` supplies health, readiness, artifacts, and DevTools
data. `WebSocketExecutorProtocol` supplies WebSocket execution owned by core;
an ASGI adapter only bridges framework connection objects to that protocol.

## Projections

Each build returns an immutable `AdapterProjection` with route exposures.
Adapter-owned native documentation is a separate required contribution on
`AdapterBuildResult.documentation`; it returns strict JSON v1 records after
runtime artifacts are available. The SDK validates output, surface, entity, and
route ownership. Each entity's `native_contract` preserves its effective native
shape. Native schemas keep valid `$ref` and definitions unchanged.

See the canonical [adapter output contract](../../../../../../docs/developer/02-extensions/02-sdk-reference.md)
for contribution authoring, errors, reference IDs, and examples. See the
[DevTools contract](../../../../../../docs/user/06-capabilities/13-developer-tools.md)
for materialization timing, refresh, and the Adapters views.

## Public SDK imports

Use the explicit SDK boundary:

```python
from stackemic.adapters.sdk import (
    Adapter,
    AdapterApplication,
    AdapterBuildResult,
    AdapterContext,
    AdapterProjection,
    AdapterRouteExposure,
    AdapterDocument,
    AdapterDocumentationContext,
    AdapterDocumentationContribution,
    AdapterDocumentationResult,
    AdapterMount,
    AdapterRuntimeMount,
    AdapterSurface,
    AdapterLauncher,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStream,
    HTTPTransportInput,
    InternalSurfaceService,
    RuntimeBindings,
    WebSocketExecutorProtocol,
    build_http_execution_request,
    build_http_projection,
    adapter_documentation_id,
    register_adapter_application,
    validate_adapter_documentation,
    route_description,
    route_name,
    route_tags,
    to_json_compatible,
)
```

Do not import adapter implementations from core. Do not add optional framework
imports to this SDK. Keep adapter package root exports limited to the approved
user-facing classes and configuration types.
