# Embed text

An embedding turns text into a fixed-length list of numbers. Register a provider under a name, then
embed text with `Embeddings("name")` to search, compare, or store it. Each application has one
embedding runtime that batches, caches, and counts every call.

[Embed text](18-embeddings.md) also covers OpenAI-compatible servers,
batching and the cache, model warm-up, models that your users choose, and metrics.

```text
Embeddings("name")  (endpoint, job, network task) ──┐
Vectors and VectorModel                          ───┼─▶ runtime ─▶ provider
Embedded(...) SQL columns (job after the commit) ───┘   cache, batches, stats
```

See [Add vector retrieval](04-vectors.md) to search the vectors.

## Embed text in an endpoint

1. Register a provider: `embeddings={"semantic": provider}`. It works without `vectors=`.
2. In an endpoint, job, or network task, call `Embeddings("semantic")`.
3. Use `query` or `queries` for search text and `documents` for stored text. They add
   `query_prefix` or `document_prefix`.
4. In synchronous code, call the same methods on `.sync`.
5. In a script or test, wrap the calls in `with Embeddings.use(api.embedding_runtime):`.
6. For a model or key chosen at run time, build an `EmbeddingRuntime({name: provider})` per
   choice, keep it, and `await runtime.stop()` it on shutdown.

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

## Embed several texts

Add to `Probe` (and import `POST`):

```python
    @POST("index")
    async def index(self, texts: list[str]) -> dict:
        model = Embeddings("semantic")
        vectors = await model.documents(texts)  # one vector per text, in input order
        return {"vectors": len(vectors), "model": model.identity.model}
```

`client.post("/probes/index", json={"texts": ["a", "b"]}).json()` returns:

```text
{'vectors': 2, 'model': 'deterministic-sha256'}
```

| Call on `Embeddings("semantic")` | Result |
| --- | --- |
| `await .query(text)` / `.sync.query(text)` | one vector |
| `await .queries(texts)` / `.sync.queries(texts)` | one vector per text |
| `await .documents(texts)` / `.sync.documents(texts)` | one vector per text |
| `.identity`, `.name` | the `EmbeddingIdentity`, the registered name |

## Embed from a script or a test

Outside an endpoint, job, or network task, no runtime is bound. `Embeddings("semantic")` then raises
`RuntimeError: No Embeddings runtime bound...`. Bind the runtime of the application:

```python title="script.py"
import asyncio

from app import api
from stackemic import Embeddings

async def main():
    with Embeddings.use(api.embedding_runtime):  # Embeddings.bind(runtime): no `with`
        print(len(await Embeddings("semantic").documents(["hi", "bye"])))
    await api.embedding_runtime.stop()

asyncio.run(main())
```

```text
2
```

## Choose a provider

Import providers from `stackemic.embeddings`. Install the extra of a real provider
([Install Stackemic](../01-start/01-install.md)).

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

### OpenAI-compatible servers

`base_url` also reaches Ollama, LiteLLM, or TEI:

```python
from stackemic.embeddings import OpenAIEmbedder

OpenAIEmbedder(
    model="nomic-embed-text",
    revision="nomic-embed-text:v1.5",  # the id that the server serves
    dimensions=768,  # the length that the server returns
    base_url="http://localhost:11434/v1",
    api_key="not-needed",
    request_dimensions=False,  # for servers that reject the field
)
```

## Write your own provider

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

## Keep vectors across restarts

Add to `api` in `app.py`, with `SQLiteEmbeddingCache` imported from `stackemic.embeddings`:

```python
    embedding_cache=SQLiteEmbeddingCache(".stackemic/embeddings.db"),
```

| Cache | Kept across restarts | Size |
| --- | --- | --- |
| `MemoryEmbeddingCache(max_entries=10_000)` (default) | no | least recently used; `0` turns caching off |
| `SQLiteEmbeddingCache(path, max_entries=None)` | yes | unbounded, or least recently used above `max_entries` |
| your `EmbeddingCache` | your choice | implement `get_many`, `put_many`, `close` |

A vector is cached by identity fingerprint, role, and text hash, so duplicate texts are embedded once.
The SQLite cache stores float64 values. The runtime closes the cache when it stops.

The identity holds `provider`, `model`, `revision`, `dimensions`, `query_prefix`, `document_prefix`,
`normalize`, and `max_tokens`. If one changes, a vector index raises `VectorRebuildRequiredError` until
`Vectors.rebuild(Model)` runs. `device`, `batch_size`, `execution`, and `local_files_only` are not part
of it.

## Run a heavy model in separate processes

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

## Embed in a worker pool

An endpoint in a worker pool uses the models of the main process, so the pool adds no copy of a
model:

```mermaid
flowchart LR
    W1["Pool worker 1"] --> M["Main process: one embedding runtime"]
    W2["Pool worker 2"] --> M
    M --> C["Cache"]
    M --> P["Provider or ProcessExecution"]
```

The calls of all workers share its queue, its cache, and its metrics. A pool makes the Python work
around the embedding parallel, not the model. See [Worker pools](23-worker-pools.md).

## Warm the model before the first query

Without a warm-up, the first query waits for the model to load.

```python title="warm.py"
import asyncio

from stackemic.embeddings import DeterministicEmbedder, EmbeddingRuntime, ProcessExecution

async def main():
    execution = ProcessExecution(workers=2, query_workers=1)
    embedder = DeterministicEmbedder(dimensions=3, execution=execution)
    runtime = EmbeddingRuntime({"semantic": embedder})  # an app has api.embedding_runtime
    print(runtime.query_ready("semantic"))
    await runtime.warm("semantic")
    print(runtime.query_ready("semantic"))
    await runtime.stop()

if __name__ == "__main__":  # worker processes use `spawn`
    asyncio.run(main())
```

```text
False
True
```

| Call | Result |
| --- | --- |
| `await runtime.warm(name=None)` | loads the query workers of one or all providers |
| `runtime.warm_sync(name=None)` | the blocking form |
| `runtime.query_ready(name)` | `True` while the query workers hold the model |
| `warm_on_start=True` | warms in the background at startup; errors are logged |

The query workers are the `query_workers`, or else the first worker. A second `warm` call joins the running
one. A failed warm-up raises `EmbeddingError`, and the next warm-up or query tries again. `load()` of
`OpenAIEmbedder` only builds the client.

## Embed with a model that your user chooses

`embeddings={...}` holds the providers known at startup. For a model or key chosen at run time, build
one `EmbeddingRuntime` per choice and keep it:

```python
from stackemic.embeddings import EmbeddingRuntime, OpenAIEmbedder

runtimes: dict[tuple, EmbeddingRuntime] = {}

def runtime_for(choice: dict) -> EmbeddingRuntime:
    key = tuple(sorted(choice.items()))  # model, revision, dimensions, base_url, api_key
    if key not in runtimes:
        runtimes[key] = EmbeddingRuntime({"chosen": OpenAIEmbedder(**choice)})
    return runtimes[key]

# In an endpoint: await runtime_for(choice).embed("chosen", texts, role="document")
# On shutdown:    await runtime.stop()   # for each runtime
```

| These runtimes | Consequence |
| --- | --- |
| are outside the application | `Embeddings(name)`, `VectorModel`, and `Embedded` cannot use them |
| keep their own statistics | pass `instrumentor_resolver=` to send metrics to Telemetry |
| take `cache=` | pass a `SQLiteEmbeddingCache` to keep vectors |

## Measure embedding use

`api.embedding_runtime.stats().by_embedding["semantic"]` has these counters. Endpoints can also reach
the proxy as `self.embeddings`.

| Field | Counts |
| --- | --- |
| `calls`, `texts`, `batches` | requests, input texts, provider calls |
| `cache_hits` | texts answered from the cache |
| `tokens` | tokens that the provider reports |
| `errors` | failed batches and warm-ups |
| `seconds` | provider time |
| `warm_ups`, `warm_up_seconds` | warm-ups that loaded a model, duration of the last one |

The Telemetry plugin records these metrics with `embedding` and `role` attributes:

| Metric | Type |
| --- | --- |
| `stackemic.embedding.texts` | counter |
| `stackemic.embedding.tokens` | counter |
| `stackemic.embedding.cache_hits` | counter |
| `stackemic.embedding.cache_misses` | counter |
| `stackemic.embedding.batch_duration` | histogram, seconds |

## Fix embedding errors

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

## Next steps

See [Vector Search](../10-reference/15-vector-search.md) for retrieval and
[Stackemic Constructor](../10-reference/01-stackemic-constructor.md) for every constructor argument.
