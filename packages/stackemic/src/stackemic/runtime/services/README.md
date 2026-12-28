# Runtime Services

Owns cohesive runtime service domains that are consumed across boot and request timelines.

- `schema_management/` owns schema policy, drift checks, state, locking, commands, and status reporting.
- `sessions/` owns session dependency validation and scoped session leases used by boot, live runtime behavior, health checks, and request execution.
