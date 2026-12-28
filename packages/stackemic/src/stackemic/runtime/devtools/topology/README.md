# `stackemic.runtime.devtools.topology`

Runtime topology package.

## Ownership

- `identity.py` owns stack and endpoint identity helpers.
- `normalizers.py` owns adapter and DevTools metadata normalization.
- `builder.py` owns `build_runtime_topology(...)`.

This package replaces the deleted flat `topology.py` module. Do not add
compatibility imports for the old path.
