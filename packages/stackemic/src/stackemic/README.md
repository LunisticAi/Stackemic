# `stackemic` package layout

This directory is the implementation root for Stackemic.

## Runtime-facing modules
- `runtime/`: `Stackemic(...)` orchestration and route/app assembly.
- `databases/`: canonical database object contract for app wiring (`SQLite`, `SQLAlchemy`).
- `core/`: model metadata, config graph, session proxy, policies, and stack factories.
- `adapters/`: framework adapters that translate `ConfigGraph` through the adapter SDK.
- `plugins/`: unified plugin contracts and plugin packages (runtime hooks + model augmentation).
- `query/`, `storage/`, `stream/`, `websocket/`, and `resilience/`: focused optional runtime surfaces.
- `client/` and `runtime/codegen/`: generated client contracts and artifact production.

External adapter packages live outside core and publish entry points consumed by
the adapter SDK.

## Tooling modules
- `tooling/`: CLI and development/testing/migration/freeze tooling.

## Public surface notes
- Primary imports remain exposed from `stackemic.__init__`.
- Dynamic plugin-style import uses `dynamic()` in `stackemic.factory` and expands
  at `Stackemic(...)` startup.
- Adapters do not execute handlers directly; `runtime/serve/execution` owns request/session/policy semantics.
- Model contracts:
  - `BaseModel` is the default persisted base and includes inherited `id` identity by default.
  - Concrete persisted models must declare a concrete `__tablename__`.
  - Route-only stacks use `Stack(BaseModel)` with no `__tablename__`.
  - Stack-backed tables use `Stack(BaseModel)` with concrete `__tablename__`.
  - `Stackemic(..., base_model=CustomBase)` sets an app-wide non-default persisted base contract.
- Persisted mapping is driven by concrete table identity, not explicit class-level routing flags.
