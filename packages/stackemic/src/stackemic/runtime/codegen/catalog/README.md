# `stackemic.runtime.codegen.catalog`

Runtime cache and catalog boundary.

## Owns
- Project cache directory resolution.
- Strict artifact loading from runtime cache.
- Runtime project references.
- Live runtime registry records.

## Does not own
- Artifact generation.
- DevTools view compilation.
- HTTP transport behavior.
