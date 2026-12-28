# `stackemic.runtime.serve.context_services`

Runtime-owned context services required by Stackemic execution and endpoint context.

This module contains runtime-owned implementations for:

- transaction-local pre-commit callbacks (`TransactionCallbacks`)
- durable post-commit jobs (`runtime/jobs`)
- events (`EventsAPI`, `EventBus`, context helpers)
- audit (`AuditAPI`, `AuditEntry`, `AuditAction`)

These services are core runtime dependencies and are intentionally not imported from concrete plugin packages.
