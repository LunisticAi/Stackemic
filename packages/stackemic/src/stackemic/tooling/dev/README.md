# `stackemic.tooling.dev`

Developer-only helpers for inspection and live cache refresh.

## What this module provides
- `inspect_model(...)` (`inspect.py`)
  - structured method/model/stack documentation extraction from `get_config()` based on endpoint decorators, class-level `__docs__`, and docstrings
- `ensure_runtime_cache(...)` (`stackemic.runtime.codegen.artifacts.cache`)
  - generates and writes runtime cache artifacts:
    - `models.json`
    - `router.json`
    - `openapi.json`
    - `stackemic.artifacts.json`
    - `devtools_view.json` (compiled DevTools display payload)
  - can auto-generate TypeScript client artifacts in cache
  - supports hybrid/surface-aware route export paths
- loopback runtime discovery writes one registration for each runtime in the per-user registry folder (`STACKEMIC_RUNTIME_REGISTRY_DIR`, else `runtimes` in the default user cache folder) after cache refresh succeeds

## Environment controls used by runtime cache updater
- `STACKEMIC_BASE_URL`
- `STACKEMIC_DEVTOOLS_ORIGIN` (loopback-only runtime discovery origin consumed by `stackemic.runtime.stackemic`)
- `STACKEMIC_RUNTIME_CACHE_ISOLATED`

## Intended usage
Use in local dev / devtools flows to keep frontend artifacts synchronized without manual CLI regeneration.
Runtime cache refresh updates the runtime registration with `artifacts_etag` and `artifacts_updated_at`, and DevTools consumes that registry signal to decide when to refresh `/stackemic/view`.
When `STACKEMIC_DEVTOOLS_ORIGIN` is set to a loopback HTTP origin, the runtime registers the live instance immediately.
When that env var is absent, the runtime also retries registration during ASGI startup by inferring a single loopback listening socket from the running server process.
Non-loopback listeners are ignored, so DevTools discovery remains local-only through `/stackemic/projects` and `/_stackemic/runtime`.
`/_stackemic/runtime` remains available as explicit runtime identity/diagnostic surface, while catalog refresh reads runtime registration files directly.
