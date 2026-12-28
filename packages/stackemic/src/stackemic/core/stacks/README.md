# `stackemic.core.stacks`

Stack composition factories and config graph assembly.

## Modules
- `stack.py`
  - `Stack(*models)` factory and generated Stack class shell
- `config_builder.py`
  - model/route/stack spec assembly into `ConfigGraph`
- `interface_tree.py`
  - bound endpoint method namespaces on Stack instances
- `surface_registry.py`
  - stack surface registry helpers (`register`, `get_surfaces`, `get_stack_as_tables`)
- `constellation.py`
  - `Constellation` base for composed model template resolution
  - table template resolution helpers (`{main}`, `{primary}`, `{primary_table}`, `{primary_name}`)
- `hybrid.py`
  - `Hybrid(*stacks)` multi-primary stack composition
  - config merge utilities
- `../factories`
  - `Factory` stack providers that expand source data into concrete Stack classes before runtime registration

## Runtime role
- Produces the normalized route and model graph consumed by adapters/runtime.
- Acts as the bridge between `BaseModel` metadata and executable route specs.
- `BaseModel` inputs are the only base class requirement; route-only endpoints are expressed as `Stack(BaseModel)` classes without `__tablename__`.
- Single-base `Stack(BaseModel)` classes with a concrete `__tablename__` are treated as mapped stack-backed tables; `Stack(BaseModel)` without `__tablename__` remains unmapped and emits routes only.
- If a mapped stack table omits `id`, `Stack(BaseModel)` injects the default integer identity before mapping.
- Factory template stacks are skipped during template capture and mapped only after `Factory` expansion creates concrete Stack classes.
