---
name: stackemic-embeddings
description: Register embedding providers, embed text in endpoints with Embeddings, choose devices and process execution, and read embedding metrics.
---

<!-- docsdoc:managed-skill -->

<!-- docsdoc:skill-dependencies {"references":[],"skill":"stackemic-embeddings","version":1} -->

# Stackemic Embeddings

## Overview

An embedding turns text into a fixed-length list of numbers. Register a provider under a name, then
embed text with `Embeddings("name")` to search, compare, or store it. Each application has one
embedding runtime that batches, caches, and counts every call.

[Embed text](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/18-embeddings.md) also covers OpenAI-compatible servers,
batching and the cache, model warm-up, models that your users choose, and metrics.

## Workflow

1. Register a provider: `embeddings={"semantic": provider}`. It works without `vectors=`.
2. In an endpoint, job, or network task, call `Embeddings("semantic")`.
3. Use `query` or `queries` for search text and `documents` for stored text. They add
   `query_prefix` or `document_prefix`.
4. In synchronous code, call the same methods on `.sync`.
5. In a script or test, wrap the calls in `with Embeddings.use(api.embedding_runtime):`.
6. For a model or key chosen at run time, build an `EmbeddingRuntime({name: provider})` per
   choice, keep it, and `await runtime.stop()` it on shutdown.

## Checks

`EmbeddingError` has a `code`, a `status`, `retryable`, and `details`. For example, an endpoint that
calls `Embeddings("other")` answers `500` with `embedding_not_configured`.

| `code` | Why | Do this |
| --- | --- | --- |
| `embedding_not_configured` | unknown name | add it to `embeddings={...}` |
| `embedding_failed` | the provider raised, a package is missing, or the runtime stopped | read the message and the chained error |
| `embedding_worker_failed` | a worker process died | retry: the next call starts a process |
| `embedding_result_mismatch` | wrong number or size of vectors | fix `dimensions` or the provider |
| `embedding_not_spawnable` | the `spec()` of your provider cannot rebuild it in a worker | make `factory` name an `Embedder` class as `"module:ClassName"` |
| `embedding_rate_limited` | still limited after client retries (503) | retry later |
| `embedding_provider_unavailable` | unreachable, timeout, or 5xx (503) | retry later |
| `embedding_auth_failed` | provider answered 401 or 403 (502) | check the API key |
| `embedding_request_rejected` | another provider 4xx (502) | check the model id and input |

`retryable` is `True` only for `embedding_rate_limited` and `embedding_provider_unavailable`, so a job
can retry those. `details` holds the provider `status_code` and `request_id`. Remote errors never
contain the API key.

Building the application loads no model. To check a new provider, embed one text and compare its length
with `identity.dimensions`.

## Examples

`DeterministicEmbedder` hashes the text. It needs no model and no network, so use it for tests only.

```python title="app.py"
from stackemic import GET, BaseModel, Embeddings, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder


class Probe(Stack(BaseModel)):
    __tablename__ = "probes"

    @GET("embed")
    async def embed(self, text: str) -> list[float]:
        return await Embeddings("semantic").query(text)

    @GET("embed-sync")
    def embed_sync(self, text: str) -> list[float]:
        return Embeddings("semantic").sync.query(text)  # blocks this thread


api = Stackemic(
    "probe",
    stacks=[Probe],
    database=SQLite("probe.db"),
    embeddings={"semantic": DeterministicEmbedder(dimensions=3, query_prefix="query: ")},
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

```python title="call.py"
from app import api, app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    print(client.get("/probes/embed", params={"text": "hi"}).json())
    print(client.get("/probes/embed-sync", params={"text": "hi"}).json())
    stats = api.embedding_runtime.stats().by_embedding["semantic"]
    print(stats.calls, stats.cache_hits, stats.batches)
```

`uv run python call.py` prints these lines after the startup log. The second call comes from the cache:

```text
[0.44600948970764875, -0.8215705542825162, 0.6779381753876805]
[0.44600948970764875, -0.8215705542825162, 0.6779381753876805]
2 1 1
```

## Body

Import providers from `stackemic.embeddings`. Install the extra of a real provider
([Install Stackemic](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/01-start/01-install.md)).

| Provider | Needs | Own options (defaults) |
| --- | --- | --- |
| `DeterministicEmbedder(dimensions=384)` | nothing | `batch_size=64` |
| `TransformersEmbedder(model, revision=, dimensions=)` | `stackemic-core[transformers]` | local options, `normalize=False` |
| `SentenceTransformersEmbedder(model, revision=, dimensions=)` | `stackemic-core[sentence-transformers]` | local options, `normalize=True` |
| `OpenAIEmbedder(model=, revision=, dimensions=)` | `stackemic-core[openai]` | `api_key=None`, `base_url=None`, `client=None`, `request_dimensions=True`, `batch_size=256`, `timeout` (60 s), `max_retries` (2) |

All take `query_prefix=""` and `document_prefix=""`. All but `OpenAIEmbedder`, which runs in the
application process, take `execution=ThreadExecution()`.

| Local model option | Default | Effect |
| --- | --- | --- |
| `device` | `"auto"` | `"auto"` (CUDA, then Apple MPS, then CPU), `"cpu"`, `"cuda"`, `"cuda:<index>"`, `"mps"`; else `ValueError` |
| `local_files_only` | `False` | load from the local cache, never download |
| `trust_remote_code` | `False` | allow model code from the repository |
| `max_tokens` | `None` | truncate inputs; the model limit also applies |
| `normalize` | per provider | scale each vector to unit length |
| `batch_size` | `32` | texts per provider call |

`TransformersEmbedder` averages the token vectors over the attention mask.

For OpenAI, `revision` is the model id sent to the API, and `model` names the family. The client
retries 429 and 5xx with backoff. With your own `client=`, set `timeout` and
`max_retries` on it: passing them to `OpenAIEmbedder` raises `ValueError`.

### Write your own provider

Implement the `Embedder` protocol. `role` is an `EmbeddingRole`: `"query"` or `"document"`. The runtime
adds the prefix before it calls `embed`.

```python title="custom.py"
import asyncio
from collections.abc import Sequence

from stackemic.embeddings import (
    EmbedderSpec, EmbeddingBatch, EmbeddingIdentity, EmbeddingRuntime,
    ThreadExecution, build_embedder,
)


class LengthEmbedder:
    batch_size = 16
    execution = ThreadExecution()
    identity = EmbeddingIdentity(provider="me", model="length", revision="1", dimensions=2)

    def spec(self) -> EmbedderSpec:  # how a worker process rebuilds it
        return EmbedderSpec(factory=f"{__name__}:LengthEmbedder", options={})

    def load(self) -> None:
        pass  # load model weights here; a second call does nothing

    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        vectors = [[float(len(t)), float(t.count(" "))] for t in texts]
        return EmbeddingBatch(vectors, token_count=None)


runtime = EmbeddingRuntime({"length": LengthEmbedder()})
print(runtime.embed_sync("length", ["hi", "good morning"], role="document"))
print(type(build_embedder(LengthEmbedder().spec())).__name__)
asyncio.run(runtime.stop())
```

```text
[[2.0, 0.0], [12.0, 1.0]]
LengthEmbedder
```

In an application, register it: `embeddings={"length": LengthEmbedder()}`.

The identity holds `provider`, `model`, `revision`, `dimensions`, `query_prefix`, `document_prefix`,
`normalize`, and `max_tokens`. If one changes, a vector index raises `VectorRebuildRequiredError` until
`Vectors.rebuild(Model)` runs. `device`, `batch_size`, `execution`, and `local_files_only` are not part
of it.

### Run a heavy model in separate processes

By default, a provider runs in one worker thread. `ProcessExecution` runs it in worker processes:

```python
from stackemic.embeddings import ProcessExecution, SentenceTransformersEmbedder

SentenceTransformersEmbedder(
    "BAAI/bge-small-en-v1.5",
    revision="<immutable-model-commit>",
    dimensions=384,
    execution=ProcessExecution(workers=2, query_workers=1),
)
```

| `ProcessExecution` option | Default | Effect |
| --- | --- | --- |
| `workers` | `1` | processes, each with its own model copy |
| `query_workers` | `0` | workers for queries only, fewer than `workers`; they keep their process |
| `idle_stop_seconds` | `300` | an idle document worker stops and frees its memory |
| `memory_limit_mb` | `None` | restart a worker after a batch above this resident memory; a query-only worker reloads at once |
| `warm_on_start` | `False` | load the query workers at startup; also on `ThreadExecution` |

A query goes before the waiting document chunks, and calls to one worker never overlap. While a
query-only worker runs or a worker loads the model, a query waits for it instead of starting a process.
On one GPU, keep `workers` low.

The provider must be importable and picklable.
