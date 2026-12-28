# `stackemic.runtime.devtools`

DevTools view compilation boundary.

## Runtime overview

Core compiles strict runtime artifacts and topology into the cached
`DevtoolsViewV5` payload. The runtime exposes that cached view through
`/_stackemic/devtools/view`; HTTP adapters serve the internal route and the
public `/stackemic/view` path. Runtime cache persistence and frontend rendering
belong to their own packages.

The view contains topology V2, managed adapter documentation, and endpoint
references to native adapter entities. Documentation is materialized after
runtime artifacts are ready. Failed materialization keeps the last-good view.

See the [DevTools user contract](../../../../../../docs/user/06-capabilities/13-developer-tools.md)
for refresh, error, and UI behavior. See the
[adapter SDK reference](../../../../../../docs/developer/02-extensions/02-sdk-reference.md)
for document ownership, validation, and reference contracts.

## Owns

- Strict artifact to DevTools display-payload compilation.
- DevTools endpoint rendering helpers.
- Database-operation display normalization.
- Adapter documentation normalization from runtime topology.

## Does not own

- Runtime cache persistence.
- TypeScript client generation.
- Python HTTP transport.
