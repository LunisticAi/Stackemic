# `stackemic.core`

Core runtime-agnostic domain and execution primitives.

## Primary responsibilities
- Define the canonical configuration graph (`ConfigGraph`, `RouteSpec`, `ModelSpec`, `StackSpec`).
- Provide the `Session` proxy used by endpoint methods.
- Provide standardized domain errors (`StackemicError`, `ValidationError`, etc.).
- Execute the policy-aware request pipeline (`execute`, `execute_sync`) with direct authored-handler invocation.
- Resolve and normalize route policies.
- Provide stack/model composition and endpoint-context plumbing.

## Subdirectories
- `contracts/`: configuration, complete-application, interface, documentation, and annotation contracts.
- `context/`: request-scoped endpoint context and capability plumbing.
- `errors/`: stable domain error types, mappings, and error contracts.
- `execution/`: direct handler dispatch, policy lifecycle, and request orchestration.
- `identity/`: endpoint ownership, tenancy, and project identity.
- `models/`: `BaseModel`, HTTP decorators, field/enum extraction, ORM mapping.
- `schema/`: authored-endpoint schema compilation and field metadata.
- `session/`: `Session` proxy and managed commit scope.
- `stacks/`: `Stack`, `Hybrid`, `Constellation`, and orbit composition logic.

## Design rule
`ConfigGraph.routes` is the authoritative route source used by adapters.
