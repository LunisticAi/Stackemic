# `stackemic.vectors`

Provider-neutral vector model, query, sync, result, and backend contracts.

## Primary responsibilities
- Define `VectorModel` metadata used to expose vector-ready tables.
- Provide `VectorQuery`, the immutable DSL for semantic, FTS, fuzzy, and hybrid search intent.
- Define finite higher-is-better score results, including exact cosine similarity and distinct non-cosine score kinds.
- Provide correlated model-bound batch semantic search through `VectorResource.search_many(...)`.
- Provide typed, paged, immutable-snapshot scans through `scan(...)`, `iter_rows(...)`, and `export(...)`.
- Define the vector-schema identity and reject incompatible persisted indexes; the embedding identity comes from `stackemic.embeddings`.
- Refuse queries on an index built with another embedding (`VectorRebuildRequiredError`) and re-embed it with `Vectors.rebuild(...)`.
- Keep `Embedded(...)` SQL columns indexed: generated vector models, the outbox sync job, `Vectors.backfill(...)`, and `.records()`.
- Provide the context-bound `Vectors` proxy for request-scoped backend access.
- Define `VectorBackend` and vector error/result types for storage adapters.
- Coordinate vector table and declared FTS index lifecycle through `VectorSync`.

## Design rule
`VectorQuery` is the canonical singular execution contract. `VectorBackend.query_many(...)` is the correlated semantic batch contract. Backends must preserve input order, filters, projection, limit, metric, and vector-column semantics.

`SearchResult.score` is finite, higher-is-better, and bounded to `[-1, 1]`. Exact cosine results use `score_kind="cosine_similarity"`; other score kinds must not be interpreted with cosine thresholds. `raw_score` and `metric` preserve backend diagnostics.

Model-bound lifecycle is fail-closed. Provider/model/revision/dimensions, metric, declared schema fingerprint, and actual stored field layout must match before use. SQL remains source of truth; vector reconciliation runs idempotently after SQL commit.
