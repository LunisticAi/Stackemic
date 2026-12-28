# `stackemic.runtime.codegen.artifacts`

Runtime artifact generation package.

## Ownership

- `state.py` owns cache locks, throttling state, pending keys, and cache reset.
- `payloads.py` owns runtime-local router payload helpers.
- `writer.py` owns runtime catalog writes and TypeScript artifact emission.
- `devtools.py` owns DevTools graph compilation from strict artifacts.
- `cache.py` owns `ensure_runtime_cache(...)` orchestration.

This package replaces the deleted flat `runtime_cache.py` module. Do not add
compatibility imports for the old path.
