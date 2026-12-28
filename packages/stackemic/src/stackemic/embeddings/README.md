# `stackemic.embeddings`

Application-wide text embedding: providers, identity, and the one runtime that every endpoint, job, and vector index uses.

## Primary responsibilities
- Define `EmbeddingIdentity`: provider, model, immutable revision, dimensions, query and document prefixes, normalization, and token limit. Its fingerprint decides vector index compatibility.
- Define the `Embedder` protocol: `embed(texts) -> EmbeddingBatch`, `load()` to load the model or client before the first call, `identity`, `batch_size`, `execution`, and `spec()` for worker processes.
- Run every registered embedder through `EmbeddingRuntime`, on one event loop in its own thread: a cache keyed by fingerprint, role, and text hash (`MemoryEmbeddingCache` by default, `SQLiteEmbeddingCache` across restarts, or any `EmbeddingCache`); de-duplicated, length-sorted batches; a query lane served before the document lane; statistics and telemetry hooks. `embed()` works from any event loop and `embed_sync()` from synchronous code.
- Run a provider in one worker thread (`ThreadExecution`) or in spawned worker processes (`ProcessExecution`) with query-only workers, idle stop, and a memory limit. The scheduler gives a chunk to a worker whose process runs before it starts a process, and a query waits for a running query-only worker, or for a worker that loads the model, instead of starting one. `warm()` loads the model of the query workers outside the lanes and the cache, `query_ready()` reports it, and `warm_on_start` warms in the background at `start()`. A worker process builds its embedder in its first call, so a provider error keeps its code.
- Provide the context-bound `Embeddings` proxy: `Embeddings("name").query(...)`, `.queries(...)`, `.documents(...)`, and the blocking `Embeddings("name").sync` client.

## Design rule
The runtime applies the role prefix; a provider embeds the text it receives. A vector query embeds with the `query` role and a vector write with the `document` role. The runtime checks that each batch returns one vector per text with the identity dimensions and raises `EmbeddingError` otherwise.

The in-process core must load without `psutil`: only the worker side of `ProcessExecution` imports it. This package does not import `stackemic.runtime` or `stackemic.tooling`.
