# `stackemic.runtime`

Application runtime orchestration layer.

## Main entry point
- `Stackemic` (in `stackemic.py`)

Database engine, session, readiness, and schema operations are supplied by
`stackemic.databases.SQLite` through the database-adapter SDK.

## Package structure

```
runtime/
├── __init__.py                  # Public runtime package exports
├── stackemic.py                 # Stackemic public DX facade
├── changes.py                   # Dispatch of row changes to change hooks
├── network_tasks.py             # Network tasks under leases
├── state_rows.py                # Row helpers for framework and plugin state tables
├── boot/                        # Startup orchestration and app-level assembly modules
│   ├── app/                     # App assembly, adapter outputs, registration
│   ├── bootstrap/               # DB options, plugin init, stack init
│   ├── config/                  # Database, option, plugin, and default plugin normalization
│   ├── schema_startup.py        # Boot-time schema policy enforcement
│   ├── seed_wiring.py           # Seed configuration normalization
│   ├── seeding.py               # Startup seed execution
│   └── assemble.py              # Shared bootstrap pipeline completion logic
├── http/                        # CORS, middleware, request logging, secure headers
├── internal/                    # Runtime tools, identity, health, DevTools, error codes
├── application_service/         # Persistent installed-app owner and process client
├── services/                    # Shared services used across boot and request timelines
│   ├── schema_management/       # Bootstrap and verification policy; readiness attestation
│   └── sessions/                # Session dependency contracts and lease helpers
├── serve/                       # Request-time and live runtime behavior
│   ├── execution/               # Request execution, payloads, errors, and streaming
│   ├── context_services/        # Endpoint context service APIs
│   └── live/                    # Hotswaps, watchers, refreshable Factory refresh
├── plugins/                     # Plugin runtime (model augmentation and runtime state)
├── codegen/                     # Artifact catalog, cache, state, payloads, writer
└── devtools/
    └── topology/                # Runtime topology building
```

## Bootstrap sequence (`Stackemic(...)`)

The `Stackemic.__init__` constructor delegates to `runtime.boot.app.assembly`, which
orchestrates these phases:

1. Resolve default app-scoped runtime plugins for secure headers, request ids,
   and request logging.
2. Resolve explicit app-scoped entries from `Stackemic(..., plugins=[...])`
   and stack-scoped entries from `Stack(..., plugins=[...])`.
3. Configure plugin manager and plugin-provided runtime accessors.
4. Register models/stacks.
5. Build the SQLite adapter and run schema policy through its schema adapter for registered
   persisted models. Development defaults to `bootstrap`; production/CI defaults to `verify`.
6. Build merged `ConfigGraph` from authored route metadata.
7. Enforce endpoint context contract (`self` first parameter).
8. Build adapter outputs and select the primary ASGI target from the configured adapter set.

## Key extension hooks
- adapter outputs (`adapters=[...]`)
- policy callables (`auth_policy`, `validation_policy`, `events_policy`, `rate_limit_policy`)
- plugin list (`plugins=[...]`)
- middleware injection (`middlewares=[...]`)
- optional runtime identity overrides (`project_key`, `project_root`, `runtime_origin`)
- runtime project identity is resolved during bootstrap for all builds and always passed through adapter context via `runtime_project_ref`.
- typed schema policy (`SchemaManagementConfig`) with one option, `mode`: `bootstrap` or `verify`

## Important behavior
- Default runtime plugins are app-scoped plugin applications with `source="default"`.
  They own secure headers, request id propagation, and request logging middleware.
  Passing `request_logging=False` removes only the default request logging plugin;
  request ids and secure headers remain active.
- Explicit plugins are app-scoped when passed to `Stackemic(..., plugins=[...])`
  and stack-scoped when passed to `Stack(..., plugins=[...])`.
- Runtime APIs are exposed on endpoint context (`self.transaction`, `self.jobs`, `self.events`, `self.audit`, `self.current_user`).
- Route handling remains graph-driven (`ConfigGraph`), not reflection-driven.
- Authored routes execute through the shared direct core pipeline. Explicit streaming routes use the SSE execution path for that route only.
- SQLite is the only supported database backend.
- `SchemaManagementConfig(mode="bootstrap")` is development-only. It runs `alembic upgrade heads`
  in-process: the framework branches and every revision history that has revisions, in place. A history without revisions gets
  its missing tables, columns, and indexes built from the models by additive Alembic operations. The start logs one warning that names `alembic revision --autogenerate -m "<change>"` when the models differ from the revisions. An
  in-memory database follows the same rules.
- `SchemaManagementConfig(mode="verify")` is the read-only production startup gate. It never
  writes the database. It needs revisions for every history. Without them it fails with
  `schema_revisions_missing`.
- Production mutation is a deployment concern: run `stackemic migrate upgrade --app
  <module>:<attribute>` before starting the application in verify mode.
- Startup failures and DB readiness warnings use the same routed server-log card (`route: schema.startup` or `route: readiness.db`) with colorized terminal output.
- API readiness payload hints stay plain text; disable terminal colors with `NO_COLOR=1` or `STACKEMIC_SCHEMA_LOG_STYLE=plain`.
- Runtime DevTools resolve project identity automatically (explicit override, call site, stack/module, marker root, then `cwd`) and keep loopback-only runtime origin validation.
- Runtime root is intentionally flat only for the public facade. Helper modules belong to owned packages; do not add compatibility wrappers at the root.
- Installed CLI, MCP, and ASGI launcher processes use `application_service` so
  one OS-user-wide, app-keyed core process resolves and assembles the app once
  across repositories. Workspace paths remain per-request context. Public ASGI
  sockets belong to that process and reuse its app, event loop, and lifespan.
